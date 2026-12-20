"""One flush of run events writes one transaction: the batching contract of the event sink.

Postgres only (the gated suite): the sink is one transaction against ``runs`` and ``run_events``.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest
from sqlalchemy import event, select

from inqtrix.harness.contracts.errors import AuthorizationRevoked
from inqtrix.harness.contracts.events import EventOutcome, PendingEvent
from inqtrix.runs.postgres_store import PostgresRunStore
from inqtrix.storage.db import build_engine
from inqtrix.storage.runs_orm import run_events, runs
from tests._run_bodies import on_lane
from tests.storage.test_runs_postgres import (  # noqa: F401  (fixtures)
    APP_ROLE,
    TEST_DATABASE_URL,
    USER_A,
    _set_run_columns,
    engine,
    runs_schema_migrated,
    submit_noop,
    wait_for_status,
)

pytestmark = pytest.mark.postgres


class _Counted:
    """A store whose engine counts commits and the INSERTs into the run log."""

    def __init__(self) -> None:
        self.engine = build_engine(TEST_DATABASE_URL)
        self.commits = 0
        self.log_inserts = 0
        event.listen(self.engine.sync_engine, "commit", self._commit)
        event.listen(self.engine.sync_engine, "before_cursor_execute", self._statement)
        self.store = PostgresRunStore(
            engine=self.engine,
            app_role=APP_ROLE,
            queue=None,
            max_concurrent=2,
            max_queue_size=10,
            completed_ttl_seconds=300,
            worker_id="pytest-worker",
        )

    def _commit(self, _connection: Any) -> None:
        self.commits += 1

    def _statement(self, _conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if statement.lstrip().upper().startswith("INSERT INTO RUN_EVENTS"):
            self.log_inserts += 1

    def reset(self) -> None:
        self.commits = 0
        self.log_inserts = 0


@pytest.fixture()
def counted(engine):  # noqa: F811
    counted = _Counted()
    yield counted
    counted.store.close()


def _hold_running(store: PostgresRunStore) -> tuple[str, threading.Event]:
    release = threading.Event()

    def work(handle: Any) -> None:
        release.wait(20)
        handle.complete({"answer": "fertig"})

    run_id = submit_noop(store, work=on_lane(work))["run_id"]
    wait_for_status(store, run_id, {"running"})
    return run_id, release


def _log(store: PostgresRunStore, run_id: str) -> tuple[list[Any], int, int]:
    async def read() -> tuple[list[Any], int, int]:
        async with store._session("default") as session:
            rows = (
                await session.execute(
                    select(run_events.c.sequence, run_events.c.type, run_events.c.created_at)
                    .where(run_events.c.run_id == run_id)
                    .order_by(run_events.c.sequence)
                )
            ).all()
            state = (
                await session.execute(select(runs.c.event_seq, runs.c.attempt).where(runs.c.run_id == run_id))
            ).one()
            return rows, state.event_seq, state.attempt

    return store._call(read())


def _flush(store: PostgresRunStore, run_id: str, events: list[PendingEvent], fence: int | None) -> list[EventOutcome]:
    return store._call(store.aflush_events(run_id, events, fence))


def _bundle() -> list[PendingEvent]:
    return [
        PendingEvent("inqtrix.node.started", {"node": "a", "snapshot": {"current_node": "a"}}, created_at=1000.0),
        PendingEvent("inqtrix.progress.message", {"message": "middle"}, created_at=1001.0),
        PendingEvent("inqtrix.node.finished", {"node": "a"}, created_at=1002.0),
    ]


def test_one_flush_of_three_events_is_one_transaction_with_gap_free_sequences(counted) -> None:
    store = counted.store
    run_id, release = _hold_running(store)
    try:
        before, seq_before, attempt = _log(store, run_id)
        counted.reset()

        outcomes = _flush(store, run_id, _bundle(), attempt)

        assert outcomes == [EventOutcome.LANDED] * 3
        assert counted.commits == 1
        assert counted.log_inserts == 1
        rows, seq_after, _ = _log(store, run_id)
        new = rows[len(before):]
        # The event that carries a snapshot is its one row: no companion precedes it.
        assert [row.type for row in new] == [
            "inqtrix.node.started",
            "inqtrix.progress.message",
            "inqtrix.node.finished",
        ]
        assert [row.sequence for row in new] == list(range(seq_before + 1, seq_before + 4))
        assert seq_after == max(row.sequence for row in rows)
        # Every row keeps the time its event was queued, not the time of the flush.
        assert [row.created_at for row in new] == [1000.0, 1001.0, 1002.0]
    finally:
        release.set()


def test_a_flush_names_the_newest_sequence_of_its_run_once_its_events_landed(counted) -> None:
    """A segment's frames follow the events it stored: the flush that stored them names the run's newest sequence, and
    a flush a newer attempt fenced out names none."""
    store = counted.store
    run_id, release = _hold_running(store)
    try:
        _before, _seq_before, attempt = _log(store, run_id)
        landed: list[int] = []
        outcomes = store._call(store.aflush_events(run_id, _bundle(), attempt, landed=landed.append))
        rows, seq_after, _ = _log(store, run_id)
        fenced: list[int] = []
        store._call(store.aflush_events(run_id, _bundle(), attempt + 1, landed=fenced.append))
    finally:
        release.set()

    assert outcomes == [EventOutcome.LANDED] * 3
    assert landed == [seq_after] == [max(row.sequence for row in rows)]
    assert fenced == [], "a flush that wrote nothing named a sequence"


def test_a_superseded_attempt_writes_no_row_and_says_so_for_every_event(counted) -> None:
    store = counted.store
    run_id, release = _hold_running(store)
    try:
        before, seq_before, attempt = _log(store, run_id)

        outcomes = _flush(store, run_id, _bundle(), attempt + 1)

        assert outcomes == [EventOutcome.SUPERSEDED] * 3
        rows, seq_after, _ = _log(store, run_id)
        assert len(rows) == len(before)
        assert seq_after == seq_before
    finally:
        release.set()


def test_nothing_lands_after_the_terminal_event(counted) -> None:
    store = counted.store
    run_id, release = _hold_running(store)
    release.set()
    wait_for_status(store, run_id, {"completed"})
    before, seq_before, attempt = _log(store, run_id)
    assert before[-1].type == "inqtrix.run.completed"

    outcomes = _flush(store, run_id, _bundle(), attempt)

    assert outcomes == [EventOutcome.DROPPED_TERMINAL] * 3
    rows, seq_after, _ = _log(store, run_id)
    assert len(rows) == len(before)
    assert seq_after == seq_before


def test_revoked_authority_raises_and_writes_nothing(counted) -> None:
    store = counted.store
    run_id, release = _hold_running(store)
    try:
        before, seq_before, attempt = _log(store, run_id)
        # An ownerless run executed by a user: no execution authority.
        _set_run_columns(run_id, execution_actor_user_id=USER_A)

        with pytest.raises(AuthorizationRevoked):
            _flush(store, run_id, _bundle(), attempt)

        rows, seq_after, _ = _log(store, run_id)
        assert len(rows) == len(before)
        assert seq_after == seq_before
    finally:
        release.set()
