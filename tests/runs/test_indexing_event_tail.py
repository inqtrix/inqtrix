"""The live events of an indexing job come from the tail of its store, as the events of a run do.

A job's viewers join the tail of the job: the tail reads the job's new rows once after each wake and on its
fallback poll when a wake got lost, a full queue ends only its own viewer with a gap frame that names the
job, and the job's end reaches its viewers without the poll. The tail stops in the store's close, so no read
of it outlives the engine. One channel of the process wakes the tails of runs and of jobs, and neither reads
for the other. The channel keeps the progress of runs; no job keeps any, so a join at the tail of jobs reads
none.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import Any

import pytest

from inqtrix.harness.contracts.events import STREAM_GAP_EVENT
from inqtrix.runs import event_tail, live_channel
from inqtrix.runs.event_tail import TailKey, TailSubscription
from inqtrix.runs.indexing_memory import IndexingJobStore
from inqtrix.runs.indexing_postgres import PostgresIndexingJobStore
from inqtrix.runs.indexing_records import new_indexing_job_id
from inqtrix.runs.live_channel import Wake
from inqtrix.runtime_logging import new_run_id
from tests.test_indexing_routes import make_indexing_client


def _store() -> IndexingJobStore:
    return IndexingJobStore(
        max_concurrent=1,
        max_queue_size=5,
        completed_ttl_seconds=30,
        event_buffer_size=50,
        history_limit=10,
    )


def _held_job(store: IndexingJobStore) -> tuple[str, threading.Event]:
    """A running job whose work waits for the test; until then the test writes the job's events."""
    started, release = threading.Event(), threading.Event()

    def held(handle: Any) -> None:
        handle.begin(10)
        started.set()
        assert release.wait(timeout=30)
        handle.complete()

    job_id = store.submit(
        collection_id="kc_tail",
        collection_name="Tail",
        embedding_model="stub-embed-8",
        work=held,
    )["job_id"]
    assert started.wait(timeout=5)
    return job_id, release


def _last_sequence(store: IndexingJobStore, job_id: str) -> int:
    return int(store.get(job_id)["last_event_sequence"])


async def _until(holds: Callable[[], Any], what: str) -> None:
    """Yield to the loop until *holds* is true, for five seconds at most."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5.0
    while not holds():
        assert loop.time() < deadline, f"never happened: {what}"
        await asyncio.sleep(0.01)


def test_a_job_ring_that_rolled_over_before_the_tail_read_it_ends_the_stream_with_a_gap_frame() -> None:
    """More events than the job's ring holds between two reads of the tail: a gap frame, never a silent skip."""
    store = _store()
    job_id, release = _held_job(store)

    async def scenario() -> tuple[int, dict[str, Any] | None]:
        joined_at = _last_sequence(store, job_id)
        stream = await store.asubscribe(job_id, after_sequence=joined_at)
        try:
            # No await in between: the tail reads only after the ring of 50 has rolled over.
            for done in range(60):
                store.progress(job_id, completed_documents=done % 10)
            return joined_at, await stream.next_frame(5.0)
        finally:
            stream.close()

    try:
        joined_at, frame = asyncio.run(scenario())
    finally:
        release.set()
    assert frame == {"type": STREAM_GAP_EVENT, "job_id": job_id, "scope": "durable", "after": joined_at}


def test_a_lost_wake_of_a_job_is_read_at_the_fallback_poll(monkeypatch) -> None:
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 0.05)
    store = _store()
    job_id, release = _held_job(store)

    async def scenario() -> dict[str, Any] | None:
        stream = await store.asubscribe(job_id, after_sequence=_last_sequence(store, job_id))
        try:
            store.progress(job_id, completed_documents=1)
            return await stream.next_frame(5.0)
        finally:
            stream.close()

    try:
        monkeypatch.setattr(store.tail, "wake", lambda wake: None)  # every wake of the job gets lost
        frame = asyncio.run(scenario())
    finally:
        release.set()

    assert frame is not None and frame["type"] == "inqtrix.index.progress"


def test_a_full_queue_ends_only_that_viewer_of_a_job_with_a_gap_frame_that_names_the_job(monkeypatch) -> None:
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    monkeypatch.setattr(event_tail, "QUEUE_FRAME_LIMIT", 4)
    store = _store()
    job_id, release = _held_job(store)

    async def scenario() -> tuple[int, list[Any], list[dict[str, Any]], bool, bool, int]:
        after = _last_sequence(store, job_id)
        reader = await store.asubscribe(job_id, after_sequence=after)
        stalled = await store.asubscribe(job_id, after_sequence=after)
        try:
            received: list[Any] = []
            for burst in range(3):
                for step in range(3):
                    store.progress(job_id, completed_documents=burst * 3 + step + 1)
                for _ in range(3):
                    received.append(await reader.next_frame(5.0))
            stalled_frames = []
            while (frame := await stalled.next_frame(0.5)) is not None:
                stalled_frames.append(frame)
            return after, received, stalled_frames, reader.ended, stalled.ended, store.tail.viewers(job_id)
        finally:
            reader.close()
            stalled.close()

    try:
        after, received, stalled_frames, reader_ended, stalled_ended, viewers = asyncio.run(scenario())
    finally:
        release.set()

    assert [frame["sequence"] for frame in received] == list(range(after + 1, after + 10)), (
        "the viewer that keeps up lost frames to the stalled one"
    )
    assert not reader_ended and viewers == 1
    assert [frame["sequence"] for frame in stalled_frames[:-1]] == list(range(after + 1, after + 4))
    assert stalled_frames[-1] == {"type": STREAM_GAP_EVENT, "job_id": job_id, "scope": "durable", "after": after + 3}
    assert stalled_ended
    assert all("prev_sequence" not in frame for frame in received), "a job's stream has no reader of a chain"


