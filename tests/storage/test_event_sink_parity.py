"""Both stores write the same rows, project the same child rows and catch the same marks.

The memory store runs in every suite; the Postgres store joins where a test database is configured. Each store is held
against one expectation.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from inqtrix import aio
from inqtrix.harness.contracts.events import (
    ANSWER_STARTED_EVENT,
    CHILD_PROGRESS_EVENT,
    TOOL_ATTEMPT_EVENT,
    RUN_TRACE_EVENT,
    PendingEvent,
)
from inqtrix.runs.memory_store import RunStore
from inqtrix.runs.postgres_store import PostgresRunStore
from inqtrix.storage.db import build_engine
from tests._run_bodies import on_lane
from tests.storage.test_runs_postgres import (  # noqa: F401  (fixtures)
    APP_ROLE,
    TEST_DATABASE_URL,
    engine,
    runs_schema_migrated,
    seed_agent_session,
)

MARKER = {"invocation_id": "call_a", "operation_id": "editor.patch.propose", "args_sha256": "1", "attempt": 1}


@pytest.fixture(params=["memory", pytest.param("postgres", marks=pytest.mark.postgres)])
def any_store(request: pytest.FixtureRequest) -> Any:
    if request.param == "memory":
        memory = RunStore(max_concurrent=4, max_queue_size=8, completed_ttl_seconds=60, event_buffer_size=200)
        yield memory
        aio.call_from_thread(memory.aclose())
        return
    # The cleaning fixture of the run store tests: an empty log and no runs of other tests.
    request.getfixturevalue("engine")
    store = PostgresRunStore(
        engine=build_engine(TEST_DATABASE_URL),
        app_role=APP_ROLE,
        queue=None,
        max_concurrent=4,
        max_queue_size=10,
        completed_ttl_seconds=300,
        worker_id="pytest-worker",
    )
    seed_agent_session(store, "session-parity")
    yield store
    store.close()


def _events(store: Any, run_id: str) -> list[dict[str, Any]]:
    subscription = store.subscribe(run_id)
    try:
        return list(subscription.replay)
    finally:
        subscription.close()


def _wait_running(store: Any, run_id: str) -> None:
    deadline = time.time() + 10
    while store.get(run_id)["status"] != "running":
        assert time.time() < deadline, "the run never started"
        time.sleep(0.02)


def _write(store: Any, run_id: str, events: list[PendingEvent]) -> None:
    if isinstance(store, PostgresRunStore):
        store._call(store.aflush_events(run_id, events, None))
    else:
        store.flush_events(run_id, events, None)


def _projected(store: Any, parent: str) -> list[dict[str, Any]]:
    return [event["data"] for event in _events(store, parent) if event["type"] == CHILD_PROGRESS_EVENT]


def _tree(store: Any, release: threading.Event, question: str = "child") -> tuple[str, str]:
    """A running parent and a running child of it; both hold until *release* is set."""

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
        session_id="session-parity",
        request_payload={"question": "parent", "body": {"mode": "research"}},
    )["run_id"]
    _wait_running(store, parent)
    child = store.submit(
        mode="research",
        workflow_contract=1,
        question=question,
        stack_name="default",
        work=on_lane(hold),
        kind="agent_child",
        parent_run_id=parent,
        root_run_id=parent,
        session_id="session-parity",
        request_payload={
            "question": question,
            "body": {"mode": "research", "parent_task_id": "task-1", "parent_task_attempt": 2},
        },
    )["run_id"]
    _wait_running(store, child)
    return parent, child


def test_both_stores_write_and_project_alike(any_store: Any) -> None:
    store = any_store
    release = threading.Event()
    try:
        parent, child = _tree(store, release)

        _write(
            store,
            child,
            [
                PendingEvent(ANSWER_STARTED_EVENT, {"artifact_id": "art_child", "publication_id": "pub_child"}),
                PendingEvent("inqtrix.node.started", {"node": "n1", "snapshot": {"current_node": "n1"}}),
                PendingEvent(TOOL_ATTEMPT_EVENT, dict(MARKER)),
                PendingEvent(RUN_TRACE_EVENT, {"trace_id": "trace-1"}),
            ],
        )

        written = _events(store, child)
        tail = [event["type"] for event in written][[event["type"] for event in written].index(ANSWER_STARTED_EVENT):]
        assert tail == [
            ANSWER_STARTED_EVENT,
            "inqtrix.node.started",
            TOOL_ATTEMPT_EVENT,
            RUN_TRACE_EVENT,
        ]
        # The event that carries a snapshot sets the run's; no companion row precedes it.
        assert store.get(child)["snapshot"] == {"current_node": "n1"}
        assert [event["sequence"] for event in written] == list(range(1, len(written) + 1))
        projected = _projected(store, parent)
        assert [row["event_type"] for row in projected] == [
            "inqtrix.run.queued",
            "inqtrix.run.started",
            "inqtrix.node.started",
        ]
        assert projected[-1]["task_id"] == "task-1"
        assert projected[-1]["attempt"] == 2
        assert projected[-1]["snapshot"]["current_node"] == "n1"
        # The marks outlive the replay window in both stores.
        assert store.attempt_markers(child) == [MARKER]
        assert store.trace_id(child) == "trace-1"
    finally:
        release.set()


def test_resuming_a_child_writes_its_queued_event_to_its_own_log_only(any_store: Any) -> None:
    """The transitions that do not project in one store do not project in the other.

    Only the queued rows are counted: the resumed child starts again, and when its started row
    reaches the parent is a race this test does not need.
    """
    store = any_store
    release = threading.Event()
    try:
        parent, child = _tree(store, release)
        assert store.mark_waiting(child, status="waiting_for_input")

        store.resume_run(child)

        child_queued = [event for event in _events(store, child) if event["type"] == "inqtrix.run.queued"]
        parent_queued = [row for row in _projected(store, parent) if row["event_type"] == "inqtrix.run.queued"]
        assert len(child_queued) == 2
        assert len(parent_queued) == 1
    finally:
        release.set()


def test_parent_receives_the_admitted_question_only_on_research_start(any_store: Any) -> None:
    release = threading.Event()
    question = "Which quarters? " * 60 + "Include the source for each figure."
    try:
        parent, child = _tree(any_store, release, question)
        _write(any_store, child, [PendingEvent("inqtrix.progress.message", {"message": "Searching"})])
        rows = _projected(any_store, parent)
        assert [(row["event_type"], row["research_question"]) for row in rows if "research_question" in row] == [
            ("inqtrix.run.started", question)
        ]
        assert all("research_question" not in event["data"] for event in _events(any_store, child))
    finally:
        release.set()
