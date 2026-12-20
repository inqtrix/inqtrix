"""Exercise session inputs under PostgreSQL row security, retention and rollback."""

from __future__ import annotations

import importlib
import os
import uuid

import pytest
import pytest_asyncio
from alembic import command
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from inqtrix.storage.db import build_engine
from inqtrix.storage.migrate import build_alembic_config

pytestmark = pytest.mark.postgres
URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")
PREVIOUS = "0110_drop_output_text_delta"
REVISION = "0111_agent_inputs"


async def migrate(conn, revision, *, downgrade=False):
    def apply(sync):
        config = build_alembic_config(URL)
        config.attributes["connection"] = sync
        config.attributes["version_table_schema"] = sync.scalar(text("SELECT current_schema()"))
        (command.downgrade if downgrade else command.upgrade)(config, revision)

    await conn.run_sync(apply)


@pytest_asyncio.fixture()
async def database():
    """Each test owns an uncommitted schema, including the upgrade of an existing session."""
    engine = build_engine(URL, null_pool=True)
    schema = f"inqtrix_inputs_{uuid.uuid4().hex}"
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            await conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            await migrate(conn, PREVIOUS)
            await conn.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO inqtrix_app'))
            await conn.execute(text(
                "INSERT INTO agent_sessions (tenant_id, id, created_at, updated_at) VALUES "
                "('a', 'session-a', 1, 1), ('b', 'session-b', 1, 1)"
            ))
            await conn.execute(text(
                "INSERT INTO runs (tenant_id, run_id, session_id, question, created_at, mode, kind, workflow_contract) "
                "VALUES ('a', 'run-a', 'session-a', 'q', 1, 'agent_kernel', 'agent', 1), "
                "('b', 'run-b', 'session-b', 'q', 1, 'agent_kernel', 'agent', 1)"
            ))
            await migrate(conn, REVISION)
            yield conn
    finally:
        await engine.dispose()


async def insert(conn, tenant="a", *, seq=1, key=None, **changes):
    values = {
        "tenant_id": tenant, "session_id": f"session-{tenant}", "target_run_id": f"run-{tenant}",
        "input_id": f"inp_{uuid.uuid4()}", "client_key": key or uuid.uuid4(), "sequence": seq,
        "request_digest": "a" * 64, "text": "Follow up", "delivery": "next_step", "created_at": 1.0,
        **changes,
    }
    await conn.execute(text(
        f"INSERT INTO agent_inputs ({', '.join(values)}) VALUES ({', '.join(':' + k for k in values)})"
    ), values)


@pytest.mark.asyncio
async def test_inputs_enforce_tenant_visibility_and_both_parent_links(database):
    conn = database
    flags = (await conn.execute(text(
        "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = 'agent_inputs'::regclass"
    ))).one()
    assert tuple(flags) == (True, True)
    from inqtrix.storage.agent_sessions_orm import agent_inputs

    columns = await conn.execute(text(
        "SELECT attname FROM pg_attribute WHERE attrelid='agent_inputs'::regclass AND attnum > 0 AND NOT attisdropped"
    ))
    assert set(columns.scalars()) == set(agent_inputs.c.keys())
    await insert(conn, "b")
    # Earlier revisions set row_security off for the migration transaction.
    # The application normally runs in a fresh transaction with filtering on.
    await conn.execute(text("SET LOCAL row_security = on"))
    await conn.execute(text("SET LOCAL ROLE inqtrix_app"))
    await conn.execute(text("SET LOCAL inqtrix.tenant_id = 'a'"))
    await insert(conn)
    assert (await conn.execute(text("SELECT tenant_id FROM agent_inputs"))).scalars().all() == ["a"]
    with pytest.raises(DBAPIError, match="row-level security"):
        async with conn.begin_nested():
            await insert(conn, "b", seq=2)
    for mismatch in ({"session_id": "session-b"}, {"target_run_id": "run-b"}):
        with pytest.raises(IntegrityError, match="foreign key"):
            async with conn.begin_nested():
                await insert(conn, seq=2, **mismatch)


@pytest.mark.asyncio
async def test_keys_and_positions_are_unique_per_session(database):
    conn = database
    assert (await conn.execute(text("SELECT input_seq FROM agent_sessions"))).scalars().all() == [0, 0]
    key = uuid.uuid4()
    await insert(conn, key=key)
    await insert(conn, "b", key=key)
    for seq, request in [(1, uuid.uuid4()), (2, key)]:
        with pytest.raises(IntegrityError, match="unique"):
            async with conn.begin_nested():
                await insert(conn, seq=seq, key=request)
    for invalid in (
        {"seq": 0}, {"state": "consumed"}, {"state": "claimed"},
        {"delivery": "next_turn", "state": "claimed"},
        {"followup_run_id": "follow"}, {"checkpoint_message_id": "premature"},
    ):
        with pytest.raises(IntegrityError, match="check constraint"):
            async with conn.begin_nested():
                await insert(conn, **{"seq": 2, **invalid})


