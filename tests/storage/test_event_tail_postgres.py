"""A commit wakes the tail of every run it wrote, after it landed: the viewers of a child's parent too.

With the fallback poll of the tail switched off, only a wake brings a viewer its frames: the event of a
child reaches the viewers of the child and of its parent, and the terminal write ends a viewer's stream.
Each wake is checked against a fresh read of the run's log when it is published, so a wake that left
before its commit finds no row. A failing live channel leaves the flush landed.

Postgres only (the gated suite).
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from inqtrix.harness.contracts.events import CHILD_PROGRESS_EVENT, EventOutcome, PendingEvent
from inqtrix.runs import event_tail, live_channel
from inqtrix.runs.live_channel import LocalLiveChannel, Wake
from inqtrix.runs.postgres_store import PostgresRunStore
from inqtrix.storage.db import build_engine
from tests._run_bodies import on_lane
from tests.storage.test_child_projection_tx_postgres import _tree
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


@pytest.fixture()
def published(store, monkeypatch) -> list[tuple[Wake, int]]:
    """The process's live channel hands every wake to the store's tail; each wake with the rows a fresh read finds at its sequence."""
    seen: list[tuple[Wake, int]] = []

    class _Checking(LocalLiveChannel):
        async def publish(self, wakes: Any) -> None:
            for wake in wakes:
                async with store._session(wake.tenant_id) as session:
                    rows = await store._fetch_events(session, wake.run_id, wake.sequence - 1, 1)
                seen.append((wake, len(rows)))
            await super().publish(wakes)

    channel = _Checking()
    channel.listen(store.tail.wake)
    monkeypatch.setattr(live_channel, "_active", channel)
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    return seen


async def _next_of(stream: Any, event_type: str) -> dict[str, Any]:
    while True:
        frame = await stream.next_frame(10.0)
        assert frame is not None, f"no {event_type} reached the viewer"
        if frame["type"] == event_type:
            return frame


def test_a_child_event_wakes_the_viewers_of_the_child_and_of_its_parent_after_the_commit(store, published) -> None:
    parent, child, release = _tree(store)
    try:

        async def scenario() -> tuple[dict[str, Any], dict[str, Any]]:
            parent_stream = await store.asubscribe(parent)
            child_stream = await store.asubscribe(child)
            try:
                await store.aflush_events(child, [PendingEvent("inqtrix.progress.message", {"message": "Kindzeile"})])
                return (
                    await _next_of(child_stream, "inqtrix.progress.message"),
                    await _next_of(parent_stream, CHILD_PROGRESS_EVENT),
                )
            finally:
                parent_stream.close()
                child_stream.close()

        child_frame, parent_frame = store._call(scenario())
    finally:
        release.set()

    assert child_frame["data"]["message"] == "Kindzeile"
    assert parent_frame["prev_sequence"] < parent_frame["sequence"]
    woken = {wake.run_id for wake, _rows in published}
    assert {child, parent} <= woken
    assert all(rows == 1 for _wake, rows in published), "a wake left before its rows were committed"


def test_the_terminal_write_ends_a_stream_without_the_fallback_poll(store, published) -> None:
    release = threading.Event()

    def held(handle: Any) -> None:
        release.wait(20)
        handle.complete({"answer": "fertig"})

    run_id = submit_noop(store, work=on_lane(held))["run_id"]
    wait_for_status(store, run_id, {"running"})

    async def scenario() -> dict[str, Any]:
        stream = await store.asubscribe(run_id)
        try:
            release.set()
            return await _next_of(stream, "inqtrix.run.completed")
        finally:
            stream.close()

    try:
        frame = store._call(scenario())
    finally:
        release.set()

    assert frame["type"] == "inqtrix.run.completed"
    assert run_id in {wake.run_id for wake, _rows in published}


def test_a_failing_live_channel_leaves_the_flush_landed(store, monkeypatch) -> None:
    class _Failing(LocalLiveChannel):
        async def publish(self, wakes: Any) -> None:
            raise RuntimeError("live channel unavailable")

    monkeypatch.setattr(live_channel, "_active", _Failing())
    release = threading.Event()
    run_id = submit_noop(store, work=on_lane(lambda handle: (release.wait(20), handle.complete({}))))["run_id"]
    try:
        wait_for_status(store, run_id, {"running"})
        outcomes = store.flush_events(run_id, [PendingEvent("inqtrix.progress.message", {"message": "trotzdem"})])
    finally:
        release.set()

    assert outcomes == [EventOutcome.LANDED]
