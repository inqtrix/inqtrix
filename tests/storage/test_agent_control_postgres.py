"""Postgres integration tests for the agent control store (gated suite).

Lockstep with the memory tier in ``tests/test_agent_control.py``: same
state machines, same error types. The one-transaction property (the
approval decision commits or rolls back TOGETHER with the run's
``waiting -> queued`` flip) can only be proven here.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import replace
from importlib import import_module
import os
import threading
import time
import uuid
from typing import Any, Callable

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from inqtrix import aio

from inqtrix.harness.contracts.ports import (
    TERMINAL_APPROVAL_SETTLE_NOTE,
    ApprovalRecord,
    ArtifactBatchRevision,
    ArtifactLocked,
    ContextArchiveImmutable,
    PlanRecord,
    PlanTaskRecord,
)
from inqtrix.harness.contracts.ports import ClarificationNotFound, ClarificationRecord, RunAttemptFenced
from inqtrix.harness.contracts.ports import ArtifactNotFound, ArtifactRevisionConflict
from inqtrix.agents.context_archive import (
    ArchiveCursorError,
    ArchiveIntegrityError,
    catalogue_page,
    prepare_archive,
)
from inqtrix.harness.contracts.sources import ArchiveVersionConflict
from inqtrix.auth.permissions import SharePermission
from inqtrix.auth.principal import Principal, UserContext
from inqtrix.harness.contracts.errors import AuthorizationRevoked
from inqtrix.runs.postgres_store import PostgresRunStore
from inqtrix.exceptions import RunNotFound
from inqtrix.runs.records import RunActive
from inqtrix.runs.shared import answer_artifact_id
from inqtrix.services.agent_control_service import (
    AgentControlService,
)
from inqtrix.storage.agent_control_postgres import PostgresAgentControlStore
from inqtrix.storage.db import build_engine, build_session_factory
from inqtrix.storage.identity_postgres import PostgresIdentityBackend
from inqtrix.storage.migrate import run_migrations
from inqtrix.storage.agent_sessions_orm import agent_sessions

from tests.storage._canonical_users import ensure_canonical_users
from tests._segments import SegmentsHost
from tests._run_bodies import on_lane

HOST = SegmentsHost()

TEST_DATABASE_URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")

pytestmark = pytest.mark.postgres

APP_ROLE = "inqtrix_app"
OWNER_USER_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
EDITOR_USER_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")

_MIGRATION_0043 = import_module(
    "inqtrix.storage.migrations.versions."
    "0043_agent_task_execution_contract"
)


@pytest.fixture(scope="session", autouse=True)
def schema_migrated():
    if TEST_DATABASE_URL:
        run_migrations(TEST_DATABASE_URL)
    yield


@pytest_asyncio.fixture()
async def wiped():
    engine = build_engine(TEST_DATABASE_URL)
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
            # Control rows cascade with their runs.
            await session.execute(text("DELETE FROM run_events"))
            await session.execute(
                text("DELETE FROM resource_shares WHERE resource_type = 'run'")
            )
            await session.execute(text("DELETE FROM runs"))
            await session.execute(text("DELETE FROM agent_sessions"))
            await session.execute(text("DELETE FROM agent_session_groups"))
            await ensure_canonical_users(
                session, (OWNER_USER_ID, EDITOR_USER_ID)
            )
    await engine.dispose()
    yield


@pytest_asyncio.fixture()
async def run_store(wiped):
    store = PostgresRunStore(
        engine=build_engine(TEST_DATABASE_URL),
        app_role=APP_ROLE,
        queue=None,
        max_concurrent=2,
        max_queue_size=10,
        completed_ttl_seconds=300,
        worker_id="pytest-agent-control",
    )
    yield store
    await store.aclose()


@pytest_asyncio.fixture()
async def control_store(wiped):
    store = PostgresAgentControlStore(
        engine=build_engine(TEST_DATABASE_URL), app_role=APP_ROLE
    )
    yield store


@pytest.fixture()
def service(control_store, run_store):
    return AgentControlService(
        store=control_store,
        run_store=run_store,
        audit=None,
        editor_persistence=None,
        durable=True,
    )


async def _wait_for_status(
    run_store: PostgresRunStore, expected: str, run_id: str, **scope: Any
) -> None:
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if (await run_store.aget(run_id, **scope))["status"] == expected:
            return
        await asyncio.sleep(0.05)
    pytest.fail("condition was not reached before timeout")


async def _wait_until(predicate: Callable[[], bool], *, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.05)
    pytest.fail("condition was not reached before timeout")


async def _parked_agent_run(
    run_store: PostgresRunStore,
    *,
    resumed_release: threading.Event | None = None,
    session_id: str = "sess-pg",
    owner_user_id: uuid.UUID | None = None,
) -> str:
    calls = {"count": 0}

    def segmented(handle) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            handle.wait("waiting_for_approval")
            return
        if resumed_release is not None:
            assert resumed_release.wait(timeout=10.0)
        handle.complete({"answer": "fortgesetzt"})

    async def _seed_session() -> None:
        async with run_store._session("default") as session:
            await session.execute(
                pg_insert(agent_sessions)
                .values(
                    id=session_id,
                    tenant_id="default",
                    created_by_user_id=owner_user_id,
                    workspace_id=None,
                    title="Agent control fixture",
                    group_id=None,
                    items_json="[]",
                    lifecycle_status="active",
                    created_at=time.time(),
                    updated_at=time.time(),
                )
                .on_conflict_do_nothing(index_elements=(agent_sessions.c.id,))
            )

    await _seed_session()

    summary = await run_store.asubmit(
        mode="research",
        workflow_contract=1,
        question="Agentenauftrag",
        stack_name="default",
        work=on_lane(segmented),
        request_payload={"question": "x", "body": {"mode": "research"}},
        kind="agent",
        session_id=session_id,
        created_by_user_id=owner_user_id,
        created_by_tenant_id="default" if owner_user_id is not None else None,
    )
    run_id = summary["run_id"]
    visible_to = _scoped(owner_user_id) if owner_user_id is not None else None
    await _wait_for_status(run_store, "waiting_for_approval", run_id, visible_to=visible_to)
    return run_id


async def _completed_agent_child(
    run_store: PostgresRunStore,
    *,
    parent_run_id: str,
    parent_task_id: str,
    attempt: int,
    owner_user_id: uuid.UUID,
) -> str:
    def work(handle: Any) -> None:
        handle.complete({"answer": f"child attempt {attempt}"})

    summary = await run_store.asubmit(
        mode="research",
        workflow_contract=1,
        question=f"Child research attempt {attempt}",
        stack_name="default",
        work=on_lane(work),
        request_payload={
            "question": "Child research",
            "body": {
                "mode": "research",
                "parent_task_id": parent_task_id,
                "parent_task_attempt": attempt,
            },
        },
        kind="agent_child",
        parent_run_id=parent_run_id,
        root_run_id=parent_run_id,
        created_by_user_id=owner_user_id,
        created_by_tenant_id="default",
    )
    child_run_id = summary["run_id"]
    visible_to = _scoped(owner_user_id)
    await _wait_for_status(run_store, "completed", child_run_id, visible_to=visible_to)
    return child_run_id


def _scoped(user_id: uuid.UUID) -> UserContext:
    return UserContext(
        principal=Principal(
            user_id=user_id,
            kind="oidc_session",
            tenant_id="default",
            role="member",
        )
    )


async def _grant_edit_share(
    run_store: PostgresRunStore, run_id: str
) -> str:
    identity = PostgresIdentityBackend(
        session_factory=run_store._session_factory,
        app_role=APP_ROLE,
    )
    (pending,) = await (identity.create_shares(
            tenant_id="default",
            resource_type="run",
            resource_id=run_id,
            owner_user_id=OWNER_USER_ID,
            granted_by_user_id=OWNER_USER_ID,
            invitees=((EDITOR_USER_ID, SharePermission.EDIT),),
        )
    )
    accepted = await (identity.accept_share_by_id(
            tenant_id="default",
            share_id=pending.id,
            recipient_user_id=EDITOR_USER_ID,
            owner_user_id=OWNER_USER_ID,
        )
    )
    assert accepted is not None
    return pending.id


def _approval(run_id: str, *, kind: str = "tool") -> ApprovalRecord:
    """A pending approval of *kind*; by default the kernel's tool gate with
    the one action it asks about."""
    actions = [
        {
            "tool": "web_instant",
            "args": {"query": "EU AI Act Fristen"},
            "summary": "Websuche",
        }
    ]
    return ApprovalRecord(
        approval_id=f"apr_{uuid.uuid4().hex[:8]}",
        run_id=run_id,
        kind=kind,
        payload={"actions": actions} if kind == "tool" else {},
    )


@pytest.mark.asyncio
async def test_decision_and_resume_commit_together(service, run_store):
    resumed_release = threading.Event()
    run_id = await _parked_agent_run(
        run_store, resumed_release=resumed_release
    )
    approval = await service.store.create_approval(_approval(run_id))

    try:
        decided, summary, replayed = await service.decide_approval(
            run_id=run_id,
            approval_id=approval.approval_id,
            decision="approve",
            note="",
            principal=None,
        )
    finally:
        resumed_release.set()

    assert not replayed
    assert decided.status == "approved"
    assert summary["status"] in {"queued", "running", "completed"}
    await _wait_for_status(run_store, "completed", run_id)

    events = await run_store.asubscribe(run_id)
    try:
        decision_event = next(
            event
            for event in events.replay
            if event["type"] == "inqtrix.agent.approval.decided"
        )
        resumed = [
            event
            for event in events.replay
            if event["type"] == "inqtrix.run.queued"
            and event["data"].get("resumed")
        ]
        assert len(resumed) == 1
        assert resumed[0]["sequence"] < decision_event["sequence"]
    finally:
        events.close()


@pytest.mark.asyncio
async def _insert_stored_rows(
    *,
    plans: tuple[PlanRecord, ...] = (),
    tasks: tuple[PlanTaskRecord, ...] = (),
    approvals: tuple[ApprovalRecord, ...] = (),
) -> None:
    """Rows of a mission run as stored data, written with direct SQL: no
    write path of the store accepts a plan or a plan approval any more."""
    from sqlalchemy import insert

    from inqtrix.storage.agent_control_orm import run_approvals, run_plan_tasks, run_plans

    engine = build_engine(TEST_DATABASE_URL)
    try:
        async with build_session_factory(engine)() as session:
            async with session.begin():
                for plan in plans:
                    await session.execute(insert(run_plans).values(
                        plan_id=plan.plan_id, tenant_id="default", run_id=plan.run_id,
                        version=plan.version, status=plan.status, created_by=plan.created_by,
                        summary_markdown=plan.summary_markdown,
                        assumptions=list(plan.assumptions),
                        success_criteria=list(plan.success_criteria),
                        reason=plan.reason, created_at=plan.created_at,
                    ))
                for task in tasks:
                    await session.execute(insert(run_plan_tasks).values(
                        task_id=task.task_id, tenant_id="default", plan_id=task.plan_id,
                        run_id=task.run_id, ordinal=task.ordinal, title=task.title,
                        tool_kind=task.tool_kind, status=task.status,
                        child_run_id=task.child_run_id,
                    ))
                for approval in approvals:
                    await session.execute(insert(run_approvals).values(
                        approval_id=approval.approval_id, tenant_id="default",
                        run_id=approval.run_id, kind=approval.kind, status=approval.status,
                        subject_type=approval.subject_type, subject_id=approval.subject_id,
                        payload=dict(approval.payload), decision=approval.decision,
                        created_at=approval.created_at or time.time(),
                    ))
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_migration_backfills_legacy_decided_plan_subject(
    service, run_store
):
    run_id = await _parked_agent_run(run_store)
    approval = ApprovalRecord(
        approval_id="apr-legacy-subject",
        run_id=run_id,
        kind="plan",
        subject_type="plan",
        payload={"plan_version": 1},
    )
    await _insert_stored_rows(
        plans=(
            PlanRecord(
                plan_id="plan-legacy-subject",
                run_id=run_id,
                version=1,
                status="proposed",
                created_by="agent",
                created_at=time.time(),
            ),
        ),
        approvals=(approval,),
    )
    engine = build_engine(TEST_DATABASE_URL)
    factory = build_session_factory(engine)
    try:
        async with factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        "UPDATE run_approvals SET subject_id = '', "
                        "status = 'approved', decision = 'approve' "
                        "WHERE approval_id = :approval_id"
                    ),
                    {"approval_id": approval.approval_id},
                )
                await session.execute(
                    text(_MIGRATION_0043._APPROVAL_SUBJECT_BACKFILL_SQL)
                )
                subject_id = (
                    await session.execute(
                        text(
                            "SELECT subject_id FROM run_approvals "
                            "WHERE approval_id = :approval_id"
                        ),
                        {"approval_id": approval.approval_id},
                    )
                ).scalar_one()
    finally:
        await engine.dispose()

    assert subject_id == "plan-legacy-subject"


@pytest.mark.asyncio
async def test_deleting_child_run_clears_task_reference_without_deleting_task(
    control_store, run_store
) -> None:
    run_id = await _parked_agent_run(run_store, owner_user_id=OWNER_USER_ID)
    child_run_id = await _completed_agent_child(
        run_store,
        parent_run_id=run_id,
        parent_task_id="research",
        attempt=1,
        owner_user_id=OWNER_USER_ID,
    )
    plan = PlanRecord(
        plan_id="plan-child-reference-pg",
        run_id=run_id,
        version=1,
        status="approved",
        created_by="agent",
        created_at=1767225600.0,
    )
    task = PlanTaskRecord(
        task_id="research",
        plan_id=plan.plan_id,
        run_id=run_id,
        ordinal=0,
        title="Research",
        tool_kind="web_research",
        status="running",
        child_run_id=child_run_id,
    )
    await _insert_stored_rows(plans=(plan,), tasks=(task,))

    await run_store.adelete(child_run_id, requester_user_id=OWNER_USER_ID)

    with pytest.raises(RunNotFound):
        await run_store.aget(child_run_id, visible_to=_scoped(OWNER_USER_ID))
    stored_plan, stored_tasks = await control_store.get_plan(run_id)
    assert stored_plan == plan
    assert stored_tasks == [replace(task, child_run_id=None)]


@pytest.mark.asyncio
async def test_decision_rolls_back_when_run_is_not_waiting(service, run_store):
    """The decision CAS lives inside the resume transaction — a run
    that is no longer waiting leaves the approval untouched."""
    run_id = await _parked_agent_run(run_store)
    approval = await service.store.create_approval(_approval(run_id))
    await run_store.acancel(run_id)
    await _wait_for_status(run_store, "cancelled", run_id)

    with pytest.raises(RunActive):
        await service.decide_approval(
            run_id=run_id,
            approval_id=approval.approval_id,
            decision="approve",
            note="",
            principal=None,
        )

    stored = await service.store.get_approval(run_id, approval.approval_id)
    assert stored.status == "pending"
    events = await run_store.asubscribe(run_id)
    try:
        assert "inqtrix.agent.approval.decided" not in {
            event["type"] for event in events.replay
        }
    finally:
        events.close()


@pytest.mark.asyncio
async def test_clarification_answer_resumes(service, run_store):
    run_id = await _parked_agent_run(run_store)
    clarification = await service.store.create_clarification(
        ClarificationRecord(
            clarification_id=f"clr_{uuid.uuid4().hex[:8]}",
            run_id=run_id,
            question="Zeitraum?",
            options=({"id": "q1", "label": "Q1"},),
        )
    )

    answered, _summary, replayed = await service.answer_clarification(
        run_id=run_id,
        clarification_id=clarification.clarification_id,
        answer="Das erste Quartal",
        option_id=None,
        principal=None,
    )

    assert not replayed
    assert answered.status == "answered"
    assert answered.answer == "Das erste Quartal"
    await _wait_for_status(run_store, "completed", run_id)

    # Replay of the same answer is idempotent, a different one conflicts.
    _answered, _summary2, replayed = await service.answer_clarification(
        run_id=run_id,
        clarification_id=clarification.clarification_id,
        answer="Das erste Quartal",
        option_id=None,
        principal=None,
    )
    assert replayed


@pytest.mark.asyncio
async def test_two_waiting_children_accept_only_their_own_question_once(service, run_store):
    """Exercise stored child interactions independently of the available delegation profiles."""
    from types import SimpleNamespace

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from inqtrix.harness.contracts.events import CLARIFICATION_REQUESTED_EVENT
    from inqtrix.server.routers.agent_runs import build_router

    owner = _scoped(OWNER_USER_ID)
    caller = owner
    app = FastAPI()
    app.include_router(build_router(SimpleNamespace(
        run_store=run_store, agent_control_service=service, auth_provider=None,
        principal_dependency=lambda: caller.principal, user_context_dependency=lambda: caller,
    )))
    parent = await _parked_agent_run(run_store, owner_user_id=OWNER_USER_ID)

    async def ask(handle):
        rid = handle.run_id
        rows = await service.list_clarifications(rid)
        if rows:
            [row] = rows
            await handle.complete({"answer": row.answer})
            return
        question = await service.store.create_clarification(
            ClarificationRecord(run_id=rid, clarification_id=f"clr_{rid}", question="Which region?")
        )
        await handle.aemit(CLARIFICATION_REQUESTED_EVENT, {"clarification_id": question.clarification_id})
        await handle.wait("waiting_for_input")

    async def child(key):
        run = await run_store.asubmit(
            mode="research", workflow_contract=1, question=key, stack_name="default", work=ask,
            request_payload={"question": key, "body": {"mode": "research", "origin_key": key}},
            kind="agent_child", parent_run_id=parent, root_run_id=parent,
            created_by_user_id=OWNER_USER_ID, created_by_tenant_id="default",
        )
        await _wait_for_status(run_store, "waiting_for_input", run["run_id"], visible_to=owner)
        return run["run_id"]

    first, second = await asyncio.gather(child("north"), child("south"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for rid in (first, second):
            page = await run_store.asubscribe(rid, after=0, visible_to=owner, stream=False)
            replay = [page.link(event) for event in page.replay]
            assert not page.has_more
            assert [e["prev_sequence"] for e in replay] == list(range(len(replay)))
            [row] = (await client.get(f"/v1/runs/{rid}/clarifications")).json()["data"]
            assert (row["status"], row["clarification_id"]) == ("pending", f"clr_{rid}")
            assert [e["data"]["clarification_id"] for e in replay if e["type"] == CLARIFICATION_REQUESTED_EVENT] == [
                row["clarification_id"]
            ]
            assert [e["sequence"] for e in replay] == list(range(1, len(replay) + 1))

        async def answer(run, target, text):
            path = f"/v1/runs/{run}/clarifications/clr_{target}"
            return (await client.post(path, json={"answer": text})).status_code

        caller = _scoped(EDITOR_USER_ID)
        assert await answer(first, first, "North") == 404
        caller = owner
        assert await answer(second, first, "North") == 404
        for rid, text in ((first, "North"), (second, "South")):
            assert (await run_store.aget(rid, visible_to=owner))["status"] == "waiting_for_input"
            assert await answer(rid, rid, text) == 200
            await _wait_for_status(run_store, "completed", rid, visible_to=owner)
            assert await answer(rid, rid, text) == 200
            assert await answer(rid, rid, "Other") == 409
            other = second if rid == first else first
            assert await answer(rid, other, text) == 404
            [saved] = await service.list_clarifications(rid)
            assert (saved.answer, saved.answered_by_user_id) == (text, OWNER_USER_ID)
            assert (await run_store.aget(rid, visible_to=owner))["timing"]["resume_count"] == 1


@pytest.mark.asyncio
async def test_artifact_matrix_and_revisions(service, run_store, control_store):
    run_id = await _parked_agent_run(run_store)
    await control_store.upsert_artifact(
        run_id=run_id,
        kind="memo",
        session_id="sess-pg",
        title="Memo",
        status="ready",
        content_markdown="# V1",
        payload={},
        refs=[{"label": "K1"}],
        updated_by="agent",
        artifact_id="art_pg",
    )
    # Session upsert without id finds the memo and bumps the revision.
    bumped = await control_store.upsert_artifact(
        run_id=run_id,
        kind="memo",
        session_id="sess-pg",
        title="Memo",
        status="ready",
        content_markdown="# V2",
        payload={},
        refs=[],
        updated_by="agent",
    )
    assert bumped.artifact_id == "art_pg"
    assert bumped.revision == 2

    with pytest.raises(ArtifactRevisionConflict) as conflict:
        await service.user_update_artifact(
            run_id=run_id,
            artifact_id="art_pg",
            content_markdown="# stale",
            expected_revision=1,
            principal=None,
        )
    assert conflict.value.current_revision == 2

    edited = await service.user_update_artifact(
        run_id=run_id,
        artifact_id="art_pg",
        content_markdown="# V3",
        expected_revision=2,
        principal=None,
    )
    assert edited.revision == 3
    assert edited.updated_by == "user"

    await control_store.upsert_artifact(
        run_id=run_id,
        kind="memo",
        session_id="sess-pg",
        title="Memo",
        status="writing",
        content_markdown="# V4",
        payload={},
        refs=[],
        updated_by="agent",
    )
    with pytest.raises(ArtifactLocked):
        await service.user_update_artifact(
            run_id=run_id,
            artifact_id="art_pg",
            content_markdown="# x",
            expected_revision=4,
            principal=None,
        )

    artifact, revisions = await control_store.get_artifact(run_id, "art_pg")
    assert artifact.revision == 4
    assert [row.revision for row in revisions] == [4, 3, 2, 1]
    old, _ = await control_store.get_artifact(run_id, "art_pg", revision=1)
    assert old.content_markdown == "# V1"

    page, cursor = await control_store.list_artifacts(run_id, limit=10)
    assert [row.artifact_id for row in page] == ["art_pg"]
    assert cursor is None
    assert page[0].content_markdown == ""


@pytest.mark.asyncio
async def test_line_delta_and_rename_lockstep_postgres(
    service, run_store, control_store
):
    """The line delta on the REAL SQL paths: the upsert returns the write's
    line delta (reads stay None), the batch CAS counts per row, and the
    rename is metadata-only (no revision, no revision row)."""
    run_id = await _parked_agent_run(run_store)
    created = await control_store.upsert_artifact(
        run_id=run_id,
        kind="deliverable",
        session_id="sess-pg-p9",
        title="Bericht",
        status="ready",
        content_markdown="eins\nzwei",
        payload={},
        refs=[],
        updated_by="agent",
        artifact_id="art_pg_p9",
    )
    assert (created.lines_added, created.lines_removed) == (2, 0)
    updated = await control_store.upsert_artifact(
        run_id=run_id,
        kind="deliverable",
        session_id="sess-pg-p9",
        title="Bericht",
        status="ready",
        content_markdown="eins\ndrei\nvier",
        payload={},
        refs=[],
        updated_by="agent",
        artifact_id="art_pg_p9",
        expected_revision=1,
    )
    assert (updated.lines_added, updated.lines_removed) == (2, 1)
    read, _ = await control_store.get_artifact(run_id, "art_pg_p9")
    assert read.lines_added is None and read.lines_removed is None

    rows = await control_store.revise_session_artifacts_atomically(
        run_id=run_id,
        session_id="sess-pg-p9",
        revisions=[
            ArtifactBatchRevision(
                artifact_id="art_pg_p9",
                expected_revision=2,
                content_markdown="eins\ndrei\nvier\nfuenf",
            )
        ],
    )
    assert (rows[0].lines_added, rows[0].lines_removed) == (1, 0)

    renamed = await service.rename_artifact(
        run_id=run_id,
        artifact_id="art_pg_p9",
        title="Bericht V2",
        principal=None,
    )
    assert renamed.title == "Bericht V2"
    assert renamed.revision == 3
    row, revisions = await control_store.get_artifact(run_id, "art_pg_p9")
    assert row.title == "Bericht V2"
    assert row.revision == 3
    assert len(revisions) == 3
    with pytest.raises(ArtifactNotFound):
        await service.rename_artifact(
            run_id=run_id,
            artifact_id="art_pg_unbekannt",
            title="X",
            principal=None,
        )


@pytest.mark.asyncio
async def test_late_user_artifact_changes_preserve_durable_terminal_log(
    service, run_store, control_store, monkeypatch, caplog,
):
    run_id = await _parked_agent_run(run_store, owner_user_id=OWNER_USER_ID)
    caller = _scoped(OWNER_USER_ID)
    await control_store.upsert_artifact(
        run_id=run_id, kind="deliverable", session_id="sess-pg", title="Original",
        status="ready", content_markdown="Original body", payload={}, refs=[],
        updated_by="agent", artifact_id="late-user-artifact",
    )
    await run_store.acomplete(run_id, {"answer": "Finished"})
    before = (await run_store.asubscribe(run_id, visible_to=caller, stream=False)).replay
    emitted = []
    original_aemit = run_store.aemit
    async def aemit(*args, **kwargs):
        emitted.append(args)
        return await original_aemit(*args, **kwargs)
    monkeypatch.setattr(run_store, "aemit", aemit)
    caplog.clear()
    edited = await service.user_update_artifact(
        run_id=run_id, artifact_id="late-user-artifact", content_markdown="Edited body",
        expected_revision=1, principal=caller.principal, visible_to=caller,
    )
    renamed = await service.rename_artifact(
        run_id=run_id, artifact_id="late-user-artifact", title="Renamed",
        principal=caller.principal, visible_to=caller,
    )
    assert edited.revision == renamed.revision == 2
    stored, revisions = await control_store.get_artifact(run_id, "late-user-artifact")
    assert (stored.title, stored.content_markdown) == ("Renamed", "Edited body")
    assert len(revisions) == 2
    assert emitted == []
    assert (await run_store.asubscribe(run_id, visible_to=caller, stream=False)).replay == before
    assert not [r for r in caplog.records if r.levelname in {"WARNING", "ERROR"}]


@pytest.mark.asyncio
async def test_revoked_editor_cannot_update_artifact_postgres(
    service, run_store, control_store
) -> None:
    run_id = await _parked_agent_run(run_store, owner_user_id=OWNER_USER_ID)
    share_id = await _grant_edit_share(run_store, run_id)
    await control_store.upsert_artifact(
        run_id=run_id,
        kind="memo",
        session_id="sess-revoked-editor-pg",
        title="Memo",
        status="ready",
        content_markdown="# V1",
        payload={},
        refs=[],
        updated_by="agent",
        artifact_id="art-revoked-editor-pg",
    )
    editor = _scoped(EDITOR_USER_ID)
    edited = await service.user_update_artifact(
        run_id=run_id,
        artifact_id="art-revoked-editor-pg",
        content_markdown="# V2",
        expected_revision=1,
        principal=editor.principal,
        visible_to=editor,
    )
    assert edited.revision == 2
    identity = PostgresIdentityBackend(
        session_factory=run_store._session_factory,
        app_role=APP_ROLE,
    )
    revoked = await (identity.revoke_share_by_id(
            tenant_id="default",
            share_id=share_id,
            revoked_by_user_id=OWNER_USER_ID,
            owner_user_id=OWNER_USER_ID,
        )
    )
    assert revoked is not None

    with pytest.raises(RunNotFound):
        await service.user_update_artifact(
            run_id=run_id,
            artifact_id="art-revoked-editor-pg",
            content_markdown="# forbidden",
            expected_revision=2,
            principal=editor.principal,
            visible_to=editor,
        )
    stored, _revisions = await control_store.get_artifact(
        run_id, "art-revoked-editor-pg"
    )
    assert stored.revision == 2
    assert stored.content_markdown == "# V2"


@pytest.mark.asyncio
async def test_revoked_effective_actor_cannot_persist_runtime_artifact_postgres(
    run_store, control_store
) -> None:
    """Agent writes lock the same live run/share boundary as user edits."""
    release = threading.Event()
    run_id = await _parked_agent_run(
        run_store,
        resumed_release=release,
        owner_user_id=OWNER_USER_ID,
        session_id="sess-runtime-revoke-pg",
    )
    share_id = await _grant_edit_share(run_store, run_id)
    editor = _scoped(EDITOR_USER_ID)
    try:
        await run_store.aresume_run(
            run_id,
            actor_user_id=EDITOR_USER_ID,
            execution_scopes=frozenset({"agent:write"}),
        )
        await _wait_for_status(run_store, "running", run_id, visible_to=editor)
        identity = PostgresIdentityBackend(
            session_factory=run_store._session_factory,
            app_role=APP_ROLE,
        )
        revoked = await (identity.revoke_share_by_id(
                tenant_id="default",
                share_id=share_id,
                revoked_by_user_id=OWNER_USER_ID,
                owner_user_id=OWNER_USER_ID,
            )
        )
        assert revoked is not None

        with pytest.raises(AuthorizationRevoked):
            await control_store.upsert_artifact(
                run_id=run_id,
                kind="memo",
                session_id="sess-runtime-revoke-pg",
                title="Forbidden",
                status="writing",
                content_markdown="must not land",
                payload={},
                refs=[],
                updated_by="agent",
                artifact_id="art-runtime-revoke-pg",
            )
        with pytest.raises(ArtifactNotFound):
            await control_store.get_artifact(
                run_id, "art-runtime-revoke-pg"
            )
    finally:
        release.set()
        await _wait_for_status(run_store, "failed", run_id, visible_to=_scoped(OWNER_USER_ID))


@pytest.mark.asyncio
async def test_concurrent_first_memo_insert_surfaces_conflict_not_integrityerror(
    run_store, control_store
):
    """Two runs of the same session doing a first-ever memo write must not
    abort with a raw IntegrityError.

    ``expected_revision=0`` promises "I expect to CREATE; a concurrently
    inserted row is a conflict." The insert branch ignored that and raised a
    raw IntegrityError on the partial-unique/PK collision, which _flush_memo's
    reconcile loop (catches only ArtifactRevisionConflict) could not absorb.
    Now the loser gets a reconcilable ArtifactRevisionConflict whether it lost
    the insert race (ON CONFLICT DO NOTHING) or found the row already present
    (the CAS guard) — never a 500. A few rounds raise the odds of the true
    interleave; the invariant (exactly one success, the other a conflict, no
    raw error) must hold every round.
    """
    for round_index in range(6):
        run_id = await _parked_agent_run(
            run_store,
            session_id=f"sess-race-run-{round_index}",
        )
        artifact_id = f"art_race_{round_index}_memo"
        session_id = f"sess-race-{round_index}"

        async def first_write(marker: str):
            return await control_store.upsert_artifact(
                run_id=run_id,
                kind="memo",
                session_id=session_id,
                title="Memo",
                status="writing",
                content_markdown=marker,
                payload={},
                refs=[],
                updated_by="agent",
                artifact_id=artifact_id,
                expected_revision=0,
            )

        results = await asyncio.gather(
            first_write("# A"), first_write("# B"), return_exceptions=True
        )
        oks = [r for r in results if not isinstance(r, Exception)]
        raw = [
            r
            for r in results
            if isinstance(r, Exception)
            and not isinstance(r, ArtifactRevisionConflict)
        ]
        assert raw == [], f"round {round_index}: raw error escaped: {raw}"
        assert len(oks) == 1, f"round {round_index}: {results}"

        artifact, _ = await control_store.get_artifact(run_id, artifact_id)
        assert artifact.revision == 1


@pytest.mark.asyncio
async def test_session_memo_lineage_and_agent_cas_on_postgres(
    service, run_store, control_store
):
    """Postgres lockstep for the cross-run memo read + agent-side CAS."""
    run1 = await _parked_agent_run(run_store, session_id="sess-pg-lin")
    await control_store.upsert_artifact(
        run_id=run1,
        kind="memo",
        session_id="sess-pg-lin",
        title="Memo",
        status="ready",
        content_markdown="# Turn 1",
        payload={},
        refs=[],
        updated_by="agent",
        artifact_id="art_pg_lin",
    )
    edited = await service.user_update_artifact(
        run_id=run1,
        artifact_id="art_pg_lin",
        content_markdown="# Turn 1 + Nutzer",
        expected_revision=1,
        principal=None,
    )
    assert edited.revision == 2

    prior = await control_store.get_session_artifact_by_id("sess-pg-lin", "art_pg_lin")
    assert prior.revision == 2
    assert prior.content_markdown == "# Turn 1 + Nutzer"

    await run_store.acancel(run1)
    await _wait_for_status(run_store, "cancelled", run1)
    run2 = await _parked_agent_run(run_store, session_id="sess-pg-lin")
    with pytest.raises(ArtifactRevisionConflict) as conflict:
        await control_store.upsert_artifact(
            run_id=run2,
            kind="memo",
            session_id="sess-pg-lin",
            title="Memo",
            status="writing",
            content_markdown="# stale base",
            payload={},
            refs=[],
            updated_by="agent",
            artifact_id="art_pg_lin",
            expected_revision=1,
        )
    assert conflict.value.current_revision == 2
    advanced = await control_store.upsert_artifact(
        run_id=run2,
        kind="memo",
        session_id="sess-pg-lin",
        title="Memo",
        status="writing",
        content_markdown="# Turn 2",
        payload={},
        refs=[],
        updated_by="agent",
        artifact_id="art_pg_lin",
        expected_revision=2,
    )
    assert advanced.revision == 3
    # expected_revision=0 = "expect to create": an existing row conflicts.
    with pytest.raises(ArtifactRevisionConflict) as insert_conflict:
        await control_store.upsert_artifact(
            run_id=run2,
            kind="memo",
            session_id="sess-pg-lin",
            title="Memo",
            status="ready",
            content_markdown="# would clobber",
            payload={},
            refs=[],
            updated_by="agent",
            artifact_id="art_pg_lin",
            expected_revision=0,
        )
    assert insert_conflict.value.current_revision == 3


@pytest.mark.asyncio
async def test_kernel_kinds_pass_the_db_checks(service, run_store, control_store):
    """Migration 0040 gate: tool approvals + deliverable artifacts persist.

    The offline stores never see the CHECK constraints — only a live
    Postgres proves migration 0040 widened ``ck_run_approvals_kind`` and
    ``ck_run_artifacts_kind`` to match the constants.
    """
    run_id = await _parked_agent_run(run_store)
    approval = await service.store.create_approval(
        ApprovalRecord(
            approval_id="apr_tool_pg",
            run_id=run_id,
            kind="tool",
            payload={
                "actions": [
                    {"tool": "web_instant", "args": {"query": "EU AI Act"}}
                ]
            },
        )
    )
    stored = await control_store.get_approval(run_id, approval.approval_id)
    assert stored.kind == "tool"
    assert stored.payload["actions"][0]["args"] == {"query": "EU AI Act"}

    artifact = await control_store.upsert_artifact(
        run_id=run_id,
        kind="deliverable",
        session_id="sess-pg",
        title="E-Mail-Entwurf",
        status="ready",
        content_markdown="# Entwurf",
        payload={"deliverable_kind": "email"},
        refs=[],
        updated_by="agent",
        artifact_id="art_deliverable_pg",
    )
    assert artifact.kind == "deliverable"
    assert artifact.payload == {"deliverable_kind": "email"}


@pytest.mark.asyncio
async def test_multi_deliverable_and_atomic_batch_cas(run_store, control_store):
    run_id = await _parked_agent_run(run_store)
    first = await control_store.upsert_artifact(
        run_id=run_id,
        kind="deliverable",
        session_id="sess-pg",
        title="One",
        status="ready",
        content_markdown="old one",
        payload={"stable": 1},
        refs=[{"url": "https://example.com/one"}],
        updated_by="agent",
        artifact_id="art_pg_one",
    )
    second = await control_store.upsert_artifact(
        run_id=run_id,
        kind="deliverable",
        session_id="sess-pg",
        title="Two",
        status="ready",
        content_markdown="old two",
        payload={"stable": 2},
        refs=[{"url": "https://example.com/two"}],
        updated_by="agent",
        artifact_id="art_pg_two",
    )
    from sqlalchemy import event

    statements = []

    def record_columns(_conn, _cursor, statement, _parameters, _context, _many):
        if "FROM run_artifacts" in statement:
            statements.append(statement)

    engine = control_store._session_factory.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", record_columns)
    try:
        rows = await control_store.list_session_artifacts("sess-pg")
    finally:
        event.remove(engine, "before_cursor_execute", record_columns)
    [query] = statements
    assert "content_markdown" not in query
    assert all(not row.content_markdown for row in rows)
    assert [(row.artifact_id, row.refs, row.payload) for row in rows] == [
        (item.artifact_id, item.refs, item.payload) for item in (first, second)
    ]
    assert {row.artifact_id for row in rows if row.kind == "deliverable"} == {
        first.artifact_id,
        second.artifact_id,
    }

    revised = await control_store.revise_session_artifacts_atomically(
        run_id=run_id,
        session_id="sess-pg",
        revisions=[
            ArtifactBatchRevision(first.artifact_id, 1, "new one"),
            ArtifactBatchRevision(second.artifact_id, 1, "new two"),
        ],
    )
    assert [row.revision for row in revised] == [2, 2]
    assert revised[0].payload == {"stable": 1}
    assert tuple(revised[0].refs) == ({"url": "https://example.com/one"},)


@pytest.mark.asyncio
async def test_multiple_sessionless_deliverables(run_store, control_store):
    run_id = await _parked_agent_run(run_store)
    first = await control_store.upsert_artifact(
        run_id=run_id,
        kind="deliverable",
        session_id=None,
        title="One",
        status="ready",
        content_markdown="one",
        payload={},
        refs=[],
        updated_by="agent",
        artifact_id="art_sessionless_pg_one",
    )
    second = await control_store.upsert_artifact(
        run_id=run_id,
        kind="deliverable",
        session_id=None,
        title="Two",
        status="ready",
        content_markdown="two",
        payload={},
        refs=[],
        updated_by="agent",
        artifact_id="art_sessionless_pg_two",
    )

    assert first.artifact_id != second.artifact_id
    rows, _cursor = await control_store.list_artifacts(
        run_id, kind="deliverable", limit=10
    )
    assert {row.artifact_id for row in rows} == {
        first.artifact_id,
        second.artifact_id,
    }


@pytest.mark.asyncio
async def test_control_rows_cascade_with_their_run(service, run_store, control_store):
    run_id = await _parked_agent_run(run_store)
    approval = await service.store.create_approval(_approval(run_id))
    await control_store.upsert_artifact(
        run_id=run_id,
        kind="critic_report",
        session_id=None,
        title="Kritik",
        status="ready",
        content_markdown="ok",
        payload={},
        refs=[],
        updated_by="agent",
        artifact_id="art_critic",
    )
    await run_store.acancel(run_id)
    await _wait_for_status(run_store, "cancelled", run_id)
    await run_store.adelete(run_id)

    engine = build_engine(TEST_DATABASE_URL)
    try:
        factory = build_session_factory(engine)
        async with factory() as session:
            for table in ("run_approvals", "run_artifacts", "run_artifact_revisions"):
                count = (
                    await session.execute(
                        text(f"SELECT count(*) FROM {table}")
                    )
                ).scalar_one()
                assert count == 0, table
    finally:
        await engine.dispose()
    assert approval.approval_id  # silence unused warning


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["discovery", "plan", "patch", "replan"])
async def test_only_a_tool_approval_is_created_postgres(run_store, control_store, kind):
    """Postgres twin: a retired kind is refused before a row is written."""
    run_id = await _parked_agent_run(run_store)

    with pytest.raises(ValueError) as refused:
        await control_store.create_approval(
            ApprovalRecord(approval_id=f"apr_{kind}", run_id=run_id, kind=kind)
        )
    created = await control_store.create_approval(_approval(run_id))

    assert str(refused.value) == (
        f"An approval of kind {kind} is not created any more; a run asks only for "
        "tool approvals."
    )
    assert [row.approval_id for row in await control_store.list_approvals(run_id)] == [
        created.approval_id
    ]


@pytest.mark.asyncio
async def test_terminal_run_settles_control_rows_postgres(
    service, run_store, control_store
):
    """Postgres twin: writing→ready, pending approval→rejected, idempotent."""
    run_id = await _parked_agent_run(run_store)
    await control_store.upsert_artifact(
        run_id=run_id,
        kind="memo",
        session_id="sess-settle-pg",
        title="Memo",
        status="writing",
        content_markdown="# Gestreamter Stand",
        payload={},
        refs=[],
        updated_by="agent",
        artifact_id="art_settle_pg",
    )
    approval = await control_store.create_approval(_approval(run_id))
    assert (await run_store.acancel(run_id))["status"] == "cancelled"

    assert await service.reconcile_terminal_control_rows(run_id) is True

    released, _revisions = await control_store.get_artifact(
        run_id, "art_settle_pg"
    )
    assert released.status == "ready"
    assert released.revision == 1
    assert released.content_markdown == "# Gestreamter Stand"

    settled = await control_store.get_approval(run_id, approval.approval_id)
    assert settled.status == "rejected"
    assert settled.decision == ""
    assert settled.note == TERMINAL_APPROVAL_SETTLE_NOTE
    assert settled.decided_at is not None

    assert await control_store.settle_terminal_control_rows(run_id) == (0, 0)


@pytest.mark.asyncio
async def test_after_a_sweep_a_run_its_waiting_ttl_ended_keeps_no_open_approval(
    run_store, control_store, service
):
    """No ended run keeps an open approval after a sweep, whichever way it ended; a parked run keeps its own."""
    from sqlalchemy import update

    from inqtrix.storage.runs_orm import runs

    timed_out = await _parked_agent_run(run_store)
    parked = await _parked_agent_run(run_store, session_id="sess-pg-still-waiting")
    expired = await control_store.create_approval(_approval(timed_out))
    waiting = await control_store.create_approval(_approval(parked))
    async with run_store._session("default") as session:
        await session.execute(
            update(runs).where(runs.c.run_id == timed_out).values(waiting_since=time.time() - 8 * 86_400)
        )

    # The two steps of the run store's sweep, in the container's order.
    await run_store.asweep()
    await service.reconcile_ended_runs()

    assert (await run_store.aget(timed_out))["status"] == "cancelled"
    assert (await control_store.get_approval(timed_out, expired.approval_id)).status == "rejected"
    assert (await control_store.get_approval(parked, waiting.approval_id)).status == "pending"
    assert await control_store.runs_with_open_control_rows() == [parked]


@pytest.mark.asyncio
@pytest.mark.parametrize("material_location", ["result", "artifact"])
async def test_retained_evidence_reads_use_the_real_run_visibility(run_store, material_location):
    from types import SimpleNamespace

    from inqtrix.agents.kernel.deps import KernelDeps
    from tests.agents._agent_helpers import aread_selection

    control = PostgresAgentControlStore(
        engine=build_engine(TEST_DATABASE_URL, null_pool=True), app_role=APP_ROLE,
    )

    def seed(handle):
        ledger = {"searches": {
            "query_owned": {"query_id": "query_owned", "source_run_id": handle.run_id,
                            "query": "An owned source query", "provider_answer": "Only the owner can read this answer.",
                            "citations": [{"url": "https://example.org/owned", "citation_id": "citation_owned"}]},
        }}
        if material_location == "artifact":
            asyncio.run(control.upsert_artifact(
                run_id=handle.run_id, artifact_id=f"art_{handle.run_id[-12:]}_evidence",
                kind="evidence_bundle", session_id=None, title="Agent evidence",
                status="ready", content_markdown="", refs=[],
                payload={"web_search_ledger": ledger}, updated_by="agent",
            ))
        handle.complete({"answer": "Retained evidence.", **(
            {"web_search_ledger": ledger} if material_location == "result" else {}
        )})

    origin = (await run_store.asubmit(
        workflow_contract=1,
        question="Retained evidence", stack_name="default", work=on_lane(seed),
        mode="research", kind="standard", created_by_user_id=OWNER_USER_ID,
        created_by_tenant_id="default",
    ))["run_id"]
    await _wait_for_status(run_store, "completed", origin, visible_to=_scoped(OWNER_USER_ID))

    async def read_as(principal):
        reader = (await run_store.asubmit(
            workflow_contract=1,
            question="Read retained evidence", stack_name="default",
            work=lambda handle: handle.complete({"answer": "Reader ready."}),
            mode="agent_kernel", kind="agent", created_by_user_id=principal.principal.user_id,
            created_by_tenant_id="default",
        ))["run_id"]
        await _wait_for_status(run_store, "completed", reader, visible_to=principal)
        deps = KernelDeps(
            run_id=reader, control=control,
            platform=None, llm=None, model=None, reasoning_effort=None, timeout=1,
            run_service=SimpleNamespace(run_store=run_store),
            visible_to=principal,
        )

        # The kernel reads on the process loop, where the stores live.
        ref, = await deps.register_references([{"url": "https://example.org/owned", "source_run_ids": [origin]}])
        return await aread_selection(deps, reference_id=ref["reference_id"])

    owned = await read_as(_scoped(OWNER_USER_ID))
    assert owned["searches"]["query_owned"]["provider_answer"] == "Only the owner can read this answer."
    foreign = await read_as(_scoped(EDITOR_USER_ID))
    assert foreign["searches"] == {}
    assert foreign["unavailable_origins"][0]["status"] == "unavailable"


@pytest.mark.asyncio
async def test_archive_replay_is_atomic_and_does_not_duplicate_revision_bodies(run_store, control_store):
    run_id = await _parked_agent_run(run_store)
    body = " \r\n" + "ä🙂e\u0301\n" * 10_000 + "\t "
    first, replay = await asyncio.gather(*(
        control_store.put_context_archive(run_id=run_id, title="Original", text=body)
        for _ in range(2)
    ))
    assert first == replay
    assert "".join(row.content_markdown for row in first) == body
    async with control_store._session() as session:
        count = (await session.execute(text(
            "SELECT count(*) FROM run_artifact_revisions r JOIN run_artifacts a "
            "ON r.artifact_id = a.artifact_id WHERE a.run_id = :run_id"
        ), {"run_id": run_id})).scalar_one()
    assert count == 0
    row, history = await control_store.get_artifact(run_id, first[0].artifact_id, revision=1)
    assert row == first[0]
    assert [(r.revision, r.content_markdown) for r in history] == [(1, "")]
    with pytest.raises(ArtifactNotFound):
        await control_store.get_artifact(run_id, first[0].artifact_id, revision=2)
    sources = await control_store.list_context_archive_sources(run_id)
    assert len(sources) == 1 and sources[0].total_chars == len(body)


@pytest.mark.asyncio
async def test_archive_collision_rolls_back_every_new_part(run_store, control_store):
    run_id = await _parked_agent_run(run_store)
    body = "x" * 50_001
    parts = prepare_archive(run_id, "Original", body)
    collision = await control_store.upsert_artifact(
        run_id=run_id, kind="context_archive", session_id=None, title="Existing",
        status="ready", content_markdown="preserve", payload={}, refs=[],
        updated_by="agent", artifact_id=parts[-1].artifact_id,
    )
    before, _ = await control_store.get_artifact(run_id, collision.artifact_id)
    with pytest.raises(ArchiveIntegrityError):
        await control_store.put_context_archive(run_id=run_id, title="Original", text=body)
    listed, _ = await control_store.list_artifacts(run_id)
    assert [row.artifact_id for row in listed] == [collision.artifact_id]
    after, _ = await control_store.get_artifact(run_id, collision.artifact_id)
    assert before == after


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["upsert", "user_update", "rename", "batch"])
async def test_archive_rejects_mutation_in_postgres(operation, run_store, control_store, service):
    run_id = await _parked_agent_run(run_store)
    row, = await control_store.put_context_archive(run_id=run_id, title="Original", text="preserve")
    with pytest.raises(ContextArchiveImmutable):
        if operation == "upsert":
            await control_store.upsert_artifact(
                run_id=run_id, kind="context_archive", session_id=None, title="Changed",
                status="ready", content_markdown="changed", payload={}, refs=[],
                updated_by="agent", artifact_id=row.artifact_id,
            )
        elif operation == "user_update":
            await service.user_update_artifact(
                run_id=run_id, artifact_id=row.artifact_id, content_markdown="changed",
                expected_revision=1, principal=None,
            )
        elif operation == "rename":
            await service.rename_artifact(
                run_id=run_id, artifact_id=row.artifact_id, title="Changed", principal=None,
            )
        else:
            await control_store.revise_session_artifacts_atomically(
                run_id=run_id, session_id=None,
                revisions=[ArtifactBatchRevision(row.artifact_id, 1, "changed")],
            )
    current, _ = await control_store.get_artifact(run_id, row.artifact_id)
    assert current == row


@pytest.mark.asyncio
async def test_postgres_archive_reads_selected_text_and_refuses_corrupted_parts(run_store, control_store):
    from sqlalchemy import event

    run_id = await _parked_agent_run(run_store)
    body = "a" * 19_999 + "🙂\r\n" + "b" * 40_000 + "END"
    rows = await control_store.put_context_archive(run_id=run_id, title="Original", text=body)
    fingerprint = hashlib.sha256(body.encode()).hexdigest()
    statements = []

    def record_statement(_conn, _cursor, statement, parameters, _context, _many):
        statements.append((statement, parameters))

    engine = control_store._session_factory.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", record_statement)
    try:
        window = await control_store.read_context_archive(
            run_id, rows[0].artifact_id, offset=19_990, max_chars=40, content_hash=fingerprint,
        )
    finally:
        event.remove(engine, "before_cursor_execute", record_statement)
    assert window.text == body[19_990:20_030]
    assert window.offset == 19_990 and window.end == 20_030
    body_reads = [(sql, args) for sql, args in statements if "content_markdown" in sql]
    assert len(body_reads) == 1
    # The body query fetches only overlapping parts, not the full source.
    assert set(body_reads[0][1]) == {run_id, rows[0].artifact_id, rows[1].artifact_id}
    with pytest.raises(ValueError, match="fingerprint"):
        await control_store.read_context_archive(run_id, rows[0].artifact_id, offset=20_000)
    with pytest.raises(ArchiveVersionConflict):
        await control_store.read_context_archive(run_id, rows[0].artifact_id, content_hash="stale")
    direct = await control_store.read_context_archive(run_id, rows[1].artifact_id)
    assert direct.offset == 20_000 and direct.text == body[20_000:40_000]
    async with control_store._session() as session:
        await session.execute(text(
            "UPDATE run_artifacts SET content_markdown = :body WHERE artifact_id = :id"
        ), {"body": "corrupted", "id": rows[0].artifact_id})
    with pytest.raises(ArchiveIntegrityError):
        await control_store.read_context_archive(run_id, rows[0].artifact_id)


@pytest.mark.asyncio
async def test_postgres_catalogue_continuations_bind_complete_snapshot_including_legacy(run_store, control_store):
    run_id = await _parked_agent_run(run_store)
    for index in range(4):
        await control_store.put_context_archive(
            run_id=run_id, title=f"Original {index}", text=str(index) * 25_000,
        )
    await control_store.upsert_artifact(
        run_id=run_id, kind="context_archive", session_id=None, title="Legacy",
        status="ready", content_markdown="stored legacy", payload={}, refs=[],
        updated_by="agent", artifact_id="legacy",
    )
    entries = await control_store.list_context_archive_sources(run_id)
    first = catalogue_page(run_id, entries, limit=3)
    last = catalogue_page(run_id, entries, cursor=first.next_cursor, limit=3)
    assert len(first.entries) == 3 and len(last.entries) == 2
    assert len({entry.source_id for entry in (*first.entries, *last.entries)}) == 5
    assert last.entries[-1].fidelity == "legacy_rendered_text"
    assert last.entries[-1].total_chars == 13
    await control_store.put_context_archive(run_id=run_id, title="Added", text="after first page")
    with pytest.raises(ArchiveCursorError):
        catalogue_page(run_id, await control_store.list_context_archive_sources(run_id), cursor=first.next_cursor)


@pytest.mark.asyncio
async def test_sessionless_archive_and_batch_revision_cannot_cross_runs(run_store, control_store):
    run_id = await _parked_agent_run(run_store)
    foreign_run = await _parked_agent_run(run_store, session_id="other-session")
    row, = await control_store.put_context_archive(run_id=run_id, title="Original", text="private")
    with pytest.raises(ArtifactNotFound):
        await control_store.read_context_archive(foreign_run, row.artifact_id)
    assert await control_store.list_context_archive_sources(foreign_run) == []
    legacy = await control_store.upsert_artifact(
        run_id=run_id, kind="context_archive", session_id=None, title="Legacy",
        status="ready", content_markdown="preserve", payload={}, refs=[],
        updated_by="agent", artifact_id="legacy",
    )
    with pytest.raises(ArtifactNotFound):
        await control_store.revise_session_artifacts_atomically(
            run_id=foreign_run, session_id=None,
            revisions=[ArtifactBatchRevision(legacy.artifact_id, 1, "changed")],
        )
    current, _ = await control_store.get_artifact(run_id, legacy.artifact_id)
    assert current.content_markdown == "preserve" and current.revision == 1


@pytest.mark.asyncio
async def test_private_checkpoint_originals_use_owner_reader_and_hide_product_routes(run_store, control_store):
    from inqtrix.harness.contracts.sources import text_hash
    from inqtrix.agents.context_sources import encode_source
    from inqtrix.plugins.context.ports import ContextReadInput
    from inqtrix.harness.contracts.errors import OperationError
    from inqtrix.project.agent_sessions_postgres import PostgresAgentSessionStore
    from inqtrix.services.agent_sessions_service import AgentSessionsService
    from inqtrix.services.agent_source_service import AgentSourceService

    run_id = await _parked_agent_run(run_store, owner_user_id=OWNER_USER_ID)
    body = " \r\nPrivate checkpoint ä🙂e\u0301\t " * 1000
    rows = await control_store.put_context_archive(run_id=run_id, title="Transcript", text=body,
        transcript={"schema": 1, "checkpoint_id": "checkpoint-version", "format": "checkpoint_json"})
    assert await control_store.list_artifacts(run_id) == ([], None)
    assert await control_store.list_context_archive_sources(run_id) == []
    for action in (control_store.get_artifact, control_store.read_context_archive):
        with pytest.raises(ArtifactNotFound):
            await action(run_id, rows[0].artifact_id)
    metadata = await control_store.list_source_artifacts([run_id])
    assert len(metadata) == len(rows) and all(row.content_markdown == "" for row in metadata)
    sessions = PostgresAgentSessionStore(engine=build_engine(TEST_DATABASE_URL), app_role=APP_ROLE)
    source = AgentSourceService(sessions=AgentSessionsService(store=sessions, run_store=run_store),
                               run_store=run_store, control=control_store)
    owner = _scoped(OWNER_USER_ID)
    context = HOST.open(principal=owner.principal, visible_to=owner, run_id=run_id)
    metadata = await run_store.asource_run_catalogue("sess-pg", visible_to=owner)
    assert len(metadata) == 1 and set(metadata[0]) == {"run_id", "question", "kind", "mode", "status", "created_at"}
    assert await run_store.asource_run_catalogue("sess-pg", visible_to=_scoped(EDITOR_USER_ID)) == []
    ref = encode_source("transcript", run_id, rows[0].artifact_id, text_hash(body))
    first = await source.read(ContextReadInput(source_id=ref), context)
    assert first.text == body[:20_000] and first.next_read
    second = await source.read(ContextReadInput(**first.next_read), context)
    assert first.text + second.text == body
    reader = _scoped(EDITOR_USER_ID)
    with pytest.raises(OperationError):
        await source.read(ContextReadInput(source_id=ref), HOST.reopen(context, principal=reader.principal, visible_to=reader))


@pytest.mark.asyncio
async def test_a_role_run_is_no_conversation_source_and_names_its_profile(run_store):
    """An internal role child holds nothing but material its parent already read."""
    parent = await _parked_agent_run(run_store, owner_user_id=OWNER_USER_ID)
    owner = _scoped(OWNER_USER_ID)

    async def submit_child(body: dict) -> str:
        summary = await run_store.asubmit(
            mode="research",
            workflow_contract=1,
            question="Review the outputs.", stack_name="default",
            work=lambda handle: handle.complete({"answer": ""}),
            request_payload={"question": "Review the outputs.", "body": {"mode": "agent_kernel", **body}},
            kind="agent_child", parent_run_id=parent, root_run_id=parent,
            created_by_user_id=OWNER_USER_ID, created_by_tenant_id="default",
        )
        await _wait_for_status(run_store, "completed", summary["run_id"], visible_to=owner)
        return summary["run_id"]

    role = await submit_child({"work_profile": "review", "origin_key": "role-review"})
    delegated = await submit_child({"origin_key": "call_research"})
    listed = {row["run_id"] for row in await run_store.asource_run_catalogue("sess-pg", visible_to=owner)}
    assert {parent, delegated} <= listed
    assert role not in listed
    assert (await run_store.aget(role, visible_to=owner))["work_profile"] == "review"
    assert "work_profile" not in await run_store.aget(delegated, visible_to=owner)


@pytest.mark.asyncio
async def test_saved_conversation_retains_originals_and_aggregate_delete_removes_them(run_store, control_store):
    from sqlalchemy import update
    from inqtrix.storage.runs_orm import runs

    run_id = await _parked_agent_run(run_store)
    await control_store.put_context_archive(run_id=run_id, title="Transcript", text="Keep original",
        transcript={"schema": 1, "checkpoint_id": "checkpoint-version", "format": "checkpoint_json"})
    await run_store.acancel(run_id)
    ordinary = await run_store.asubmit(mode="research", workflow_contract=1, question="Ordinary", stack_name="fixture", work=lambda h: h.complete({"answer": "Done"}))
    await _wait_for_status(run_store, "completed", ordinary["run_id"])
    async def backdate():
        async with run_store._session("default") as session:
            await session.execute(update(runs).where(runs.c.run_id.in_([run_id, ordinary["run_id"]]))
                                  .values(finished_at=time.time() - 400))
    await backdate()
    await run_store.asweep()
    assert (await run_store.aget(run_id))["run_id"] == run_id
    with pytest.raises(RunNotFound):
        await run_store.aget(ordinary["run_id"])
    assert len(await control_store.list_context_archive_sources(run_id, include_private=True)) == 1
    async def tombstone():
        async with run_store._session("default") as session:
            await session.execute(agent_sessions.update().where(agent_sessions.c.id == "sess-pg")
                .values(lifecycle_status="deleting", deletion_operation_id="del_saved_original", deletion_stage="queued"))
    await tombstone()
    assert (await run_store.aget(run_id))["run_id"] == run_id
    arguments = dict(tenant_id="default", requester_user_id=None, workspace_id=None, run_ids=(run_id,))
    await run_store.aprepare_agent_session_aggregate_deletion("sess-pg", **arguments)
    await run_store.adelete_agent_session_aggregate("sess-pg", **arguments)
    assert await control_store.list_source_artifacts([run_id]) == []
    assert not any((await run_store.aagent_session_residuals("sess-pg", **arguments)).values())


# -- older mission runs, as stored ------------------------------------------ #

STORED_READING = {
    "documents": [{"document_id": "kd_2", "title": "Betriebsanweisung", "total_chars": 9000,
                   "text_read_to_end": True, "windows_planned": 1, "windows_analysed": 1,
                   "extraction_status": "recorded", "findings_cited": 1}],
    "questions": ["Welche Fristen gelten?"], "findings": [{"id": "F1"}], "collection_documents": 2,
}
"""A document task's reading in the form a mission task stored it."""

