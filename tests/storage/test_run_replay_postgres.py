"""The stored replay of the durable run store: read after its cursor, in pages, ended by the run's row.

A reader that resumes after ``N`` reads only the rows after ``N`` from the database, a page at a time.
Whether the run has ended is read from the run's row in the same transaction, before its events, so
a reader past the terminal event learns the end without the terminal row, and a page with more to
come never reports the end.
"""

from __future__ import annotations

from typing import Any

import pytest

from inqtrix.runs.postgres_store import PostgresRunStore
from inqtrix.storage.db import build_engine, build_session_factory
from inqtrix.storage.runs_orm import run_events
from tests.storage.test_runs_postgres import (  # noqa: F401  (fixtures)
    APP_ROLE,
    TEST_DATABASE_URL,
    engine,
    runs_schema_migrated,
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


def _completed(store: Any) -> tuple[str, list[dict[str, Any]]]:
    run_id = submit_noop(store)["run_id"]
    wait_for_status(store, run_id, {"completed"})
    subscription = store.subscribe(run_id, stream=False)
    assert subscription.replay[-1]["type"] == "inqtrix.run.completed"
    return run_id, subscription.replay


def _delete_rows(store: Any, run_id: str, sequences: tuple[int, ...]) -> None:
    async def _delete() -> None:
        admin_engine = build_engine(TEST_DATABASE_URL)
        try:
            async with build_session_factory(admin_engine)() as session:
                async with session.begin():
                    await session.execute(
                        run_events.delete().where(
                            run_events.c.run_id == run_id, run_events.c.sequence.in_(sequences)
                        )
                    )
        finally:
            await admin_engine.dispose()

    store._call(_delete())


def test_a_reconnect_reads_only_the_rows_after_its_cursor(store, monkeypatch) -> None:
    run_id, events = _completed(store)
    reads: list[tuple[int, int | None]] = []
    fetch = store._fetch_events

    async def spy(session: Any, run: str, after_sequence: int, limit: int | None = None) -> Any:
        reads.append((after_sequence, limit))
        return await fetch(session, run, after_sequence, limit)

    monkeypatch.setattr(store, "_fetch_events", spy)
    page = store.subscribe(run_id, after=2, stream=False)

    assert [event["sequence"] for event in page.replay] == [
        event["sequence"] for event in events if event["sequence"] > 2
    ]
    assert [after for after, _limit in reads] == [2]
    assert all(limit is not None for _after, limit in reads)


def test_a_stream_reads_every_page_after_its_cursor_before_it_tails(store) -> None:
    run_id, events = _completed(store)

    subscription = store.subscribe(run_id, after=1, limit=2)
    subscription.close()

    assert [event["sequence"] for event in subscription.replay] == [
        event["sequence"] for event in events if event["sequence"] > 1
    ]
    assert (subscription.has_more, subscription.terminal) == (False, True)


def test_a_reader_past_the_terminal_row_learns_the_end_from_the_run_row(store) -> None:
    run_id, events = _completed(store)
    last = events[-1]["sequence"]

    page = store.subscribe(run_id, after=last, stream=False)
    stream = store.subscribe(run_id, after=last)
    watching = store.tail.viewers(run_id)
    stream.close()

    assert (page.replay, page.has_more, page.terminal) == ([], False, True)
    assert (stream.replay, stream.terminal) == ([], True)
    assert watching == 0, "a stream of an ended run joined the tail"


def test_a_page_with_more_to_come_never_reports_the_end(store) -> None:
    run_id, events = _completed(store)

    first = store.subscribe(run_id, after=0, limit=2, stream=False)
    last = store.subscribe(run_id, after=events[-3]["sequence"], limit=2, stream=False)

    assert [event["sequence"] for event in first.replay] == [1, 2]
    assert (first.has_more, first.terminal) == (True, False)
    assert [event["sequence"] for event in last.replay] == [event["sequence"] for event in events[-2:]]
    assert (last.has_more, last.terminal) == (False, True)


def test_a_reconnect_on_a_row_the_log_no_longer_holds_keeps_its_chain(store) -> None:
    run_id, events = _completed(store)
    # The viewer's cursor row goes, the row before it stays: a chain anchored there would not name the cursor.
    cursor = events[1]["sequence"]
    _delete_rows(store, run_id, (cursor,))

    page = store.subscribe(run_id, after=cursor, stream=False)
    frames = [page.link(event) for event in page.replay]
    past_the_end = store.subscribe(run_id, after=frames[-1]["sequence"], stream=False)

    sequences = [frame["sequence"] for frame in frames]
    assert frames[0]["prev_sequence"] == cursor
    assert sequences == [event["sequence"] for event in events if event["sequence"] > cursor]
    # The viewer applies the whole reply in one pass and finds nothing after its last frame: no second load.
    assert [frame["prev_sequence"] for frame in frames] == [cursor, *sequences[:-1]]
    assert (past_the_end.replay, past_the_end.terminal) == ([], True)
