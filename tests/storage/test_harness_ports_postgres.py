"""On Postgres too, the host ports of a segment keep their contract.

The same checks run over the memory stores in ``tests/harness/test_harness_ports.py``. Only here
can a reclaimed run show that a write of the superseded attempt lands nowhere.
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from copy import copy

from inqtrix.harness.contracts.budget import BudgetLimits, RootBudget

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, insert, select

from inqtrix import aio
from inqtrix.harness.testing import PROBE_EVENT, conformance
from inqtrix.harness.contracts.events import EventOutcome
from inqtrix.runs.harness_ports import ControlArtifactPort
from tests.harness.test_harness_ports import _emitter
from inqtrix.runs.postgres_store import PostgresRunStore
from inqtrix.services.interaction_port import ServiceInteractionPort
from inqtrix.storage.db import build_engine, build_session_factory
from inqtrix.storage.agent_control_postgres import PostgresAgentControlStore
from inqtrix.storage.migrate import run_migrations
from inqtrix.storage.runs_orm import run_events, runs
from tests.harness.test_harness_ports import FIRST_CHILD, SECOND_CHILD, child_port, held_parent, parent_context

pytestmark = pytest.mark.postgres
URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")
APP_ROLE = "inqtrix_app"
WORKER = "pytest-harness-ports"
SESSION = "sess_ports_pg"


@pytest.fixture(scope="session", autouse=True)
def schema_migrated():
    # Outside the test's event loop: run_migrations drives its own.
    if URL:
        run_migrations(URL)
    yield


async def _execute(*statements) -> None:
    engine = build_engine(URL)
    try:
        async with build_session_factory(engine)() as session, session.begin():
            for statement in statements:
                await session.execute(statement)
    finally:
        await engine.dispose()


@pytest_asyncio.fixture()
async def seed_run():
    """Insert running runs claimed by this test's worker; remove them with their rows afterwards."""
    seeded: list[str] = []

    async def seed(*, attempt: int = 1) -> str:
        run_id = f"run_ports_{uuid.uuid4().hex[:12]}"
        await _execute(
            insert(runs).values(
                run_id=run_id, tenant_id="default", mode="research", kind="standard",
                workflow_contract=1, status="running", question="Porttest", stack_name="default",
                created_at=time.time(), claimed_by=WORKER, attempt=attempt,
            )
        )
        seeded.append(run_id)
        return run_id

    yield seed
    if seeded:
        await _execute(
            delete(run_events).where(run_events.c.run_id.in_(seeded)),
            delete(runs).where(runs.c.run_id.in_(seeded)),
        )


@pytest_asyncio.fixture()
async def control():
    engine = build_engine(URL)
    yield PostgresAgentControlStore(engine=engine, app_role=APP_ROLE)
    await engine.dispose()


async def _every_run(run_id: str) -> bool:
    del run_id
    return True


def _port(control, run_id, *, session_id=SESSION, fence_attempt=None, run_readable=_every_run):
    return ControlArtifactPort(
        control, run_id=run_id, session_id=session_id, fence_attempt=fence_attempt, run_readable=run_readable
    )


def _new_id() -> str:
    return f"art_ports_{uuid.uuid4().hex[:12]}"


@pytest.mark.asyncio
async def test_documents_keep_the_port_contract_on_postgres(control, seed_run):
    await conformance.check_artifact_documents(_port(control, await seed_run()), artifact_id=_new_id())


@pytest.mark.asyncio
async def test_a_document_of_an_unreadable_run_reads_as_missing_on_postgres(control, seed_run):
    run_a, run_b = await seed_run(), await seed_run()

    async def all_but_run_b(run_id: str) -> bool:
        return run_id != run_b

    await conformance.check_unreadable_run(
        _port(control, run_a, run_readable=all_but_run_b), _port(control, run_b), artifact_id=_new_id()
    )