def test_the_end_of_a_job_ends_its_stream_without_the_fallback_poll(monkeypatch) -> None:
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    store = _store()
    job_id, release = _held_job(store)

    async def scenario() -> dict[str, Any] | None:
        stream = await store.asubscribe(job_id, after_sequence=_last_sequence(store, job_id))
        try:
            release.set()
            return await stream.next_frame(5.0)
        finally:
            stream.close()

    try:
        frame = asyncio.run(scenario())
    finally:
        release.set()

    assert frame is not None and frame["type"] == "inqtrix.index.completed"


def test_the_close_of_the_durable_store_stops_its_tail_and_a_read_in_flight() -> None:
    """The process disposes the engine only once every store closed (``server/app.py``), so the tail stops here."""

    async def scenario() -> tuple[list[Any], dict[str, Any] | None, bool, PostgresIndexingJobStore]:
        store = PostgresIndexingJobStore(
            engine=object(),  # never connected: the tail's read is the test's own
            app_role="inqtrix_app",
            queue=None,
            max_concurrent=1,
            max_queue_size=1,
            completed_ttl_seconds=60,
            history_limit=1,
            worker_id="pytest-tail-close",
        )
        reading, release = asyncio.Event(), asyncio.Event()

        async def held_read(*_args: Any) -> list[dict[str, Any]]:
            reading.set()
            await release.wait()
            return []

        store.tail._read_rows = held_read  # noqa: SLF001 - the read that is in flight at the close
        viewer = store.tail.join(TailKey("default", "ix_open"), head=0)
        stream = TailSubscription(
            "ix_open", after=0, replay=[], terminal=False, viewer=viewer, id_field="job_id", chained=False
        )
        store.tail.wake(Wake("default", "ix_open", 1))
        await asyncio.wait_for(reading.wait(), 5.0)
        tasks = list(store.tail._tasks)  # noqa: SLF001 - the poll and the read of the tail
        await store.aclose()
        release.set()
        return tasks, await stream.next_frame(1.0), stream.ended, store

    tasks, frame, ended, store = asyncio.run(scenario())

    assert tasks and all(task.done() for task in tasks), "a read of the tail outlived the store's close"
    assert frame is None and ended, "the open stream did not learn that its tail stopped"
    with pytest.raises(RuntimeError):
        store.tail.join(TailKey("default", "ix_late"), head=0)


def test_the_channel_of_the_process_wakes_the_tails_of_runs_and_jobs_and_neither_reads_for_the_other() -> None:
    container = make_indexing_client().app.state.container
    hubs = {"run": container.run_store.tail, "job": container.indexing_service.job_store.tail}
    reads: list[tuple[str, str]] = []
    for name, hub in hubs.items():

        async def counted(tenant_id: str, entity_id: str, after: int, limit: int, *, name: str = name) -> list[Any]:
            reads.append((name, entity_id))
            return []

        hub._read_rows = counted  # noqa: SLF001 - count the reads of each tail
    channel = live_channel.active_live_channel()
    assert channel is not None
    run_id, job_id = new_run_id(), new_indexing_job_id()

    async def scenario() -> None:
        run_viewer = hubs["run"].join(TailKey("default", run_id), head=0)
        job_viewer = hubs["job"].join(TailKey("default", job_id), head=0)
        try:
            await channel.publish([Wake("default", run_id, 1)])
            await _until(lambda: len(reads) == 1, "the run's tail read")
            await channel.publish([Wake("default", job_id, 1)])
            await _until(lambda: len(reads) == 2, "the job's tail read")
            for _ in range(5):
                await asyncio.sleep(0)
        finally:
            run_viewer.leave()
            job_viewer.leave()

    asyncio.run(scenario())

    assert reads == [("run", run_id), ("job", job_id)]
    assert run_id.split("_", 1)[0] != job_id.split("_", 1)[0], "run ids and job ids share their prefix"


def test_a_join_at_the_tail_of_jobs_reads_no_progress_and_one_at_the_tail_of_runs_does(monkeypatch) -> None:
    """Both tails follow the one channel of the process, which keeps the progress of runs; no job keeps any."""
    monkeypatch.setattr(live_channel, "_active", None)  # the composition makes its channel the process's
    container = make_indexing_client().app.state.container
    channel = container.live_channel
    reads: list[str] = []
    read_progress = channel.read_progress

    async def counted(tenant_id: str, run_id: str) -> dict[str, dict[str, Any]]:
        reads.append(run_id)
        return await read_progress(tenant_id, run_id)

    channel.read_progress = counted
    run_id, job_id = new_run_id(), new_indexing_job_id()

    async def scenario() -> None:
        job_viewer = container.indexing_service.job_store.tail.join(TailKey("default", job_id), head=0)
        run_viewer = container.run_store.tail.join(TailKey("default", run_id), head=0)
        try:
            # The job's tail was joined first: a read its join started would come before the run's.
            await _until(lambda: run_id in reads, "the join at the tail of runs read the run's progress")
            for _ in range(5):
                await asyncio.sleep(0)
        finally:
            run_viewer.leave()
            job_viewer.leave()

    asyncio.run(scenario())

    assert reads == [run_id], "the join at the tail of jobs read a progress that no job keeps"
