"""Postgres integration tests for the PAT store (gated suite).

Same gating and conventions as the sibling suites. Pins the behaviors
token security depends on across replicas: the guarded revoke (live
row of the right owner flips exactly once), the single-statement
last-used throttle, the disable-cascade helper, and which accounts'
tokens the running sign-in admits.
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import or_, select, text

import inqtrix.storage.pat_postgres as pat_postgres_module
from inqtrix.auth.credentials import LOCAL_ISSUER, LocalCredential
from inqtrix.auth.directory import SignInIssuer
from inqtrix.auth.lifecycle import LoginCommand
from inqtrix.auth.pat import (
    PatService,
    PatVerifier,
    PersonalAccessToken,
)
from inqtrix.auth.permissions import AuditEntry
from inqtrix.auth.sessions import AuthSession
from inqtrix.storage.auth_orm import auth_sessions
from inqtrix.storage.auth_postgres import PostgresUserDirectory
from inqtrix.storage.credentials_orm import local_credentials
from inqtrix.storage.db import build_engine, build_session_factory
from inqtrix.storage.identity_orm import audit_log, users
from inqtrix.storage.identity_postgres import PostgresIdentityBackend
from inqtrix.storage.migrate import run_migrations
from inqtrix.storage.pat_orm import personal_access_tokens
from inqtrix.storage.pat_postgres import PostgresPatStore
from inqtrix.storage.user_event_orm import user_events
from inqtrix.storage.user_lifecycle_postgres import PostgresUserLifecycleTransaction
from tests.storage._canonical_users import (
    canonical_user_id,
    ensure_canonical_users,
)

TEST_DATABASE_URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")

pytestmark = pytest.mark.postgres

APP_ROLE = "inqtrix_app"
OWNER_1_ID = canonical_user_id("pat-owner-1")
OWNER_2_ID = canonical_user_id("pat-owner-2")


class ActiveUserLookup:
    async def find_by_user_id(self, *, tenant_id, user_id):
        if tenant_id == "default" and user_id == OWNER_1_ID:
            return SimpleNamespace(disabled_at=None, issuer=LOCAL_ISSUER)
        return None


class RecordingAudit:
    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    async def record(self, entry: AuditEntry) -> None:
        self.entries.append(entry)


@pytest.fixture(scope="session", autouse=True)
def pat_schema_migrated():
    if TEST_DATABASE_URL:
        run_migrations(TEST_DATABASE_URL)
    yield


@pytest_asyncio.fixture()
async def engine():
    engine = build_engine(TEST_DATABASE_URL)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture()
async def store(engine):
    factory = build_session_factory(engine)
    async with factory() as session:
        async with session.begin():
            bypasses = (
                await session.execute(
                    text(
                        "SELECT rolsuper OR rolbypassrls FROM pg_roles "
                        "WHERE rolname = current_user"
                    )
                )
            ).scalar_one()
            if not bypasses:
                pytest.fail(
                    "INQTRIX_TEST_DATABASE_URL must connect as a "
                    "superuser/BYPASSRLS user for cross-tenant cleanup."
                )
            await session.execute(
                text("DELETE FROM personal_access_tokens")
            )
            await session.execute(
                audit_log.delete().where(audit_log.c.resource_type == "pat")
            )
            await ensure_canonical_users(
                session,
                (OWNER_1_ID, OWNER_2_ID),
            )
    return PostgresPatStore(session_factory=factory, app_role=APP_ROLE)


def make_token(
    token_id: str = "tok1",
    *,
    owner_user_id: uuid.UUID = OWNER_1_ID,
    expires_at: float | None = None,
) -> PersonalAccessToken:
    return PersonalAccessToken(
        token_id=token_id,
        tenant_id="default",
        owner_user_id=owner_user_id,
        name="ci",
        secret_hmac="ab" * 32,
        created_at=time.time(),
        expires_at=expires_at,
        last_used_at=None,
        revoked_at=None,
        scopes=("runs:read",),
    )


@pytest.mark.asyncio
async def test_roundtrip_and_owner_listing(store):
    await store.create(make_token("tok1"))
    await store.create(make_token("tok2", owner_user_id=OWNER_2_ID))

    loaded = await store.get("tok1")
    assert loaded is not None
    assert loaded.owner_user_id == OWNER_1_ID
    assert loaded.scopes == ("runs:read",)
    assert loaded.expires_at is None

    listed = await store.list_for_owner(
        tenant_id="default",
        owner_user_id=OWNER_1_ID,
    )
    assert [token.token_id for token in listed] == ["tok1"]


@pytest.mark.asyncio
async def test_revoke_guards_owner_and_liveness(store):
    await store.create(make_token("tok1"))
    now = time.time()
    # Wrong owner never flips the row.
    assert not await store.revoke(
        tenant_id="default",
        token_id="tok1",
        owner_user_id=OWNER_2_ID,
        now=now,
    )
    assert await store.revoke(
        tenant_id="default",
        token_id="tok1",
        owner_user_id=OWNER_1_ID,
        now=now,
    )
    # Idempotent: a second revoke is a no-op.
    assert not await store.revoke(
        tenant_id="default",
        token_id="tok1",
        owner_user_id=OWNER_1_ID,
        now=now,
    )
    assert (await store.get("tok1")).revoked_at is not None


@pytest.mark.asyncio
async def test_concurrent_double_revoke_flips_once(store):
    await store.create(make_token("tok1"))
    now = time.time()
    results = await asyncio.gather(
        *(
            store.revoke(
                tenant_id="default",
                token_id="tok1",
                owner_user_id=OWNER_1_ID,
                now=now,
            )
            for _ in range(2)
        )
    )
    assert sorted(results) == [False, True]


@pytest.mark.asyncio
async def test_last_used_throttle_is_one_guarded_statement(store):
    await store.create(make_token("tok1"))
    await store.touch_last_used("tok1", now=1_000.0, min_interval=300.0)
    assert (await store.get("tok1")).last_used_at == 1_000.0
    # Inside the interval: no write.
    await store.touch_last_used("tok1", now=1_100.0, min_interval=300.0)
    assert (await store.get("tok1")).last_used_at == 1_000.0
    # Past the interval: writes again.
    await store.touch_last_used("tok1", now=1_400.0, min_interval=300.0)
    assert (await store.get("tok1")).last_used_at == 1_400.0


@pytest.mark.asyncio
async def test_token_lifecycle_commits_the_sampled_audit_contract(
    store, engine
):
    token_id = "pat-audit-lifecycle"
    await store.create(make_token(token_id))
    assert await store.touch_last_used(
        token_id,
        now=1_000.0,
        min_interval=300.0,
    )
    assert not await store.touch_last_used(
        token_id,
        now=1_100.0,
        min_interval=300.0,
    )
    assert await store.revoke(
        tenant_id="default",
        token_id=token_id,
        owner_user_id=OWNER_1_ID,
        now=1_200.0,
    )

    factory = build_session_factory(engine)
    async with factory() as session:
        actions = (
            await session.execute(
                select(audit_log.c.action)
                .where(
                    audit_log.c.resource_type == "pat",
                    audit_log.c.resource_id == token_id,
                )
                .order_by(audit_log.c.id)
            )
        ).scalars().all()

    assert actions == ["pat.created", "pat.used", "pat.revoked"]


@pytest.mark.asyncio
async def test_bound_sink_does_not_duplicate_atomic_store_audit(
    store, engine
):
    audit = RecordingAudit()
    service = PatService(
        store=store,
        pepper="integration-pat-pepper",
        audit=audit,
    )
    verifier = PatVerifier(
        store=store,
        pepper="integration-pat-pepper",
        user_lookup=ActiveUserLookup(),
        audit=audit,
        sign_in_issuer=SignInIssuer(LOCAL_ISSUER),
    )
    minted = await service.create_token(
        tenant_id="default",
        owner_user_id=OWNER_1_ID,
        name="atomic-audit",
    )
    await verifier.verify(minted.plaintext)
    await verifier.verify(minted.plaintext)
    assert await service.revoke_token(
        tenant_id="default",
        token_id=minted.record.token_id,
        owner_user_id=OWNER_1_ID,
    )

    factory = build_session_factory(engine)
    async with factory() as session:
        actions = (
            await session.execute(
                select(audit_log.c.action)
                .where(
                    audit_log.c.resource_type == "pat",
                    audit_log.c.resource_id == minted.record.token_id,
                )
                .order_by(audit_log.c.id)
            )
        ).scalars().all()

    assert actions == ["pat.created", "pat.used", "pat.revoked"]
    assert audit.entries == []


@pytest.mark.parametrize("operation", ["create", "use", "revoke"])
@pytest.mark.asyncio
async def test_audit_failure_rolls_back_the_token_mutation(
    store, monkeypatch, operation
):
    token_id = f"pat-audit-rollback-{operation}"
    if operation != "create":
        await store.create(make_token(token_id))

    async def fail_audit(*_args, **_kwargs):
        raise RuntimeError("synthetic audit failure")

    monkeypatch.setattr(
        pat_postgres_module,
        "append_audit_row",
        fail_audit,
    )

    with pytest.raises(RuntimeError, match="synthetic audit failure"):
        if operation == "create":
            await store.create(make_token(token_id))
        elif operation == "use":
            await store.touch_last_used(
                token_id,
                now=1_000.0,
                min_interval=300.0,
            )
        else:
            await store.revoke(
                tenant_id="default",
                token_id=token_id,
                owner_user_id=OWNER_1_ID,
                now=1_000.0,
            )

    stored = await store.get(token_id)
    if operation == "create":
        assert stored is None
    elif operation == "use":
        assert stored is not None
        assert stored.last_used_at is None
    else:
        assert stored is not None
        assert stored.revoked_at is None


@pytest.mark.asyncio
async def test_disable_cascade_revokes_only_that_owner(store):
    await store.create(make_token("tok1"))
    await store.create(make_token("tok2"))
    await store.create(make_token("tok3", owner_user_id=OWNER_2_ID))
    revoked = await store.revoke_all_for_owner(
        tenant_id="default",
        owner_user_id=OWNER_1_ID,
        now=time.time(),
    )
    assert revoked == 2
    assert (await store.get("tok3")).revoked_at is None


IDP_ISSUER = "https://idp.pat-sign-in.example"


async def _remove_accounts(factory, user_ids: list[uuid.UUID]) -> None:
    """Remove what the accounts of one test leave in the shared tenant."""
    async with factory() as session:
        async with session.begin():
            await session.execute(
                auth_sessions.delete().where(auth_sessions.c.user_id.in_(user_ids))
            )
            await session.execute(
                personal_access_tokens.delete().where(
                    personal_access_tokens.c.owner_user_id.in_(user_ids)
                )
            )
            await session.execute(
                user_events.delete().where(user_events.c.target_user_id.in_(user_ids))
            )
            await session.execute(
                audit_log.delete().where(
                    or_(
                        audit_log.c.actor_user_id.in_(user_ids),
                        audit_log.c.resource_id.in_([str(user_id) for user_id in user_ids]),
                    )
                )
            )
            await session.execute(
                local_credentials.delete().where(local_credentials.c.user_id.in_(user_ids))
            )
            await session.execute(users.delete().where(users.c.id.in_(user_ids)))


@pytest.mark.asyncio
async def test_a_token_counts_only_where_the_running_sign_in_signs_its_owner_in(
    store, engine
):
    """The issuer each account is stored under decides which mode admits its token.

    A local account comes from ``create_local_account``, an OIDC account
    from a login whose ``iss`` ends in a slash. Each token counts under
    its own mode, the OIDC one despite the slash, and answers 401 under
    the other mode with a stored ``pat.rejected`` row for
    ``foreign_issuer``. Tokens live in the default tenant, so the
    accounts do too, and the test removes exactly its own rows.
    """
    factory = build_session_factory(engine)
    lifecycle = PostgresUserLifecycleTransaction(
        session_factory=factory, app_role=APP_ROLE, source_issuer=None
    )
    marker = uuid.uuid4().hex[:12]
    admin_id, local_id, idp_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    try:
        async with factory() as session:
            async with session.begin():
                await session.execute(
                    users.insert().values(
                        id=admin_id,
                        tenant_id="default",
                        issuer=IDP_ISSUER,
                        subject=f"pat-sign-in-admin-{marker}",
                        email=f"admin-{marker}@pat-sign-in.example",
                        email_verified=True,
                        display_name="Admin",
                        instance_role="admin",
                    )
                )
        local_user = await lifecycle.create_local_account(
            tenant_id="default",
            credential=LocalCredential(
                user_id=local_id,
                subject=f"pat-sign-in-local-{marker}",
                email=f"owner-{marker}@pat-sign-in.example",
                password_hash="hash",
                display_name="Owner",
                created_at=time.time(),
            ),
            role="user",
            session=None,
            first_only=False,
            actor_user_id=admin_id,
        )
        assert local_user is not None
        now = time.time()
        idp_user = await lifecycle.provision_login(
            LoginCommand(
                tenant_id="default",
                issuer=IDP_ISSUER + "/",
                subject=f"pat-sign-in-idp-{marker}",
                email="",
                email_verified=False,
                display_name=None,
                session=AuthSession(
                    id=f"session-{uuid.uuid4()}",
                    user_id=idp_id,
                    issuer=IDP_ISSUER + "/",
                    subject=f"pat-sign-in-idp-{marker}",
                    email=None,
                    display_name=None,
                    groups=(),
                    csrf_random=uuid.uuid4().hex,
                    created_at=now,
                    expires_at=now + 3600,
                ),
            )
        )
        assert idp_user.user_id == idp_id
        service = PatService(store=store, pepper="integration-pat-pepper")
        local_token = await service.create_token(
            tenant_id="default", owner_user_id=local_id, name="local"
        )
        idp_token = await service.create_token(
            tenant_id="default", owner_user_id=idp_id, name="idp"
        )
        directory = PostgresUserDirectory(session_factory=factory, app_role=APP_ROLE)
        audit = PostgresIdentityBackend(session_factory=factory, app_role=APP_ROLE)

        def verifier(sign_in_issuer: SignInIssuer) -> PatVerifier:
            return PatVerifier(
                store=store,
                pepper="integration-pat-pepper",
                user_lookup=directory,
                audit=audit,
                sign_in_issuer=sign_in_issuer,
            )

        local_mode = verifier(SignInIssuer(LOCAL_ISSUER))
        oidc_mode = verifier(SignInIssuer(IDP_ISSUER, ignores_trailing_slashes=True))
        assert (await local_mode.verify(local_token.plaintext)).user_id == local_id
        assert (await oidc_mode.verify(idp_token.plaintext)).user_id == idp_id
        for mode, foreign in ((local_mode, idp_token), (oidc_mode, local_token)):
            with pytest.raises(HTTPException) as refused:
                await mode.verify(foreign.plaintext)
            assert refused.value.status_code == 401

        async with factory() as session:
            rejected = (
                await session.execute(
                    select(audit_log.c.resource_id, audit_log.c.detail, audit_log.c.outcome)
                    .where(
                        audit_log.c.action == "pat.rejected",
                        audit_log.c.resource_id.in_(
                            [local_token.record.token_id, idp_token.record.token_id]
                        ),
                    )
                    .order_by(audit_log.c.id)
                )
            ).all()
        # The stored outcome is what the audit filters and exports read.
        assert [(row.resource_id, row.detail.get("reason"), row.outcome) for row in rejected] == [
            (idp_token.record.token_id, "foreign_issuer", "failure"),
            (local_token.record.token_id, "foreign_issuer", "failure"),
        ]
    finally:
        await _remove_accounts(factory, [admin_id, local_id, idp_id])
