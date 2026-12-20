"""The end of a run segment: what the outermost frame does once its body has returned or raised.

The frame books the segment's usage, publishes a completed answer, writes the terminal
state and only then lets the body close its thread; a body's failure takes the same way.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from inqtrix.harness.contracts.errors import AgentCancelled
from inqtrix.services import run_service
from inqtrix.services.run_service import drain_segment_rest
from tests._segment_frame import TimelineBody as _Body
from tests._segment_frame import TimelineHandle as _Handle
from tests._segment_frame import TimelineQuota as _Quota
from tests._segment_frame import execute as _execute


@pytest.mark.asyncio
async def test_the_answer_is_published_before_the_thread_closes() -> None:
    """A crash between publication and terminal write still finds the checkpoint."""
    timeline: list[str] = []

    await _execute(_Handle(timeline), _Body(timeline), quota=_Quota(timeline))
    await drain_segment_rest()

    assert timeline == ["quota:10", "publish", "complete", "close_thread"]


@pytest.mark.asyncio
async def test_a_stop_during_the_publication_sends_the_stop_record_before_the_end() -> None:
    """The body said completed; a stop while its answer is published cancels the run, and the stop's record
    follows before the terminal write: readers take the last, so the run never ends as completed."""
    timeline: list[str] = []

    class StoppedWhilePublishing(_Handle):
        async def emit_answer(self, _answer, **_kwargs):
            self.timeline.append("publish")
            raise AgentCancelled("Run stopped while its answer was published.")

    await _execute(StoppedWhilePublishing(timeline), _Body(timeline), quota=_Quota(timeline))
    await drain_segment_rest()

    assert timeline == ["quota:10", "publish", "outcome:cancelled", "cancel:client_requested_cancel", "close_thread"]


@pytest.mark.asyncio
async def test_a_cancel_raised_after_the_review_books_the_segment_usage() -> None:
    """A stop the body saw itself takes the frame's way: open calls, usage, outcome, end, thread."""
    timeline: list[str] = []

    await _execute(_Handle(timeline), _Body(timeline, raises=AgentCancelled("stop")), quota=_Quota(timeline))
    await drain_segment_rest()

    assert timeline == [
        "open_calls", "quota:10", "outcome:cancelled", "cancel:client_requested_cancel", "close_thread",
    ]


@pytest.mark.asyncio
async def test_a_failing_step_is_named_and_the_steps_after_it_still_run(caplog) -> None:
    timeline: list[str] = []

    class FailedQuota(_Quota):
        async def record_subject(self, _subject, _dimension, amount):
            raise RuntimeError("usage gone")

    async def close_gone() -> None:
        raise RuntimeError("archive down")

    with caplog.at_level(logging.WARNING, logger="inqtrix"):
        await _execute(
            _Handle(timeline), _Body(timeline, close_thread=close_gone), quota=FailedQuota(timeline)
        )
        await drain_segment_rest()

    assert timeline == ["publish", "complete"]
    warnings = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert any("quota" in message for message in warnings), warnings
    assert any("close_thread" in message for message in warnings), warnings


@pytest.mark.asyncio
async def test_a_terminal_write_that_did_not_land_closes_no_thread() -> None:
    """A segment that lost its claim leaves the checkpoint to the attempt that holds it."""
    timeline: list[str] = []

    await _execute(_Handle(timeline, lands=False), _Body(timeline))
    await drain_segment_rest()

    assert timeline == ["publish", "complete"]


@pytest.mark.asyncio
async def test_a_hanging_close_leaves_the_run_terminal_and_the_drain_waits_for_it(monkeypatch, caplog) -> None:
    monkeypatch.setattr(run_service, "FINALIZE_TIMEOUT_SECONDS", 0.05)
    timeline: list[str] = []
    release = asyncio.Event()

    async def slow_close() -> None:
        timeline.append("close_thread started")
        await release.wait()
        timeline.append("close_thread")

    with caplog.at_level(logging.WARNING, logger="inqtrix"):
        await _execute(_Handle(timeline), _Body(timeline, close_thread=slow_close))

    assert timeline == ["publish", "complete", "close_thread started"]
    assert any("close_thread" in record.getMessage() for record in caplog.records if record.levelno == logging.WARNING)
    drained = asyncio.ensure_future(drain_segment_rest())
    await asyncio.sleep(0.05)
    assert not drained.done()
    release.set()
    await drained
    assert timeline[-1] == "close_thread"
