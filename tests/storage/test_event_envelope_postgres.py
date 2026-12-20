"""The durable store writes and delivers the envelope of a run's events: version, segment, attempt and call.

Its replay (the read behind the SSE stream and the JSON page), its tail and the projection into the parent's
log carry them as the in-process store does (``tests/contract/test_event_envelope_v2.py``). A row stored
without them, as every row stored before the revision that added them, reads version 1 and no segment,
attempt or call: the cutover leaves the old rows readable.
"""

from __future__ import annotations

import dataclasses
import threading
from typing import Any

import pytest
from sqlalchemy import text

from inqtrix.harness.contracts.events import (
    CHILD_PROGRESS_EVENT,
    CORE_EVENT_TYPES,
    PAYLOAD_SCHEMA_VERSION,
    TOOL_FINISHED_EVENT,
    TOOL_STARTED_EVENT,
    PendingEvent,
)
from inqtrix.harness.events import EventCatalog
from inqtrix.runs.postgres_store import PostgresRunStore
from inqtrix.runs.shared import event_catalog, set_event_catalog
from inqtrix.storage.db import build_engine, build_session_factory
from tests._run_bodies import on_lane
from tests.storage.test_runs_postgres import (  # noqa: F401  (fixtures)
    APP_ROLE,
    TEST_DATABASE_URL,
    engine,
    runs_schema_migrated,
    submit_noop,
    wait_for_status,
)

pytestmark = pytest.mark.postgres

SESSION = "session-envelope-pg"
SEGMENT = "seg_envelope_pg_1"
ATTEMPT = 1
CALL = "call_c1"
DELEGATION = "call_9:0"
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


@pytest.fixture()
def store(engine):  # noqa: F811
    store = PostgresRunStore(
        engine=build_engine(TEST_DATABASE_URL),
        app_role=APP_ROLE,
        queue=None,
        max_concurrent=4,
        max_queue_size=10,
        completed_ttl_seconds=300,
        worker_id="pytest-worker",
    )
    yield store
    store.close()


def _envelope(event: dict[str, Any]) -> tuple[Any, Any, Any]:
    return (event["segment_id"], event["attempt"], event["invocation_id"])


def _segment_event(event_type: str, payload: dict[str, Any]) -> PendingEvent:
    """An event as the emitter of the segment queues it."""
    return PendingEvent(event_type, payload, segment_id=SEGMENT, attempt=ATTEMPT, invocation_id=CALL)


def _holding(release: threading.Event) -> Any:
    def hold(handle: Any) -> None:
        release.wait(20)
        handle.complete({"answer": "fertig"})

    return on_lane(hold)


