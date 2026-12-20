"""The host ports of a segment keep their contract over the memory stores.

The same checks run over the Postgres stores in ``tests/storage/test_harness_ports_postgres.py``;
the write fence of a superseded attempt exists only there, because a memory run is never reclaimed.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any

from inqtrix.harness.contracts.budget import BudgetLimits, RootBudget

import pytest

from inqtrix import aio
from inqtrix.agents.control_memory import MemoryAgentControlStore
from inqtrix.harness.contracts.context import PolicySnapshot
from inqtrix.harness.contracts.workflows import ChildRequest
from inqtrix.harness.testing import PROBE_EVENT, conformance
from inqtrix.harness.contracts.events import EventOutcome
from inqtrix.harness.events import EventCatalog, EventEmitter
from inqtrix.runs.harness_ports import ControlArtifactPort
from inqtrix.runs.memory_store import RunStore
from inqtrix.services.child_runs import ServiceChildRunPort
from inqtrix.services.interaction_port import ServiceInteractionPort
from inqtrix.services.run_service import RunService
from inqtrix.settings import AgentSettings
from tests._run_bodies import on_lane

SESSION = "sess_ports"
FIRST_CHILD = ChildRequest(origin_key="call_ports_1", workflow_id="research", question="Aktuelle Urteile?")
SECOND_CHILD = ChildRequest(origin_key="call_ports_2", workflow_id="research", question="Neue Gesetze?")


class _Registry:
    def workflow(self, mode: str) -> Any:
        del mode
        from inqtrix.research.web_research import research_workflow

        return research_workflow()


class _Resolver:
    """Resolves a child without models: the checks queue children and never run one."""

    def resolve(self, payload: dict[str, Any], *, child: bool = False) -> Any:
        assert child
        return SimpleNamespace(
            mode=payload["mode"],
            stack_name="",
            agent_overrides=dict(payload["agent_overrides"]),
            knowledge_filters={},
            agent_settings=AgentSettings(),
        )


def child_port(store) -> ServiceChildRunPort:
    """The child port of a parent in *store*, through the run service."""
    return ServiceChildRunPort(
        run_service=RunService(registry=_Registry(), runtime=SimpleNamespace(), run_store=store),
        resolver=_Resolver(),
        principal=None,
        visible_to=None,
        model_overrides={},
        knowledge_scope_explicit=False,
        knowledge_scope=None,
        answer_language_code="",
    )


def parent_context(run_id: str) -> SimpleNamespace:
    """The parent's context, as far as the port reads it."""
    return SimpleNamespace(
        run_id=run_id,
        session_id=None,
        stack_name="",
        pins=SimpleNamespace(workspace_id=None, knowledge_collection_ids=None),
        policy=PolicySnapshot(autonomy="autonomous", source_access={"web": "available", "knowledge": "available"}),
    )


def held_parent() -> tuple[threading.Event, threading.Event, Any]:
    """A parent's work that runs until released and ends as its run was asked to."""
    started, release = threading.Event(), threading.Event()

    def work(handle) -> None:
        started.set()
        release.wait(timeout=10.0)
        if handle.cancel_event.is_set():
            handle.cancel("client_requested_cancel")
        else:
            handle.complete({"answer": "fertig"})

    return started, release, on_lane(work)


async def _every_run(run_id: str) -> bool:
    del run_id
    return True


def _port(control, run_id, *, session_id=SESSION, run_readable=_every_run):
    return ControlArtifactPort(
        control, run_id=run_id, session_id=session_id, fence_attempt=None, run_readable=run_readable
    )


def _emitter(store, run_id: str, fence_attempt: int | None = None) -> EventEmitter:
    """The segment's emitter over *store*, as the segment opener builds it."""

    async def write(events):
        return await store.aflush_events(run_id, events, fence_attempt)

    emitter = EventEmitter(write, EventCatalog.build([]), segment_id=f"seg_{run_id}_1", attempt=fence_attempt or 1)
    emitter.start()
    return emitter


@pytest.mark.asyncio
async def test_documents_keep_the_port_contract_in_memory():
    await conformance.check_artifact_documents(_port(MemoryAgentControlStore(), "run_a"), artifact_id="art_ports_doc")


