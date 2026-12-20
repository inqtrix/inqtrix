"""The progress of a child reaches the streams of the child and of its parent, and no run's log.

The child's claim reads its ancestors from the locked path; its segment's publisher writes each bundle into the
progress of the child and of the parent, and wakes both. A viewer of either run gets the child's frame, named by
the child's run, its parent, its segment and its attempt; neither run's log holds a row of it.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from inqtrix.harness.contracts.events import PROGRESS_EVENT
from inqtrix.harness.contracts.progress import ProgressUnit
from inqtrix.runs import event_tail, live_channel
from inqtrix.runs.event_tail import TailSubscription
from inqtrix.runs.live_channel import LocalLiveChannel
from tests.runs.progress_segment import end_segment, memory_store, open_segment


async def _progress_of(stream: TailSubscription) -> dict[str, Any] | None:
    """The first progress frame *stream* delivers live; ``None`` when none came within two seconds."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 2.0
    while (left := deadline - loop.time()) > 0:
        frame = await stream.next_frame(left)
        if frame is None:
            return None
        if frame["type"] == PROGRESS_EVENT:
            return frame
    return None


@pytest.mark.asyncio
async def test_a_childs_progress_reaches_its_own_stream_and_its_parents_without_a_row(monkeypatch) -> None:
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    channel = LocalLiveChannel()
    monkeypatch.setattr(live_channel, "_active", channel)
    store = memory_store()
    store.tail.follow(channel, progress=channel)
    reported, release = asyncio.Event(), asyncio.Event()

    async def parent_work(handle) -> None:
        await release.wait()
        await handle.complete({})

    async def child_work(handle) -> None:
        ctx = (await open_segment(store, handle)).context
        with ctx.progress.bind("invocation", "call_child", operation_id="documents.analyze") as call:
            call.update(stage="read", done=1, total=3, unit=ProgressUnit.WINDOW)
            reported.set()
            await release.wait()
        await end_segment(handle)

    parent = store.submit(
        mode="research", workflow_contract=1, question="parent", stack_name="default", work=parent_work, kind="agent"
    )
    child = store.submit(
        mode="research",
        workflow_contract=1,
        question="child",
        stack_name="default",
        work=child_work,
        kind="agent_child",
        parent_run_id=parent["run_id"],
        request_payload={"body": {"parent_task_id": "call_parent:0"}},
    )
    streams = [await store.asubscribe(child["run_id"]), await store.asubscribe(parent["run_id"])]
    try:
        await asyncio.wait_for(reported.wait(), 5.0)
        frames = [await _progress_of(stream) for stream in streams]
    finally:
        release.set()
        for stream in streams:
            stream.close()
        await store.aclose()
    logs = [(await store.asubscribe(run["run_id"], stream=False)).replay for run in (child, parent)]

    assert frames[0] is not None, "the child's own stream never got its progress"
    assert frames[1] is not None, "the parent's stream never got its child's progress"
    for frame in frames:
        assert (frame["run_id"], frame["parent_run_id"]) == (child["run_id"], parent["run_id"])
        assert (frame["data"]["scope_id"], frame["data"]["done"]) == ("call_child", 1)
        assert frame["segment_id"] and frame["attempt"] == 1
    assert all(row["type"] != PROGRESS_EVENT for log in logs for row in log)
