"""The envelope of a run's events: the version of the payload model, the segment, its attempt and the call.

Every stored event names the version of its payload model (``schema_version``, as its catalog entry sets it). An
event a segment's emitter queues names the segment and its attempt, and the call it belongs to where its
payload names one; the row a child's event projects into its parent's log carries the values of that event;
a row no segment writes (a state transition, the user's own write) names none of them. The in-process store
keeps them in its ring, and every read delivers them: the replay, the JSON page, the SSE stream and the tail.
The durable store writes them through the same sink, checked here without a database; its reads and its
migration are checked against one in ``tests/storage/``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.orm import Session

import inqtrix.runs.event_sink as event_sink
from inqtrix.agents.control_memory import MemoryAgentControlStore
from inqtrix.harness.contracts.events import (
    CHILD_PROGRESS_EVENT,
    CORE_EVENT_TYPES,
    PAYLOAD_SCHEMA_VERSION,
    RUN_CANCEL_REQUESTED_EVENT,
    TOOL_FINISHED_EVENT,
    TOOL_STARTED_EVENT,
    PendingEvent,
)
from inqtrix.harness.contracts.segments import SegmentBinding
from inqtrix.harness.events import EventCatalog
from inqtrix.runs.event_sink import LockedRunPath, append_events
from inqtrix.runs.memory_store import RunStore
from inqtrix.runs.shared import set_event_catalog
from inqtrix.services.execution_context import SegmentOpener
from tests._run_bodies import on_lane
from tests.contract._app import make_contract_client, parse_sse_frames, wait_for_run_status

SEGMENT = "seg_envelope_2"
ATTEMPT = 2
CALL = "call_c1"
DELEGATION = "call_9:0"
"""The task id a delegation gives its child: the parent's call, then the child's place in the batch."""

STARTED = {"tool": "read_evidence", "tool_call_id": CALL, "invocation_id": CALL}
FINISHED = {
    "tool": "read_evidence",
    "invocation_id": CALL,
    "outcome": "ok",
    "call_ordinal": 1,
    "snapshot": {"execution": {"limits": {"tool_calls": {"used": 1}}}},
}
OF_THE_SEGMENT = (SEGMENT, ATTEMPT, CALL)
OF_NO_SEGMENT = (None, None, None)


def _envelope(event: dict[str, Any]) -> tuple[Any, Any, Any]:
    return (event["segment_id"], event["attempt"], event["invocation_id"])


def _wait_running(store: RunStore, run_id: str) -> None:
    deadline = time.time() + 10
    while store.get(run_id)["status"] != "running":
        assert time.time() < deadline, "the run never started"
        time.sleep(0.02)


def _tree(store: RunStore, release: threading.Event) -> tuple[str, str]:
    """A running parent and a running review child a delegation of it started; both hold until *release*."""

    def hold(handle: Any) -> None:
        release.wait(20)
        handle.complete({"answer": "fertig"})

    parent = store.submit(
        mode="research",
        workflow_contract=1,
        question="parent",
        stack_name="default",
        work=on_lane(hold),
        kind="agent",
        session_id="session-envelope",
        request_payload={"question": "parent", "body": {"mode": "research"}},
    )["run_id"]
    _wait_running(store, parent)
    child = store.submit(
        mode="research",
        workflow_contract=1,
        question="child",
        stack_name="default",
        work=on_lane(hold),
        kind="agent_child",
        parent_run_id=parent,
        root_run_id=parent,
        session_id="session-envelope",
        request_payload={
            "question": "child",
            "body": {
                "mode": "research",
                "parent_task_id": DELEGATION,
                "parent_task_attempt": 1,
                "work_profile": "review",
            },
        },
    )["run_id"]
    _wait_running(store, child)
    return parent, child


async def _admit() -> None:
    return None


async def _segment_writes(store: RunStore, run_id: str, events: list[tuple[str, dict[str, Any]]]) -> None:
    """Open a segment of *run_id* the way the kernel does, queue *events* on its emitter, and end it."""
    context = SimpleNamespace(
        principal=None,
        run_id=run_id,
        workspace_id=None,
        stack_name="default",
        cancel_token=threading.Event(),
        segment=SegmentBinding(
            segment_id=SEGMENT,
            attempt=ATTEMPT,
            fence_attempt=None,
            authority=_admit,
            note_loaded_skills=lambda revisions: None,
        ),
    )
    request = SimpleNamespace(session_id="", knowledge_filters={}, skill_revisions={}, document_id="")
    opener = SegmentOpener(
        control_store=MemoryAgentControlStore(),
        run_store=store,
        permissions=None,
        event_catalog=EventCatalog.build([]),
    )
    emitter = (await opener.aopen(context, request)).context.events
    for event_type, payload in events:
        emitter.emit(event_type, payload)
    await emitter.aclose()


def _replay(store: RunStore, run_id: str) -> list[dict[str, Any]]:
    subscription = store.subscribe(run_id, stream=False)
    subscription.close()
    return list(subscription.replay)


def test_a_segments_rows_name_it_and_its_childs_row_in_the_parent_names_the_source() -> None:
    store = RunStore(max_concurrent=4, max_queue_size=8, completed_ttl_seconds=60, event_buffer_size=200)
    release = threading.Event()
    try:
        parent, child = _tree(store, release)
        asyncio.run(_segment_writes(store, child, [(TOOL_STARTED_EVENT, STARTED), (TOOL_FINISHED_EVENT, FINISHED)]))
        child_rows = _replay(store, child)
        parent_rows = _replay(store, parent)
    finally:
        release.set()

    # Each row records the version of its type: a finished call is in its second.
    assert {
        (row["type"], row["schema_version"]) for row in child_rows + parent_rows if row["type"] == TOOL_FINISHED_EVENT
    } == {(TOOL_FINISHED_EVENT, 2)}
    assert {
        row["schema_version"] for row in child_rows + parent_rows if row["type"] != TOOL_FINISHED_EVENT
    } == {PAYLOAD_SCHEMA_VERSION}
    assert [(row["type"], _envelope(row)) for row in child_rows] == [
        ("inqtrix.run.queued", OF_NO_SEGMENT),
        ("inqtrix.run.started", OF_NO_SEGMENT),
        (TOOL_STARTED_EVENT, OF_THE_SEGMENT),
        (TOOL_FINISHED_EVENT, OF_THE_SEGMENT),
    ]
    projected = [row for row in parent_rows if row["type"] == CHILD_PROGRESS_EVENT]
    assert [(row["data"]["event_type"], _envelope(row)) for row in projected] == [
        ("inqtrix.run.queued", OF_NO_SEGMENT),
        ("inqtrix.run.started", OF_NO_SEGMENT),
        (TOOL_FINISHED_EVENT, OF_THE_SEGMENT),
    ]
    assert all(_envelope(row) == OF_NO_SEGMENT for row in parent_rows if row["type"] != CHILD_PROGRESS_EVENT)
    step = projected[-1]["data"]
    assert (step["path"], step["depth"], step["parent_invocation_id"], step["task_id"]) == (
        [child],
        1,
        "call_9",
        DELEGATION,
    )


async def _tail_frame(store: Any, run_id: str) -> dict[str, Any] | None:
    """The live frame a viewer of *run_id* gets for a row a segment writes while it watches."""
    subscription = await store.asubscribe(run_id)
    try:
        for event in subscription.replay:
            subscription.link(event)
        await store.aflush_events(
            run_id,
            [PendingEvent(TOOL_STARTED_EVENT, STARTED, segment_id=SEGMENT, attempt=ATTEMPT, invocation_id=CALL)],
        )
        return await subscription.next_frame(2.0)
    finally:
        subscription.close()


def test_the_tail_the_json_page_and_the_stream_deliver_the_envelope() -> None:
    started = threading.Event()
    release = threading.Event()

    def body(handle: Any) -> None:
        started.set()
        release.wait(10)
        handle.complete({"answer": "fertig"})

    with make_contract_client() as client:
        store = client.app.state.container.run_store
        run_id = store.submit(
            mode="research", workflow_contract=1, question="Hülle", stack_name="default", work=on_lane(body)
        )["run_id"]
        try:
            assert started.wait(5)
            live = asyncio.run(_tail_frame(store, run_id))
            page = client.get(f"/v1/runs/{run_id}/events?format=json").json()["data"]
        finally:
            release.set()
        wait_for_run_status(client, run_id, "completed", timeout=5)
        with client.stream("GET", f"/v1/runs/{run_id}/events") as response:
            frames = [json.loads(data) for _name, data in parse_sse_frames(response.read().decode("utf-8"))]

    assert live is not None and live["type"] == TOOL_STARTED_EVENT
    assert (live["schema_version"], _envelope(live)) == (PAYLOAD_SCHEMA_VERSION, OF_THE_SEGMENT)
    assert live["prev_sequence"] == live["sequence"] - 1
    for delivered in (page, frames):
        assert {frame["schema_version"] for frame in delivered} == {PAYLOAD_SCHEMA_VERSION}
        assert [(frame["type"], _envelope(frame)) for frame in delivered][:3] == [
            ("inqtrix.run.queued", OF_NO_SEGMENT),
            ("inqtrix.run.started", OF_NO_SEGMENT),
            (TOOL_STARTED_EVENT, OF_THE_SEGMENT),
        ]
    assert _envelope(frames[-1]) == OF_NO_SEGMENT and frames[-1]["type"] == "inqtrix.run.completed"


class _Insert:
    """Stands in for ``insert(run_events)``: keeps the rows the sink gives it."""

    def __init__(self, table: Any) -> None:
        self.rows: list[dict[str, Any]] = []

    def values(self, rows: list[dict[str, Any]]) -> _Insert:
        self.rows = list(rows)
        return self


class _Result:
    """What the sink reads back: the child's row after the allocation, and its running parent."""

    def one(self) -> Any:
        return SimpleNamespace(
            event_seq=10,
            tenant_id="default",
            kind="agent_child",
            parent_run_id="run_parent",
            request_payload={"body": {"parent_task_id": DELEGATION, "work_profile": "review"}},
            attempt=1,
            snapshot={},
        )

    def scalar_one_or_none(self) -> str:
        return "waiting_for_children"