@pytest.mark.asyncio
async def test_a_document_of_an_unreadable_run_reads_as_missing_in_memory():
    control = MemoryAgentControlStore()

    async def all_but_run_b(run_id: str) -> bool:
        return run_id != "run_b"

    await conformance.check_unreadable_run(
        _port(control, "run_a", run_readable=all_but_run_b), _port(control, "run_b"), artifact_id="art_ports_foreign"
    )


@pytest.mark.asyncio
async def test_a_document_of_another_session_reads_as_missing_in_memory():
    control = MemoryAgentControlStore()
    await conformance.check_other_session(
        _port(control, "run_a"), _port(control, "run_c", session_id="sess_other"), artifact_id="art_ports_session"
    )


@pytest.mark.asyncio
async def test_a_segment_without_a_session_reads_no_documents_in_memory():
    await conformance.check_without_session(
        _port(MemoryAgentControlStore(), "run_a", session_id=None), artifact_id="art_ports_alone"
    )


@pytest.mark.asyncio
async def test_events_reach_the_running_run_in_order_in_memory():
    store = RunStore(max_concurrent=1, max_queue_size=4, completed_ttl_seconds=60, event_buffer_size=64)
    started, release = threading.Event(), threading.Event()

    def work(handle) -> None:
        started.set()
        assert release.wait(timeout=10.0)
        handle.complete({"answer": "fertig"})

    summary = await store.asubmit(
        mode="research", workflow_contract=1, question="Probe", stack_name="default", work=on_lane(work)
    )
    run_id = summary["run_id"]
    try:
        assert await aio.run_blocking(started.wait, 10.0)
        port = _emitter(store, run_id)
        await conformance.check_event_sink(port, lambda: store.aevents_snapshot(run_id))
    finally:
        release.set()
    # Once the run has ended its stream takes no event, and the flush says so instead of staying silent.
    for _ in range(200):
        if (await store.aget(run_id, visible_to=None))["status"] == "completed":
            break
        await asyncio.sleep(0.01)
    port.emit(PROBE_EVENT, {"probe": "late"})
    assert await port.flush() == [EventOutcome.DROPPED_TERMINAL]
    await port.aclose()


@pytest.mark.asyncio
async def test_a_document_is_written_after_the_events_queued_before_it():
    order: list[str] = []

    class _Control:
        async def upsert_artifact(self, **kwargs: Any) -> Any:
            order.append("write")
            return SimpleNamespace(revision=1)

    async def before_write() -> None:
        order.append("flush")

    port = ControlArtifactPort(
        _Control(),  # type: ignore[arg-type]
        run_id="run_a",
        session_id=None,
        fence_attempt=None,
        run_readable=lambda run_id: asyncio.sleep(0, result=True),
        before_write=before_write,
    )
    await port.upsert(
        kind="deliverable", title="t", content_markdown="x", payload={}, refs=(), artifact_id="art_1",
        expected_revision=0,
    )

    assert order == ["flush", "write"]


@pytest.mark.asyncio
async def test_rounds_keep_the_port_contract_in_memory():
    control = MemoryAgentControlStore()
    await conformance.check_interaction_rounds(
        ServiceInteractionPort(control=control, run_id="run_a"),
        ServiceInteractionPort(control=control, run_id="run_b"),
        other_run_id="run_b",
        clarification_id="clr_ports_round",
    )


@pytest.mark.asyncio
async def test_children_keep_the_port_contract_in_memory():
    # The parent holds the one slot and the queue takes one run more: the first child fits, the second finds it full.
    store = RunStore(max_concurrent=1, max_queue_size=1, completed_ttl_seconds=60, event_buffer_size=64)
    started, release, work = held_parent()
    parent = await store.asubmit(
        root_budget=RootBudget(tier="tief", limits=BudgetLimits()),
        mode="research", workflow_contract=1, question="Eltern", stack_name="default", work=work, kind="agent"
    )
    try:
        assert await aio.run_blocking(started.wait, 10.0)
        await conformance.check_child_runs(
            child_port(store), parent_context(parent["run_id"]), first=FIRST_CHILD, second=SECOND_CHILD
        )
    finally:
        await store.acancel(parent["run_id"])
        release.set()
        # The parent's body ends its run from its thread, over this loop: the test waits for that end, or
        # the loop closes under the body's last call and leaves its coroutine never awaited.
        await store.aclose()
    assert (await store.aget(parent["run_id"], visible_to=None))["status"] == "cancelled"
    children = await store.achildren(parent["run_id"])
    assert [row["status"] for row in children] == ["cancelled"], children