def _tree(store: PostgresRunStore, release: threading.Event) -> tuple[str, str]:
    """A running parent and a running review child a delegation of it started; both hold until *release*."""
    parent = submit_noop(store, kind="agent", session_id=SESSION, work=_holding(release))["run_id"]
    wait_for_status(store, parent, {"running"})
    child = store.submit(
        mode="research",
        workflow_contract=1,
        question="child",
        stack_name="default",
        work=_holding(release),
        kind="agent_child",
        parent_run_id=parent,
        root_run_id=parent,
        session_id=SESSION,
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
    wait_for_status(store, child, {"running"})
    return parent, child


def _replay(store: PostgresRunStore, run_id: str) -> list[dict[str, Any]]:
    subscription = store.subscribe(run_id, stream=False)
    subscription.close()
    return list(subscription.replay)


def test_the_replay_delivers_the_segments_envelope_and_the_projection_that_of_its_source(store) -> None:
    release = threading.Event()
    try:
        parent, child = _tree(store, release)
        store._call(
            store.aflush_events(
                child,
                [_segment_event(TOOL_STARTED_EVENT, STARTED), _segment_event(TOOL_FINISHED_EVENT, FINISHED)],
                None,
            )
        )
        child_rows = _replay(store, child)
        parent_rows = _replay(store, parent)
    finally:
        release.set()

    # Each row names the version its type's catalog entry sets: a finished call is of the second version.
    versions = {(row["type"], row["schema_version"]) for row in child_rows + parent_rows}
    assert versions == {(kind, event_catalog().spec(kind).schema_version) for kind, _version in versions}
    assert (TOOL_FINISHED_EVENT, 2) in versions
    assert [(row["type"], _envelope(row)) for row in child_rows[-2:]] == [
        (TOOL_STARTED_EVENT, OF_THE_SEGMENT),
        (TOOL_FINISHED_EVENT, OF_THE_SEGMENT),
    ]
    assert all(_envelope(row) == OF_NO_SEGMENT for row in child_rows[:-2]), "a state change named a segment"
    projected = [row for row in parent_rows if row["type"] == CHILD_PROGRESS_EVENT]
    assert [(row["data"]["event_type"], _envelope(row)) for row in projected] == [
        ("inqtrix.run.queued", OF_NO_SEGMENT),
        ("inqtrix.run.started", OF_NO_SEGMENT),
        (TOOL_FINISHED_EVENT, OF_THE_SEGMENT),
    ]
    step = projected[-1]["data"]
    assert (step["path"], step["depth"], step["parent_invocation_id"]) == ([child], 1, "call_9")


def test_the_tail_delivers_the_envelope_of_a_live_row(store) -> None:
    release = threading.Event()
    run_id = submit_noop(store, work=_holding(release))["run_id"]

    async def scenario() -> dict[str, Any]:
        stream = await store.asubscribe(run_id)
        try:
            for event in stream.replay:
                stream.link(event)
            await store.aflush_events(run_id, [_segment_event(TOOL_STARTED_EVENT, STARTED)], None)
            while True:
                frame = await stream.next_frame(10.0)
                assert frame is not None, "the segment's row never reached the viewer"
                if frame["type"] == TOOL_STARTED_EVENT:
                    return frame
        finally:
            stream.close()

    try:
        wait_for_status(store, run_id, {"running"})
        frame = store._call(scenario())
    finally:
        release.set()

    assert (frame["schema_version"], _envelope(frame)) == (PAYLOAD_SCHEMA_VERSION, OF_THE_SEGMENT)
    assert frame["prev_sequence"] == frame["sequence"] - 1


def _store_an_old_row(store: PostgresRunStore, run_id: str) -> int:
    """Append a row the way the code before the envelope did, naming none of its columns; its sequence."""

    async def _insert() -> int:
        admin = build_engine(TEST_DATABASE_URL)
        try:
            async with build_session_factory(admin)() as session:
                async with session.begin():
                    sequence = (
                        await session.execute(
                            text("UPDATE runs SET event_seq = event_seq + 1 WHERE run_id = :run_id RETURNING event_seq"),
                            {"run_id": run_id},
                        )
                    ).scalar_one()
                    await session.execute(
                        text(
                            "INSERT INTO run_events (run_id, sequence, tenant_id, type, created_at, data) "
                            "VALUES (:run_id, :sequence, 'default', 'inqtrix.progress.message', 1.0, "
                            "CAST(:data AS json))"
                        ),
                        {"run_id": run_id, "sequence": sequence, "data": '{"message": "vorher"}'},
                    )
                    return int(sequence)
        finally:
            await admin.dispose()

    return store._call(_insert())


def test_a_row_stored_without_the_envelope_reads_version_one_and_nothing_else(store) -> None:
    release = threading.Event()
    run_id = submit_noop(store, work=_holding(release))["run_id"]
    try:
        wait_for_status(store, run_id, {"running"})
        old = _store_an_old_row(store, run_id)
        store._call(store.aflush_events(run_id, [_segment_event(TOOL_STARTED_EVENT, STARTED)], None))
        rows = {row["sequence"]: row for row in _replay(store, run_id)}
    finally:
        release.set()

    assert (rows[old]["schema_version"], _envelope(rows[old]), rows[old]["data"]) == (
        1,
        OF_NO_SEGMENT,
        {"message": "vorher"},
    )
    assert (rows[old + 1]["type"], rows[old + 1]["schema_version"], _envelope(rows[old + 1])) == (
        TOOL_STARTED_EVENT,
        PAYLOAD_SCHEMA_VERSION,
        OF_THE_SEGMENT,
    )


def test_a_row_records_the_version_its_catalog_entry_names(store) -> None:
    """The column holds the version of the row's type as the event catalog names it, and the replay delivers it."""
    set_event_catalog(EventCatalog({
        spec.event_type: dataclasses.replace(spec, schema_version=2) if spec.event_type == TOOL_STARTED_EVENT else spec
        for spec in CORE_EVENT_TYPES
    }))
    release = threading.Event()
    run_id = submit_noop(store, work=_holding(release))["run_id"]
    try:
        wait_for_status(store, run_id, {"running"})
        store._call(store.aflush_events(run_id, [_segment_event(TOOL_STARTED_EVENT, STARTED)], None))
        rows = _replay(store, run_id)
    finally:
        release.set()

    assert (rows[-1]["type"], rows[-1]["schema_version"]) == (TOOL_STARTED_EVENT, 2)
    assert {row["schema_version"] for row in rows[:-1]} == {PAYLOAD_SCHEMA_VERSION}