class _Transaction:
    """The transaction the durable sink writes in; it keeps every row an insert names and every snapshot an
    update of a run sets."""

    def __init__(self) -> None:
        self.sync_session = Session()
        self.inserted: list[dict[str, Any]] = []
        self.snapshots: list[Any] = []

    async def execute(self, statement: Any) -> _Result:
        if isinstance(statement, _Insert):
            self.inserted.extend(statement.rows)
        elif "snapshot" in (params := statement.compile().params):
            self.snapshots.append(params["snapshot"])
        return _Result()


def test_the_durable_sink_writes_the_envelope_of_each_row_and_the_projection_that_of_its_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(event_sink, "insert", _Insert)
    transaction = _Transaction()

    asyncio.run(
        append_events(
            transaction,
            LockedRunPath.of_written_run("run_child"),
            [
                PendingEvent(TOOL_STARTED_EVENT, STARTED, segment_id=SEGMENT, attempt=ATTEMPT, invocation_id=CALL),
                PendingEvent(TOOL_FINISHED_EVENT, FINISHED, segment_id=SEGMENT, attempt=ATTEMPT, invocation_id=CALL),
                PendingEvent(RUN_CANCEL_REQUESTED_EVENT, {"status": "running", "reason": "client_requested_cancel"}),
            ],
            status="running",
            project=True,
        )
    )

    assert [
        (row["run_id"], row["type"], row["schema_version"], (row["segment_id"], row["attempt"], row["invocation_id"]))
        for row in transaction.inserted
    ] == [
        ("run_child", TOOL_STARTED_EVENT, PAYLOAD_SCHEMA_VERSION, OF_THE_SEGMENT),
        ("run_child", TOOL_FINISHED_EVENT, 2, OF_THE_SEGMENT),
        ("run_child", RUN_CANCEL_REQUESTED_EVENT, PAYLOAD_SCHEMA_VERSION, OF_NO_SEGMENT),
        ("run_parent", CHILD_PROGRESS_EVENT, PAYLOAD_SCHEMA_VERSION, OF_THE_SEGMENT),
        ("run_parent", CHILD_PROGRESS_EVENT, PAYLOAD_SCHEMA_VERSION, OF_NO_SEGMENT),
    ]
    assert [row["data"]["parent_invocation_id"] for row in transaction.inserted if row["run_id"] == "run_parent"] == [
        "call_9",
        "call_9",
    ]
    # The event that carries the snapshot sets the run's and keeps it in its own row.
    assert transaction.snapshots == [FINISHED["snapshot"]]
    assert [row["data"].get("snapshot") for row in transaction.inserted if row["type"] == TOOL_FINISHED_EVENT] == [
        FINISHED["snapshot"]
    ]