STORED_DOCUMENT_TASK = {
    "task_id": "t1",
    "title": "Betriebsanweisung lesen",
    "tool_kind": "file_analysis",
    "objective": "Fristen finden",
    "status": "completed",
    "result_summary": "Die Frist beträgt 30 Tage.",
    "result_payload": {
        "document_analysis": STORED_READING,
        "evidence": [{"label": "K1", "document_id": "kd_2", "chunk_index": 4,
                      "excerpt": "Die Frist beträgt 30 Tage."}],
    },
}
"""A completed document task row of a mission plan, as stored."""


async def _stored_mission_run(
    run_store: PostgresRunStore,
    *,
    session_id: str,
    plan_tasks: list[dict[str, Any]] | None,
) -> str:
    """A completed mission run of OWNER's session, stored as an older run is.

    The run is admitted and completed through the store like every run, and
    then carries the retired mode, as its stored row does. Its plan and task
    rows are written with direct SQL: no write path for them is left, and
    the readers serve the rows as they are stored. ``None`` stores no plan,
    like an imported run.
    """
    from sqlalchemy import insert, update

    from inqtrix.storage.agent_control_orm import run_plan_tasks, run_plans
    from inqtrix.storage.runs_orm import runs

    engine = build_engine(TEST_DATABASE_URL)
    factory = build_session_factory(engine)
    try:
        async with factory() as session:
            async with session.begin():
                await session.execute(
                    pg_insert(agent_sessions)
                    .values(
                        id=session_id,
                        tenant_id="default",
                        created_by_user_id=OWNER_USER_ID,
                        workspace_id=None,
                        title="Older mission",
                        group_id=None,
                        items_json="[]",
                        lifecycle_status="active",
                        created_at=time.time(),
                        updated_at=time.time(),
                    )
                    .on_conflict_do_nothing(index_elements=(agent_sessions.c.id,))
                )
        summary = await run_store.asubmit(
            mode="research",
            workflow_contract=1,
            question="Welche Fristen gelten?",
            stack_name="default",
            work=lambda handle: handle.complete({"answer": "Die Frist beträgt 30 Tage."}),
            request_payload={
                "question": "Welche Fristen gelten?",
                "body": {"mode": "workspace_agent"},
            },
            kind="agent",
            session_id=session_id,
            created_by_user_id=OWNER_USER_ID,
            created_by_tenant_id="default",
        )
        run_id = summary["run_id"]
        await _wait_for_status(
            run_store, "completed", run_id, visible_to=_scoped(OWNER_USER_ID)
        )
        async with factory() as session:
            async with session.begin():
                await session.execute(
                    update(runs)
                    .where(runs.c.run_id == run_id)
                    .values(mode="workspace_agent")
                )
                if plan_tasks is not None:
                    plan_id = f"plan_{run_id[-12:]}"
                    await session.execute(
                        insert(run_plans).values(
                            plan_id=plan_id,
                            tenant_id="default",
                            run_id=run_id,
                            version=1,
                            status="approved",
                            created_by="agent",
                            summary_markdown="Fristen aus der Anweisung belegen.",
                            created_at=time.time(),
                        )
                    )
                    for ordinal, task in enumerate(plan_tasks):
                        await session.execute(
                            insert(run_plan_tasks).values(
                                tenant_id="default",
                                plan_id=plan_id,
                                run_id=run_id,
                                ordinal=ordinal,
                                **task,
                            )
                        )
    finally:
        await engine.dispose()
    return run_id