@pytest.mark.asyncio
async def test_a_document_of_another_session_reads_as_missing_on_postgres(control, seed_run):
    run_a, run_c = await seed_run(), await seed_run()
    await conformance.check_other_session(
        _port(control, run_a), _port(control, run_c, session_id="sess_ports_pg_other"), artifact_id=_new_id()
    )


@pytest.mark.asyncio
async def test_a_segment_without_a_session_reads_no_documents_on_postgres(control, seed_run):
    await conformance.check_without_session(_port(control, await seed_run(), session_id=None), artifact_id=_new_id())


@pytest.mark.asyncio
async def test_a_superseded_attempt_writes_no_document_on_postgres(control, seed_run):
    run_id = await seed_run(attempt=2)
    await conformance.check_artifact_fence(
        _port(control, run_id, fence_attempt=1), _port(control, run_id, fence_attempt=2), artifact_id=_new_id()
    )


@pytest.mark.asyncio
async def test_events_reach_the_running_run_in_order_on_postgres(seed_run):
    run_id = await seed_run(attempt=3)
    store = PostgresRunStore(
        engine=build_engine(URL), app_role=APP_ROLE, queue=None, max_concurrent=2,
        max_queue_size=10, completed_ttl_seconds=300, worker_id=WORKER,
    )
    try:
        port = _emitter(store, run_id, 3)
        await conformance.check_event_sink(port, lambda: store.aevents_snapshot(run_id))
        await port.aclose()
    finally:
        await store.aclose()


@pytest.mark.asyncio
async def test_an_event_of_a_superseded_attempt_is_dropped_on_postgres(seed_run):
    run_id = await seed_run(attempt=3)
    store = PostgresRunStore(
        engine=build_engine(URL), app_role=APP_ROLE, queue=None, max_concurrent=2,
        max_queue_size=10, completed_ttl_seconds=300, worker_id=WORKER,
    )
    try:
        stale = _emitter(store, run_id, 2)
        await conformance.check_event_fence(stale, lambda: store.aevents_snapshot(run_id))
        await stale.aclose()
    finally:
        await store.aclose()


@pytest.mark.asyncio
async def test_a_resumed_segment_reads_only_the_attempt_markers_of_its_run_on_postgres(seed_run):
    from inqtrix.harness.contracts.events import TOOL_ATTEMPT_EVENT

    run_id = await seed_run(attempt=3)
    other_run = await seed_run(attempt=3)
    store = PostgresRunStore(
        engine=build_engine(URL), app_role=APP_ROLE, queue=None, max_concurrent=2,
        max_queue_size=10, completed_ttl_seconds=300, worker_id=WORKER,
    )
    first = {"invocation_id": "call_a", "operation_id": "editor.patch.propose", "args_sha256": "1", "attempt": 1}
    second = {**first, "invocation_id": "call_b"}
    try:
        port, other = _emitter(store, run_id, 3), _emitter(store, other_run, 3)
        port.emit(TOOL_ATTEMPT_EVENT, first)
        port.emit(PROBE_EVENT, {"text": "between"})
        port.emit(TOOL_ATTEMPT_EVENT, second)
        other.emit(TOOL_ATTEMPT_EVENT, first)
        await port.aclose()
        await other.aclose()

        markers = await store.aattempt_markers(run_id)
    finally:
        await store.aclose()

    assert [(marker["invocation_id"], marker["attempt"]) for marker in markers] == [("call_a", 1), ("call_b", 1)]


