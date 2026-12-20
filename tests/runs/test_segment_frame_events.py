"""The frame writes what the segment's emitter still holds and ends its flusher, however the body ended.

It ends the segment's progress too, and says whether the run ended with it: a run whose terminal write
landed takes its progress along.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from inqtrix.harness.contracts.events import EventOutcome
from inqtrix.harness.testing import PROBE_EVENT
from inqtrix.harness.events import EventCatalog, EventEmitter
from tests._segment_frame import TimelineBody, TimelineHandle, execute


class _EmittingBody(TimelineBody):
    """A body that opens the segment's emitter the way the opener does and queues one event."""

    def __init__(self, timeline: list[str], written: list[int], *, raises: BaseException | None = None) -> None:
        super().__init__(timeline, raises=raises)
        self.written = written
        self.emitter: EventEmitter | None = None

    async def run(self, request: Any, *, runtime: Any, context: Any):
        async def flush(events):
            self.written.append(len(events))
            return [EventOutcome.LANDED] * len(events)

        self.emitter = EventEmitter(flush, EventCatalog.build([]), segment_id="seg_frame_1", attempt=1, interval=60.0)
        self.emitter.start()
        context.segment.closing.events = self.emitter
        self.emitter.emit(PROBE_EVENT, {"probe": 1})
        return await super().run(request, runtime=runtime, context=context)


@pytest.mark.asyncio
@pytest.mark.parametrize("raises", [None, RuntimeError("body broke")])
async def test_the_segments_end_writes_the_queued_events_and_ends_the_flusher(raises: BaseException | None) -> None:
    timeline: list[str] = []
    written: list[int] = []
    body = _EmittingBody(timeline, written, raises=raises)
    await execute(TimelineHandle(timeline), body)

    assert written == [1]
    assert body.emitter is not None and body.emitter.closed
    assert not [task for task in asyncio.all_tasks() if task.get_name() == "inqtrix-event-flusher"]


class _ReportingBody(TimelineBody):
    """A body that leaves the end of its segment's progress to the frame, as the opener does."""

    def __init__(self, timeline: list[str], *, raises: BaseException | None = None) -> None:
        super().__init__(timeline, raises=raises)

    async def run(self, request: Any, *, runtime: Any, context: Any):
        async def end_progress(run_ended: bool) -> None:
            self.timeline.append(f"progress_ended:{run_ended}")

        context.segment.closing.progress = end_progress
        return await super().run(request, runtime=runtime, context=context)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raises", "lands", "end"),
    [(None, True, "complete"), (RuntimeError("body broke"), True, "fail:server_error"), (None, False, "complete")],
    ids=["completed", "failed", "terminal_refused"],
)
async def test_the_segments_end_ends_its_progress_and_a_run_that_ended_takes_it_along(
    raises: BaseException | None, lands: bool, end: str
) -> None:
    timeline: list[str] = []
    await execute(TimelineHandle(timeline, lands=lands), _ReportingBody(timeline, raises=raises))

    assert [entry for entry in timeline if entry in (end, f"progress_ended:{lands}")] == [
        end,
        f"progress_ended:{lands}",
    ], timeline