async def _stored_rows(run_id: str) -> dict[str, int]:
    """How many rows of *run_id* each table holds, counted with direct SQL."""
    engine = build_engine(TEST_DATABASE_URL)
    try:
        async with build_session_factory(engine)() as session:
            return {
                table: (
                    await session.execute(
                        text(f"SELECT count(*) FROM {table} WHERE run_id = :run_id"),
                        {"run_id": run_id},
                    )
                ).scalar_one()
                for table in ("runs", "run_plans", "run_plan_tasks")
            }
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_deleting_a_session_removes_an_older_mission_run_with_its_plan(run_store):
    """The deletion of a session leaves no row of an older mission run behind:
    not the run, not its plan, not its tasks."""
    session_id = "sess-pg-mission-delete"
    run_id = await _stored_mission_run(
        run_store, session_id=session_id, plan_tasks=[dict(STORED_DOCUMENT_TASK)]
    )
    assert await _stored_rows(run_id) == {
        "runs": 1, "run_plans": 1, "run_plan_tasks": 1,
    }, "precondition: the run is stored with its plan"
    arguments = dict(
        tenant_id="default", requester_user_id=OWNER_USER_ID, workspace_id=None, run_ids=(run_id,),
    )

    await run_store.aprepare_agent_session_aggregate_deletion(session_id, **arguments)
    await run_store.adelete_agent_session_aggregate(session_id, **arguments)

    assert await _stored_rows(run_id) == {"runs": 0, "run_plans": 0, "run_plan_tasks": 0}
    assert not any((await run_store.aagent_session_residuals(session_id, **arguments)).values())


