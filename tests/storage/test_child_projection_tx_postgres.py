"""A child's projection into its parent log is written in the transaction of its source row.

Postgres only (the gated suite).
"""

from __future__ import annotations

import threading
from typing import Any

import pytest
from sqlalchemy import select

from inqtrix.harness.contracts.events import CHILD_PROGRESS_EVENT, PendingEvent
from inqtrix.runs.event_sink import append_events
from inqtrix.runs.postgres_store import PostgresRunStore
from inqtrix.storage.db import build_engine
from inqtrix.storage.runs_orm import run_events
from tests._run_bodies import on_lane
from tests.storage.test_runs_postgres import (  # noqa: F401  (fixtures)
    APP_ROLE,
    TEST_DATABASE_URL,
    engine,
    runs_schema_migrated,
    seed_agent_session,
    submit_noop,
    wait_for_status,
)

pytestmark = pytest.mark.postgres


@pytest.fixture()
def store(engine):  # noqa: F811
    store = PostgresRunStore(
        engine=build_engine(TEST_DATABASE_URL),
        app_role=APP_ROLE,
        queue=None,
        max_concurrent=2,
        max_queue_size=10,
        completed_ttl_seconds=300,
        worker_id="pytest-worker",
    )
    yield store
    store.close()


class _Rollback(Exception):
    """Raised inside a transaction to abandon it after the writes."""


def _holding(release: threading.Event) -> Any:
    def hold(handle: Any) -> None:
        release.wait(20)
        handle.complete({"answer": "fertig"})

    return on_lane(hold)


def _tree(
    store: PostgresRunStore, parent_release: threading.Event | None = None
) -> tuple[str, str, threading.Event]:
    """A running parent and a running child that both wait until released.

    The returned event releases the child, and the parent too unless it waits for *parent_release*.
    """
    release = threading.Event()
    seed_agent_session(store, "session-projection-tx")
    parent = submit_noop(
        store, kind="agent", session_id="session-projection-tx", work=_holding(parent_release or release)
    )["run_id"]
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
        session_id="session-projection-tx",
        request_payload={"question": "child", "body": {"mode": "research", "parent_task_id": "task-1", "parent_task_attempt": 1}},
    )["run_id"]
    wait_for_status(store, child, {"running"})
    return parent, child, release


def _log(store: PostgresRunStore, run_id: str) -> list[Any]:
    async def read() -> list[Any]:
        async with store._session("default") as session:
            return list(
                (
                    await session.execute(
                        select(run_events.c.sequence, run_events.c.type, run_events.c.data)
                        .where(run_events.c.run_id == run_id)
                        .order_by(run_events.c.sequence)
                    )
                ).all()
            )

    return store._call(read())


def _progress(store: PostgresRunStore, parent: str) -> list[dict[str, Any]]:
    return [row.data for row in _log(store, parent) if row.type == CHILD_PROGRESS_EVENT]


def test_a_rollback_after_the_source_row_leaves_no_parent_row(store) -> None:
    parent, child, release = _tree(store)
    try:
        child_before = len(_log(store, child))
        parent_before = len(_progress(store, parent))

        async def write_then_abandon() -> None:
            async with store._session("default") as session:
                path = await store._lock_execution_path_db(session, child)
                await append_events(
                    session,
                    path,
                    [PendingEvent("inqtrix.node.started", {"node": "x", "snapshot": {"current_node": "x"}})],
                    status="running",
                    project=True,
                )
                inside = (
                    await session.execute(
                        select(run_events.c.type).where(
                            run_events.c.run_id == parent, run_events.c.type == CHILD_PROGRESS_EVENT
                        )
                    )
                ).all()
                assert len(inside) == parent_before + 1
                raise _Rollback

        with pytest.raises(_Rollback):
            store._call(write_then_abandon())

        assert len(_log(store, child)) == child_before
        assert len(_progress(store, parent)) == parent_before
    finally:
        release.set()


def test_a_bundle_of_three_snapshot_carriers_gives_three_parent_rows_with_their_own_snapshot(store) -> None:
    parent, child, release = _tree(store)
    try:
        before = len(_progress(store, parent))
        events = [
            PendingEvent("inqtrix.node.started", {"snapshot": {"current_node": "a"}}),
            PendingEvent("inqtrix.progress.message", {"message": "between"}),
            PendingEvent("inqtrix.node.finished", {"snapshot": {"current_node": "c"}}),
        ]

        store._call(store.aflush_events(child, events, None))

        projected = _progress(store, parent)[before:]
        assert [row["event_type"] for row in projected] == [
            "inqtrix.node.started",
            "inqtrix.progress.message",
            "inqtrix.node.finished",
        ]
        # The second event carries no snapshot: it shows the one stored when it was written.
        assert [row["snapshot"]["current_node"] for row in projected] == ["a", "a", "c"]
    finally:
        release.set()


def test_a_child_ending_after_its_parent_ended_writes_no_parent_row(store) -> None:
    parent, child, release = _tree(store)
    try:
        store.fail(parent, "parent failed first")
        # The parent's end asks its running child to stop; the child ends when its work returns.
        release.set()
        wait_for_status(store, child, {"cancelled", "completed"})

        parent_log = _log(store, parent)
        assert parent_log[-1].type == "inqtrix.run.failed"
    finally:
        release.set()


def test_the_end_of_a_child_reaches_its_parent(store) -> None:
    parent_release = threading.Event()
    parent, child, release = _tree(store, parent_release)
    try:
        release.set()
        wait_for_status(store, child, {"completed"})

        ended = [row for row in _progress(store, parent) if row["event_type"] == "inqtrix.run.completed"]

        assert [row["run_status"] for row in ended if row["child_run_id"] == child] == ["completed"]
    finally:
        parent_release.set()


def test_resuming_a_child_does_not_project_the_queued_event(store) -> None:
    parent, child, release = _tree(store)
    try:
        assert store.mark_waiting(child, status="waiting_for_input")
        queued_before = [row for row in _progress(store, parent) if row["event_type"] == "inqtrix.run.queued"]

        store.resume_run(child)

        queued_after = [row for row in _progress(store, parent) if row["event_type"] == "inqtrix.run.queued"]
        assert len(queued_after) == len(queued_before) == 1
    finally:
        release.set()
