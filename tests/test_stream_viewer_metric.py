"""The concurrent-viewer histogram, observed where a viewer joins the process tail.

Each join observes the concurrency its run or job just reached — per job
kind, deliberately without entity ids — for the run streams and the
indexing streams alike.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

from inqtrix.observability.metrics_defs import (
    active_metrics,
    set_active_metrics,
)
from inqtrix.runs.indexing_memory import IndexingJobStore


class _Recorder:
    def __init__(self) -> None:
        self.observed: list[tuple[str, int]] = []

    def observe_stream_viewers(self, *, job_kind: str, concurrent: int) -> None:
        self.observed.append((job_kind, concurrent))


def _held_jobs(store: IndexingJobStore, count: int) -> tuple[list[str], threading.Event]:
    """*count* jobs of their own collections that stay open until the test releases them."""
    release = threading.Event()

    def held(handle: Any) -> None:
        assert release.wait(timeout=30)
        handle.complete()

    job_ids = [
        store.submit(
            collection_id=f"kc_viewers_{index}",
            collection_name="Viewers",
            embedding_model="stub-embed-8",
            work=held,
        )["job_id"]
        for index in range(count)
    ]
    return job_ids, release


def _indexing_store() -> IndexingJobStore:
    return IndexingJobStore(
        max_concurrent=1, max_queue_size=5, completed_ttl_seconds=30, event_buffer_size=10, history_limit=10
    )


def test_each_join_of_a_job_stream_observes_the_job_concurrency() -> None:
    """The indexing stream's viewers join the store's tail, which feeds the histogram per join."""
    store = _indexing_store()
    (job_a, job_b), release = _held_jobs(store, 2)

    async def joins() -> None:
        first = await store.asubscribe(job_a)
        second = await store.asubscribe(job_a)
        other = await store.asubscribe(job_b)
        first.close()
        third = await store.asubscribe(job_a)
        for stream in (second, other, third):
            stream.close()

    recorder = _Recorder()
    previous = active_metrics()
    set_active_metrics(recorder)  # type: ignore[arg-type]
    try:
        asyncio.run(joins())
    finally:
        set_active_metrics(previous)
        release.set()
    assert recorder.observed == [
        ("Durable indexing job", 1),
        ("Durable indexing job", 2),
        ("Durable indexing job", 1),
        ("Durable indexing job", 2),
    ], (
        "the histogram must see the concurrency the job reached at "
        "each join — per job, never summed across jobs"
    )


def test_without_active_metrics_a_job_stream_still_joins_its_tail() -> None:
    store = _indexing_store()
    (job_id,), release = _held_jobs(store, 1)

    async def join() -> int:
        stream = await store.asubscribe(job_id)
        try:
            return store.tail.viewers(job_id)
        finally:
            stream.close()

    previous = active_metrics()
    set_active_metrics(None)
    try:
        assert asyncio.run(join()) == 1
    finally:
        set_active_metrics(previous)
        release.set()


def test_each_join_of_the_run_tail_observes_the_run_concurrency() -> None:
    """The run stream's viewers join the process tail, which feeds the same histogram per join."""
    import asyncio

    from inqtrix.runs.event_tail import TailHub, TailKey

    async def no_rows(*_args) -> list:
        return []

    async def joins() -> None:
        hub = TailHub(no_rows, job_kind="Native run")
        try:
            first = hub.join(TailKey("default", "run_a"), head=0)
            hub.join(TailKey("default", "run_a"), head=0)
            hub.join(TailKey("default", "run_b"), head=0)
            first.leave()
            hub.join(TailKey("default", "run_a"), head=0)
        finally:
            await hub.aclose()

    recorder = _Recorder()
    previous = active_metrics()
    set_active_metrics(recorder)  # type: ignore[arg-type]
    try:
        asyncio.run(joins())
    finally:
        set_active_metrics(previous)
    assert recorder.observed == [
        ("Native run", 1),
        ("Native run", 2),
        ("Native run", 1),
        ("Native run", 2),
    ]


def test_a_json_read_of_a_run_joins_no_tail() -> None:
    """``stream=False`` reads one page and never counts as a viewer of the run."""
    import asyncio

    from inqtrix.runs.memory_store import RunStore
    from tests._run_bodies import on_lane

    store = RunStore(max_concurrent=1, max_queue_size=1, completed_ttl_seconds=30, event_buffer_size=10)
    release = threading.Event()
    run_id = store.submit(
        mode="research",
        workflow_contract=1,
        question="q",
        stack_name="default",
        work=on_lane(lambda handle: (release.wait(5), handle.complete({}))),
    )["run_id"]

    async def read_once() -> tuple[int, int]:
        page = await store.asubscribe(run_id, stream=False)
        try:
            after_the_page = store.tail.viewers(run_id)
        finally:
            page.close()
        streamed = await store.asubscribe(run_id)
        try:
            return after_the_page, store.tail.viewers(run_id)
        finally:
            streamed.close()

    try:
        assert asyncio.run(read_once()) == (0, 1)
    finally:
        release.set()


def test_the_real_histogram_carries_no_entity_labels() -> None:
    prometheus = __import__("importlib").import_module("prometheus_client")
    from inqtrix.observability.metrics_defs import build_call_metrics

    registry = prometheus.CollectorRegistry()
    metrics = build_call_metrics(registry)
    metrics.observe_stream_viewers(job_kind="Run", concurrent=2)
    metrics.observe_stream_viewers(job_kind="Run", concurrent=1)
    rendered = prometheus.generate_latest(registry).decode()
    series = [
        line
        for line in rendered.splitlines()
        if line.startswith("inqtrix_stream_concurrent_viewers")
    ]
    assert series, "the histogram must render"
    assert any('job_kind="Run"' in line for line in series)
    assert any('le="1.0"' in line for line in series)
    # The label SET is the cardinality contract: job_kind only.
    assert all("entity" not in line and "run_id" not in line for line in series)