@pytest.mark.asyncio
async def test_the_kernel_reads_the_readings_of_an_older_mission_plan(run_store):
    """A kernel turn in a session with older mission runs reads the plan of
    one through the real store: its document task's reading reaches the
    review as a record. The mission runs are origins of references the turn
    cites. A mission run without plan rows, like an imported one, reads as
    having none, and is no gap."""
    from types import SimpleNamespace

    from inqtrix.agents.kernel.deps import KernelDeps
    from inqtrix.agents.kernel.evidence_read import build_review_evidence

    session_id = "sess-pg-mission-read"
    with_plan = await _stored_mission_run(
        run_store, session_id=session_id, plan_tasks=[dict(STORED_DOCUMENT_TASK)]
    )
    imported = await _stored_mission_run(run_store, session_id=session_id, plan_tasks=None)
    deps = KernelDeps(
        run_id="run_kernel_followup",
        control=PostgresAgentControlStore(
            engine=build_engine(TEST_DATABASE_URL, null_pool=True), app_role=APP_ROLE,
        ),
        platform=None, llm=None, model=None, reasoning_effort=None, timeout=1,
        run_service=SimpleNamespace(run_store=run_store),
        visible_to=_scoped(OWNER_USER_ID),
    )

    references = [
        {"label": "W1", "url": "https://example.org/plan", "source_run_id": with_plan},
        {"label": "W2", "url": "https://example.org/import", "source_run_id": imported},
    ]

    def review() -> dict[str, Any]:
        return build_review_evidence(deps, references, language="de")

    # Kernel code runs on the transition lane, where it may reach the loop.
    context = await aio.run_legacy_segment(review)

    assert [(record["basis_id"], record["scope"]) for record in context["run_diagnostics"]] == [
        (f"diagnostic:{with_plan}:t1:document_analysis", "document_analysis"),
    ]
    (record,) = context["run_diagnostics"]
    assert (record["values"]["complete"], record["values"]["verified_sources"]) == (
        True, ["source:" + KernelDeps.reference_id({"document_id": "kd_2", "chunk_index": 4})],
    )
    assert context["unavailable_origins"] == []