@pytest.mark.asyncio
async def test_a_segment_whose_actor_has_another_tenant_counts_the_markers_of_its_run_on_postgres(seed_run):
    """Every run row and its events stand under the default tenant; the actor of a segment may belong
    to another. The markers are read where they are written, or a call that is not idempotent would
    find no attempt before it and run a second time."""
    from inqtrix.agents.control_memory import MemoryAgentControlStore
    from inqtrix.harness.contracts.errors import AuthorizationRevoked
    from inqtrix.harness.contracts.events import TOOL_ATTEMPT_EVENT
    from inqtrix.harness.events import EventCatalog
    from inqtrix.services.execution_context import SegmentOpener
    from tests.harness.test_execution_context import ACTOR, REQUEST, _Permissions, _Probe, _run_context

    run_id = await seed_run(attempt=3)
    store = PostgresRunStore(
        engine=build_engine(URL), app_role=APP_ROLE, queue=None, max_concurrent=2,
        max_queue_size=10, completed_ttl_seconds=300, worker_id=WORKER,
    )
    marker = {"invocation_id": "call_a", "operation_id": "editor.patch.propose", "args_sha256": "1", "attempt": 1}
    context = _run_context(_Probe())
    context.run_id = run_id
    try:
        port = _emitter(store, run_id, 3)
        port.emit(TOOL_ATTEMPT_EVENT, marker)
        assert await port.flush() == [EventOutcome.LANDED]
        await port.aclose()
        opener = SegmentOpener(
            control_store=MemoryAgentControlStore(),
            run_store=store,
            permissions=_Permissions(),
            event_catalog=EventCatalog.build([]),
        )
        # The actor cannot open an unrelated session. The seeded run itself
        # has no session and must still recover its own tool attempts.
        with pytest.raises(AuthorizationRevoked):
            await opener.aopen(context, REQUEST)
        request = copy(REQUEST)
        request.session_id = ""
        opened = await opener.aopen(context, request)
        assert opened.inbox is None
    finally:
        if context.segment.closing.events is not None:
            await context.segment.closing.events.aclose()
        await store.aclose()

    assert ACTOR.tenant_id != "default"
    assert opened.context.tenant_id == ACTOR.tenant_id
    assert opened.tool_attempts == {("call_a", "editor.patch.propose", "1"): 1}


async def _queued_runs() -> int:
    """The queued runs the store counts: those of the default tenant, the only one its sessions see."""
    engine = build_engine(URL)
    try:
        async with build_session_factory(engine)() as session:
            counted = await session.scalar(
                select(func.count()).select_from(runs).where(runs.c.status == "queued", runs.c.tenant_id == "default")
            )
            return int(counted or 0)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_rounds_keep_the_port_contract_on_postgres(control, seed_run):
    run_a, run_b = await seed_run(), await seed_run()
    await conformance.check_interaction_rounds(
        ServiceInteractionPort(control=control, run_id=run_a),
        ServiceInteractionPort(control=control, run_id=run_b),
        other_run_id=run_b,
        clarification_id=f"clr_ports_{uuid.uuid4().hex[:12]}",
    )


@pytest.mark.asyncio
async def test_children_keep_the_port_contract_on_postgres():
    # The store counts the queued runs of the whole database, so its queue takes exactly one run more than the
    # database holds now; the parent holds the one slot.
    store = PostgresRunStore(
        engine=build_engine(URL), app_role=APP_ROLE, queue=None, max_concurrent=1,
        max_queue_size=await _queued_runs() + 1, completed_ttl_seconds=300, worker_id=WORKER,
    )
    started, release, work = held_parent()
    parent = await store.asubmit(
        root_budget=RootBudget(tier="tief", limits=BudgetLimits()),
        mode="research", workflow_contract=1, question="Eltern", stack_name="default", work=work, kind="agent",
        request_payload={"body": {"mode": "workspace_agent"}},
    )
    try:
        assert await aio.run_blocking(started.wait, 10.0)
        await conformance.check_child_runs(
            child_port(store), parent_context(parent["run_id"]), first=FIRST_CHILD, second=SECOND_CHILD
        )
    finally:
        await store.acancel(parent["run_id"])
        release.set()
        deadline = time.monotonic() + 10
        while (await store.aget(parent["run_id"], visible_to=None))["status"] != "cancelled":
            assert time.monotonic() < deadline, "the parent never ended"
            await asyncio.sleep(0.05)
        children = await store.achildren(parent["run_id"])
        await store.aclose()
    assert [row["status"] for row in children] == ["cancelled"], children
