"""The live part of an indexing job's event stream: frames from the store's tail, never a thread per viewer.

The route reads a running job's frames from the tail of the indexing store, one read per wake for every
viewer of the process, each frame through the visibility gate, and the job's end ends every stream.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable
from typing import Any

import httpx

from inqtrix.runs import event_tail
from tests.contract._app import parse_sse_frames
from tests.test_indexing_routes import make_indexing_client
from tests.test_runs_sharing import OWNER, user_headers


async def _until(holds: Callable[[], Any], what: str) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 10.0
    while not holds():
        assert loop.time() < deadline, f"never happened: {what}"
        await asyncio.sleep(0.01)


def test_fifty_viewers_of_a_job_take_no_thread_and_cost_reads_by_wake_not_by_viewer(monkeypatch) -> None:
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    app = make_indexing_client().app
    jobs = app.state.container.indexing_service.job_store
    started, release = threading.Event(), threading.Event()

    def held(handle: Any) -> None:
        handle.begin(2)
        started.set()
        assert release.wait(timeout=30)
        handle.progress(completed_documents=1)
        handle.progress(completed_documents=2)
        handle.complete()

    hub = jobs.tail
    reads: list[tuple[Any, ...]] = []
    read = hub._read_rows  # noqa: SLF001 - count the reads of the tail

    async def counted(*args: Any) -> list[dict[str, Any]]:
        reads.append(args)
        return await read(*args)

    hub._read_rows = counted  # noqa: SLF001

    async def scenario() -> tuple[list[httpx.Response], int, int, int, int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", headers=user_headers(OWNER)
        ) as http:
            collection_id = (await http.post("/v1/knowledge/collections", json={"name": "Viele"})).json()["id"]
            job_id = jobs.submit(
                collection_id=collection_id,
                collection_name="Viele",
                embedding_model="stub-embed-8",
                created_by_user_id=OWNER,
                created_by_tenant_id="default",
                work=held,
            )["job_id"]
            await _until(started.is_set, "the job is running")
            record = jobs._records[job_id]  # noqa: SLF001 - the job's log
            url = f"/v1/knowledge/indexing-jobs/{job_id}/events"
            # One after the other: the request around a stream may borrow a pool thread
            # for a moment and give it back, a stream itself keeps none.
            first = asyncio.create_task(http.get(url))
            await _until(lambda: hub.viewers(job_id) == 1, "the first viewer joined")
            one_viewer = threading.active_count()
            rest = []
            for count in range(2, 51):
                rest.append(asyncio.create_task(http.get(url)))
                await _until(lambda: hub.viewers(job_id) == count, f"viewer {count} joined")
            fifty_viewers = threading.active_count()
            joined_at, reads_before = record.event_seq, len(reads)
            release.set()
            responses = await asyncio.wait_for(asyncio.gather(first, *rest), 15.0)
            return responses, one_viewer, fifty_viewers, record.event_seq - joined_at, len(reads) - reads_before

    try:
        responses, one_viewer, fifty_viewers, rows_after, reads_after = asyncio.run(scenario())
    finally:
        release.set()

    assert fifty_viewers == one_viewer, "a viewer of the job took a thread"
    assert 0 < reads_after <= rows_after, "the tail read per viewer instead of per wake"
    for response in responses:
        types = [json.loads(data)["type"] for _name, data in parse_sse_frames(response.text) if data]
        assert types[-1] == "inqtrix.index.completed"
        assert types.count("inqtrix.index.completed") == 1