async def _running_agent_run(run_store: PostgresRunStore, release: threading.Event) -> tuple[str, int]:
    """An agent run whose body holds it in ``running`` until *release*; with the attempt that owns it."""

    def held(handle: Any) -> None:
        release.wait(timeout=10.0)
        handle.complete({"answer": "done"})

    summary = await run_store.asubmit(
        mode="research",
        workflow_contract=1,
        question="Agentenauftrag",
        stack_name="default",
        work=on_lane(held),
        request_payload={"question": "x", "body": {"mode": "research"}},
        kind="agent",
    )
    run_id = summary["run_id"]
    await _wait_for_status(run_store, "running", run_id)
    async with run_store._session("default") as session:
        attempt = await session.scalar(text("SELECT attempt FROM runs WHERE run_id = :run_id"), {"run_id": run_id})
    return run_id, int(attempt)


def _round(run_id: str, clarification_id: str = "clr_fence", question: str = "Zeitraum?") -> ClarificationRecord:
    return ClarificationRecord(clarification_id=clarification_id, run_id=run_id, question=question)


@pytest.mark.asyncio
async def test_two_racing_creates_of_one_round_store_one_row_and_both_return_it(run_store, control_store):
    """The loser of the insert reads the winner's row back instead of failing on the key."""
    run_id = await _parked_agent_run(run_store)
    for index in range(6):
        clarification_id = f"clr_race_{index}"
        results = await asyncio.gather(
            control_store.create_clarification(_round(run_id, clarification_id, "Erste?")),
            control_store.create_clarification(_round(run_id, clarification_id, "Zweite?")),
            return_exceptions=True,
        )
        assert not [r for r in results if isinstance(r, Exception)], f"round {index}: {results}"
        assert results[0] == results[1]
        stored = [c for c in await control_store.list_clarifications(run_id) if c.clarification_id == clarification_id]
        assert stored == [results[0]]


