"""A commit wakes the tail of the indexing job it wrote, after it landed; the job's end ends its stream.

With the fallback poll of the tail switched off, only a wake brings a viewer its frames: each event of a
job reaches its viewer through the live channel of the process, every wake checked against a fresh read of
the job's log when it is published, so a wake that left before its commit finds no row, and the terminal
write ends the stream. The store's close stops the tail of a stream nobody closed.

Postgres only (the gated suite).
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from inqtrix.runs import event_tail, live_channel
from inqtrix.runs.indexing_postgres import PostgresIndexingJobStore
from inqtrix.runs.live_channel import LocalLiveChannel, Wake
from inqtrix.storage.db import build_engine
from tests.storage.test_indexing_postgres import (  # noqa: F401  (fixtures)
    APP_ROLE,
    TEST_DATABASE_URL,
    clean_tables,
    engine,
    indexing_schema_migrated,
    submit_reembed,
    wait_for_status,
)

pytestmark = pytest.mark.postgres


@pytest.fixture()
def store(clean_tables):  # noqa: F811
    del clean_tables
    store = PostgresIndexingJobStore(
        engine=build_engine(TEST_DATABASE_URL),
        app_role=APP_ROLE,
        queue=None,
        max_concurrent=2,
        max_queue_size=10,
        completed_ttl_seconds=300,
        history_limit=2,
        worker_id="pytest-index-tail",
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


def test_each_event_of_a_job_wakes_its_viewer_after_the_commit_and_its_end_ends_the_stream(store, published) -> None:
    started, release = threading.Event(), threading.Event()

    def held(handle: Any) -> None:
        handle.begin(1)
        started.set()
        assert release.wait(timeout=20)
        handle.progress(completed_documents=1, current_document_title="doc-1")
        handle.complete()

    job_id = submit_reembed(store, collection_id="col-a", work=held)["job_id"]
    assert started.wait(timeout=10)

    async def scenario() -> list[str]:
        after = (await store.aget(job_id))["last_event_sequence"]
        stream = await store.asubscribe(job_id, after_sequence=after)
        types: list[str] = []
        try:
            release.set()
            while (frame := await stream.next_frame(10.0)) is not None:
                types.append(frame["type"])
                if frame["type"] == "inqtrix.index.completed":
                    break
            return types
        finally:
            stream.close()

    try:
        types = store._call(scenario())
    finally:
        release.set()

    assert types[-1] == "inqtrix.index.completed"
    assert "inqtrix.index.progress" in types
    assert job_id in {wake.run_id for wake, _rows in published}
    assert all(rows == 1 for _wake, rows in published), "a wake left before its rows were committed"


def test_close_stops_the_tail_of_an_unclosed_job_stream_before_disposing_the_engine(store) -> None:
    release = threading.Event()

    def held(handle: Any) -> None:
        assert release.wait(timeout=20)
        handle.complete()

    job_id = submit_reembed(store, collection_id="col-b", work=held)["job_id"]
    try:
        wait_for_status(store, job_id, {"running"})
        store.subscribe(job_id)  # a stream whose consumer went away without closing it
        assert store.tail.viewers(job_id) == 1
    finally:
        release.set()
    wait_for_status(store, job_id, {"completed"})

    store.close()

    assert store.tail.viewers(job_id) == 0
    assert all(task.done() for task in store.tail._tasks), "a read of the tail outlived the store"