@pytest.mark.asyncio
async def test_run_retention_preserves_the_receipt_until_session_deletion(database):
    conn = database
    await insert(conn, delivery="next_turn", state="claimed", followup_run_id="follow")
    await conn.execute(text(
        "UPDATE agent_inputs SET state='consumed', run_attempt=1, consumed_at=2, "
        "checkpoint_message_id='agent-input:' || input_id"
    ))
    with pytest.raises(IntegrityError, match="unique"):
        async with conn.begin_nested():
            await insert(conn, seq=2, delivery="next_turn", state="claimed", followup_run_id="follow")
    await conn.execute(text("DELETE FROM runs WHERE run_id='run-a'"))
    row = (await conn.execute(text("SELECT tenant_id, target_run_id, followup_run_id, state FROM agent_inputs"))).one()
    assert tuple(row) == ("a", None, "follow", "consumed")
    await conn.execute(text("DELETE FROM agent_sessions WHERE id='session-a'"))
    assert await conn.scalar(text("SELECT count(*) FROM agent_inputs")) == 0


@pytest.mark.asyncio
async def test_downgrade_refuses_an_empty_filtered_view(database):
    conn = database
    await insert(conn, "b")
    await conn.execute(text("SET LOCAL row_security = on"))
    await conn.execute(text("SET LOCAL ROLE inqtrix_app"))
    await conn.execute(text("SET LOCAL inqtrix.tenant_id = 'a'"))
    assert await conn.scalar(text("SELECT row_security_active('agent_inputs'::regclass)"))
    assert await conn.scalar(text("SELECT count(*) FROM agent_inputs")) == 0

    def attempt(sync):
        revision = importlib.import_module(f"inqtrix.storage.migrations.versions.{REVISION}")
        with Operations.context(MigrationContext.configure(sync)):
            revision.downgrade()

    with pytest.raises(RuntimeError, match="Cannot verify agent_inputs across all tenants"):
        await conn.run_sync(attempt)


@pytest.mark.asyncio
async def test_downgrade_refuses_any_retained_input_and_round_trips_empty(database):
    conn = database
    await insert(conn, "b", state="cancelled")
    await conn.execute(text("SET LOCAL inqtrix.tenant_id = 'a'"))
    with pytest.raises(RuntimeError, match="agent_inputs"):
        async with conn.begin_nested():
            await migrate(conn, PREVIOUS, downgrade=True)
    assert await conn.scalar(text("SELECT count(*) FROM agent_inputs")) == 1
    assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == REVISION
    await conn.execute(text("DELETE FROM agent_sessions WHERE id='session-b'"))
    await migrate(conn, PREVIOUS, downgrade=True)
    assert await conn.scalar(text("SELECT to_regclass('agent_inputs')")) is None
    assert await conn.scalar(text("SELECT id FROM agent_sessions")) == "session-a"
    await migrate(conn, REVISION)
    assert await conn.scalar(text("SELECT input_seq FROM agent_sessions")) == 0


@pytest.mark.asyncio
async def test_followup_predecessor_is_tenant_bound_and_cleared_on_deletion(database):
    conn = database
    await conn.execute(text("UPDATE runs SET status = 'completed'"))
    await migrate(conn, "0112_agent_followup")
    assert (await conn.execute(text("SELECT followup_after_run_id FROM agent_sessions"))).scalars().all() == [None, None]
    assert await conn.scalar(text(
        "SELECT EXISTS (SELECT FROM pg_indexes WHERE schemaname = current_schema() "
        "AND tablename = 'agent_sessions' AND indexdef LIKE '%(tenant_id, followup_after_run_id)%')"
    ))
    with pytest.raises(IntegrityError, match="foreign key"):
        async with conn.begin_nested():
            await conn.execute(text("UPDATE agent_sessions SET followup_after_run_id = 'run-b' WHERE id = 'session-a'"))
    await conn.execute(text("UPDATE agent_sessions SET followup_after_run_id = 'run-a' WHERE id = 'session-a'"))
    await conn.execute(text("DELETE FROM runs WHERE run_id = 'run-a'"))
    assert (await conn.execute(text(
        "SELECT tenant_id, followup_after_run_id FROM agent_sessions WHERE id = 'session-a'"
    ))).one() == ("a", None)


@pytest.mark.asyncio
async def test_followup_downgrade_preserves_used_sessions_and_round_trips_empty(database):
    conn = database
    await migrate(conn, "0112_agent_followup")
    await insert(conn, "b")
    with pytest.raises(RuntimeError, match="agent_inputs"):
        async with conn.begin_nested():
            await migrate(conn, REVISION, downgrade=True)
    assert await conn.scalar(text("SELECT count(*) FROM agent_inputs")) == 1
    await conn.execute(text("DELETE FROM agent_sessions WHERE id='session-b'"))
    await conn.execute(text("UPDATE agent_sessions SET followup_after_run_id = 'run-a'"))
    await migrate(conn, REVISION, downgrade=True)
    assert await conn.scalar(text("SELECT id FROM agent_sessions")) == "session-a"
    assert not await conn.scalar(text(
        "SELECT EXISTS (SELECT FROM pg_attribute WHERE attrelid = 'agent_sessions'::regclass "
        "AND attname = 'followup_after_run_id' AND NOT attisdropped)"
    ))
    await migrate(conn, "0112_agent_followup")
    assert (await conn.execute(text("SELECT followup_after_run_id FROM agent_sessions"))).scalar_one() is None