@pytest.mark.asyncio
async def test_a_round_id_of_another_run_is_not_found_not_returned(run_store, control_store):
    first = await _parked_agent_run(run_store, session_id="sess-own-a")
    second = await _parked_agent_run(run_store, session_id="sess-own-b")
    await control_store.create_clarification(_round(first))

    with pytest.raises(ClarificationNotFound):
        await control_store.create_clarification(_round(second))

    assert await control_store.list_clarifications(second) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["other attempt", "stop requested"])
async def test_a_superseded_attempt_stores_no_round(run_store, control_store, fault):
    """The row lock decides: only the attempt that owns a running, not stopping run may ask."""
    release = threading.Event()
    run_id, attempt = await _running_agent_run(run_store, release)
    try:
        # The owning attempt asks.
        stored = await control_store.create_clarification(_round(run_id, "clr_owner"), expected_run_attempt=attempt)
        assert stored.clarification_id == "clr_owner"
        if fault == "stop requested":
            async with run_store._session("default") as session:
                await session.execute(
                    text("UPDATE runs SET cancel_requested = true WHERE run_id = :run_id"), {"run_id": run_id}
                )
            expected = attempt
        else:
            expected = attempt + 1

        with pytest.raises(RunAttemptFenced):
            await control_store.create_clarification(_round(run_id, "clr_late"), expected_run_attempt=expected)

        assert [c.clarification_id for c in await control_store.list_clarifications(run_id)] == ["clr_owner"]
    finally:
        release.set()