def _raised_catalog() -> EventCatalog:
    """The harness's catalog in which the payload model of ``tool.started`` is in its second version."""
    return EventCatalog({
        spec.event_type: dataclasses.replace(spec, schema_version=2) if spec.event_type == TOOL_STARTED_EVENT else spec
        for spec in CORE_EVENT_TYPES
    })


def test_each_row_records_the_version_its_catalog_entry_names(monkeypatch: pytest.MonkeyPatch) -> None:
    set_event_catalog(_raised_catalog())
    monkeypatch.setattr(event_sink, "insert", _Insert)
    transaction = _Transaction()
    asyncio.run(
        append_events(
            transaction,
            LockedRunPath.of_written_run("run_child"),
            [PendingEvent(TOOL_STARTED_EVENT, STARTED), PendingEvent(TOOL_FINISHED_EVENT, FINISHED)],
            status="running",
            project=True,
        )
    )
    store = RunStore(max_concurrent=1, max_queue_size=8, completed_ttl_seconds=60, event_buffer_size=200)
    release = threading.Event()

    def hold(handle: Any) -> None:
        release.wait(20)
        handle.complete({"answer": "fertig"})

    run_id = store.submit(
        mode="research", workflow_contract=1, question="Version", stack_name="default", work=on_lane(hold)
    )["run_id"]
    try:
        store.emit(run_id, TOOL_STARTED_EVENT, STARTED)
        rows = _replay(store, run_id)
    finally:
        release.set()
    deadline = time.time() + 10
    while store.get(run_id)["status"] != "completed":
        assert time.time() < deadline, "the run never ended"
        time.sleep(0.02)

    assert [(row["type"], row["schema_version"]) for row in transaction.inserted] == [
        (TOOL_STARTED_EVENT, 2),
        (TOOL_FINISHED_EVENT, 2),
        (CHILD_PROGRESS_EVENT, PAYLOAD_SCHEMA_VERSION),
    ]
    assert [(row["type"], row["schema_version"]) for row in rows][-1] == (TOOL_STARTED_EVENT, 2)
