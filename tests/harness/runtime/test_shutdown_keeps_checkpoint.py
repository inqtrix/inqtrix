"""A segment that ends without its run's terminal write keeps the run's checkpoint.

The shutdown cancels the segment's own task: no closing work runs, the run stays where it
was for the redelivery. A stop whose terminal write did not land (the claim went to another
attempt) leaves the thread to the attempt that holds the run.
"""

from __future__ import annotations

import asyncio

import pytest

from tests._segment_frame import ModelCallBody, TimelineHandle, TimelineQuota, execute


@pytest.mark.asyncio
async def test_a_shutdown_books_what_the_segment_spent_and_does_no_other_closing_work() -> None:
    """The usage counts however the segment ended; no open calls ended, no terminal state, the checkpoint stays."""
    timeline: list[str] = []
    body = ModelCallBody(timeline)
    frame = asyncio.ensure_future(execute(TimelineHandle(timeline), body, quota=TimelineQuota(timeline)))
    await body.started.wait()

    frame.cancel()
    with pytest.raises(asyncio.CancelledError):
        await frame

    assert body.call_cancelled
    assert timeline == ["quota:10"]


@pytest.mark.asyncio
async def test_a_stop_whose_terminal_write_did_not_land_keeps_the_checkpoint() -> None:
    """Only a landed terminal write lets the segment close its thread."""
    timeline: list[str] = []
    handle = TimelineHandle(timeline, lands=False)
    body = ModelCallBody(timeline)
    frame = asyncio.ensure_future(execute(handle, body, quota=TimelineQuota(timeline)))
    await body.started.wait()

    await asyncio.to_thread(handle.cancel_event.set)
    await asyncio.wait_for(frame, 2)

    assert timeline == ["open_calls", "quota:10", "outcome:cancelled", "cancel:client_requested_cancel"]