# -- the answer's draft and the text a stop cut off ---------------------- #


def _answer(run_id: str, status: str, content: str) -> dict[str, Any]:
    """One write of the run's answer artifact, as the kernel and the publisher make it."""
    return dict(
        run_id=run_id, kind="answer", session_id=None, title="Antwort", status=status,
        content_markdown=content, payload={}, refs=[], updated_by="agent",
        artifact_id=answer_artifact_id(run_id),
    )


async def _request_stop(run_store: PostgresRunStore, run_id: str) -> None:
    """The run row as a user's stop leaves it."""
    async with run_store._session("default") as session:
        await session.execute(
            text("UPDATE runs SET cancel_requested = true WHERE run_id = :run_id"), {"run_id": run_id}
        )


async def _set_attempt(run_store: PostgresRunStore, run_id: str, attempt: int) -> None:
    """The run row as a takeover by *attempt* leaves it."""
    async with run_store._session("default") as session:
        await session.execute(
            text("UPDATE runs SET attempt = :attempt WHERE run_id = :run_id"), {"run_id": run_id, "attempt": attempt}
        )


async def _keep(control_store: PostgresAgentControlStore, run_id: str, attempt: int, text_so_far: str = "Der Satz bric"):
    return await control_store.keep_interrupted_answer(
        run_id=run_id, artifact_id=answer_artifact_id(run_id), title="Antwort",
        content_markdown=text_so_far, expected_run_attempt=attempt,
    )


@pytest.mark.asyncio
async def test_the_draft_is_a_revision_of_the_answer(service, run_store, control_store):
    """The draft is a revision of the answer: ``draft``, while the row stays
    ``writing`` and so locked during the review. The publication stages its
    empty ``writing`` revision and finalizes ``ready``; the draft keeps its
    own text beside them."""
    run_id = await _parked_agent_run(run_store)
    artifact_id = answer_artifact_id(run_id)

    draft = await control_store.upsert_artifact(
        **_answer(run_id, "writing", "Erste Antwort."), expected_revision=0, revision_status="draft",
    )
    with pytest.raises(ArtifactLocked):
        await service.user_update_artifact(
            run_id=run_id, artifact_id=artifact_id, content_markdown="# x", expected_revision=1, principal=None,
        )
    staged = await control_store.upsert_artifact(**_answer(run_id, "writing", ""), expected_revision=draft.revision)
    await control_store.upsert_artifact(
        **_answer(run_id, "ready", "## Lage\n\nErste Antwort."), expected_revision=staged.revision,
    )

    _artifact, revisions = await control_store.get_artifact(run_id, artifact_id)
    kept, _ = await control_store.get_artifact(run_id, artifact_id, revision=draft.revision)
    assert (draft.revision, draft.status) == (1, "writing")
    assert [(row.revision, row.status) for row in revisions] == [(3, "ready"), (2, "writing"), (1, "draft")]
    assert kept.content_markdown == "Erste Antwort."


@pytest.mark.asyncio
@pytest.mark.parametrize("staged", [False, True], ids=["nothing-written", "publication-staged"])
async def test_the_stop_path_writes_its_revision_while_cancel_is_requested(run_store, control_store, staged):
    """A requested stop refuses every write of the run but its own: the text
    the stop cut off stands as the answer's ``interrupted`` revision, created
    where nothing was written yet, and the write releases the row, so a reader
    at the run's end reads that text."""
    release = threading.Event()
    run_id, attempt = await _running_agent_run(run_store, release)
    try:
        if staged:
            await control_store.upsert_artifact(
                **_answer(run_id, "writing", ""), expected_revision=0, expected_run_attempt=attempt,
            )
        await _request_stop(run_store, run_id)
        with pytest.raises(RunAttemptFenced):
            await control_store.upsert_artifact(
                **_answer(run_id, "writing", ""), expected_revision=int(staged), expected_run_attempt=attempt,
            )

        kept = await _keep(control_store, run_id, attempt)

        artifact, revisions = await control_store.get_artifact(run_id, answer_artifact_id(run_id))
        assert kept is not None
        assert (kept.revision, kept.status, kept.content_markdown) == (1 + staged, "ready", "Der Satz bric")
        assert artifact.status == "ready"
        assert [(row.revision, row.status) for row in revisions] == (
            [(2, "interrupted"), (1, "writing")] if staged else [(1, "interrupted")]
        )
    finally:
        release.set()


@pytest.mark.asyncio
async def test_the_stop_path_write_is_refused_after_a_takeover(run_store, control_store):
    """The stop's own write still belongs to its attempt: after a newer
    attempt took the run over, the old one keeps nothing."""
    release = threading.Event()
    run_id, attempt = await _running_agent_run(run_store, release)
    try:
        await _request_stop(run_store, run_id)
        await _set_attempt(run_store, run_id, attempt + 1)

        with pytest.raises(RunAttemptFenced):
            await _keep(control_store, run_id, attempt)

        with pytest.raises(ArtifactNotFound):
            await control_store.get_artifact(run_id, answer_artifact_id(run_id))
    finally:
        # The held body ends under the attempt that started it.
        await _set_attempt(run_store, run_id, attempt)
        release.set()


@pytest.mark.asyncio
async def test_the_stop_path_write_is_refused_after_the_end(run_store, control_store):
    """Once the run has ended, its stop path writes nothing any more."""
    release = threading.Event()
    run_id, attempt = await _running_agent_run(run_store, release)
    release.set()
    await _wait_for_status(run_store, "completed", run_id)

    with pytest.raises(RunAttemptFenced):
        await _keep(control_store, run_id, attempt)

    with pytest.raises(ArtifactNotFound):
        await control_store.get_artifact(run_id, answer_artifact_id(run_id))


@pytest.mark.asyncio
@pytest.mark.parametrize("complete", ["draft", "ready"])
async def test_the_stop_path_writes_nothing_over_a_draft_or_ready_revision(run_store, control_store, complete):
    """A complete answer wins over the partial text: the draft the review
    started from, also one the publication staged over, or the published
    answer stands, and the stop path writes nothing."""
    release = threading.Event()
    run_id, attempt = await _running_agent_run(run_store, release)
    try:
        if complete == "draft":
            await control_store.upsert_artifact(
                **_answer(run_id, "writing", "Entwurf."), expected_revision=0, revision_status="draft",
                expected_run_attempt=attempt,
            )
            await control_store.upsert_artifact(
                **_answer(run_id, "writing", ""), expected_revision=1, expected_run_attempt=attempt,
            )
        else:
            await control_store.upsert_artifact(
                **_answer(run_id, "writing", ""), expected_revision=0, expected_run_attempt=attempt,
            )
            await control_store.upsert_artifact(
                **_answer(run_id, "ready", "Antwort."), expected_revision=1, expected_run_attempt=attempt,
            )
        before, history = await control_store.get_artifact(run_id, answer_artifact_id(run_id))
        await _request_stop(run_store, run_id)

        kept = await _keep(control_store, run_id, attempt, "Teil")

        after, revisions = await control_store.get_artifact(run_id, answer_artifact_id(run_id))
        assert (kept, after.revision, after.content_markdown, revisions) == (
            None, before.revision, before.content_markdown, history,
        )
    finally:
        release.set()


@pytest.mark.asyncio
async def test_a_draft_the_run_never_published_is_no_finished_answer(run_store, control_store):
    """A run that ends after its draft without publishing it leaves the
    draft as an ``interrupted`` revision: the reconcile at its end releases
    the row, and the source inventory of later runs takes no text whose
    revision is not ``ready``. A published answer stays a source."""
    stopped = await _parked_agent_run(run_store, session_id="sess-pg-stopped")
    published = await _parked_agent_run(run_store, session_id="sess-pg-published")
    await control_store.upsert_artifact(
        **_answer(stopped, "writing", "Entwurf."), expected_revision=0, revision_status="draft",
    )
    await control_store.upsert_artifact(
        **_answer(published, "writing", "Entwurf."), expected_revision=0, revision_status="draft",
    )
    await control_store.upsert_artifact(**_answer(published, "writing", ""), expected_revision=1)
    await control_store.upsert_artifact(**_answer(published, "ready", "Antwort."), expected_revision=2)

    settled = await control_store.settle_terminal_control_rows(stopped)

    row, revisions = await control_store.get_artifact(stopped, answer_artifact_id(stopped))
    sources = await control_store.list_source_artifacts([stopped, published])
    assert (settled, row.status, [(r.revision, r.status) for r in revisions]) == (
        (1, 0), "ready", [(1, "interrupted")],
    )
    assert [source.artifact_id for source in sources] == [answer_artifact_id(published)]
