"""A handle writes the segment's queued events before it ends or parks the run, and routes its own emits through them."""

from __future__ import annotations

import threading

import pytest

from inqtrix.harness.contracts.events import EventOutcome
from inqtrix.harness.testing import PROBE_EVENT
from inqtrix.harness.contracts.segments import CancelSignal, SegmentClosing
from inqtrix.harness.events import EmitterUnusable, EventCatalog, EventEmitter
from inqtrix.runs.records import RunHandle
from inqtrix.worker.loop import FencedRunHandle


class _Store:
    """A store that logs the order of what reaches it."""

    def __init__(self) -> None:
        self.log: list[str] = []

    async def acomplete(self, *args, **kwargs):
        self.log.append("complete")
        return True

    async def afail(self, *args, **kwargs):
        self.log.append("fail")
        return True

    async def amark_cancelled(self, *args, **kwargs):
        self.log.append("cancel")
        return True

    async def amark_waiting(self, *args, **kwargs):
        self.log.append("wait")
        return True

    async def aemit(self, *args, **kwargs):
        self.log.append("direct")
        return True

    def emit(self, *args, **kwargs):
        self.log.append("direct")
        return True


async def _bound(handle_type: str, outcome: EventOutcome = EventOutcome.LANDED):
    store = _Store()

    async def flush(events):
        store.log.append(f"events:{len(events)}")
        return [outcome] * len(events)

    emitter = EventEmitter(flush, EventCatalog.build([]), segment_id="seg_x_1", attempt=1, interval=60.0)
    emitter.start()
    if handle_type == "fenced":
        handle = FencedRunHandle(store, "run_x", CancelSignal(), 1)  # type: ignore[arg-type]
    else:
        handle = RunHandle(store, "run_x", CancelSignal())  # type: ignore[arg-type]
    handle.closing = SegmentClosing(events=emitter)
    return store, handle, emitter


_TRANSITIONS = {
    "complete": lambda handle: handle.complete({"answer": "done"}),
    "fail": lambda handle: handle.fail("broken"),
    "cancel": lambda handle: handle.cancel("stop"),
    "wait": lambda handle: handle.wait("waiting_for_input"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("handle_type", ["plain", "fenced"])
@pytest.mark.parametrize("transition", sorted(_TRANSITIONS))
async def test_queued_events_are_written_before_the_run_ends_or_parks(handle_type: str, transition: str) -> None:
    store, handle, emitter = await _bound(handle_type)
    handle.emit(PROBE_EVENT, {"probe": 1})
    await _TRANSITIONS[transition](handle)

    assert store.log == ["events:1", transition]
    await emitter.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("handle_type", ["plain", "fenced"])
async def test_the_handles_own_emits_join_the_segments_queue(handle_type: str) -> None:
    store, handle, emitter = await _bound(handle_type)
    await handle.aemit(PROBE_EVENT, {"probe": 1})
    threading.Thread(target=lambda: handle.emit(PROBE_EVENT, {"probe": 2})).start()
    await emitter.flush()
    await handle.complete({"answer": "done"})

    assert "direct" not in store.log
    assert store.log[-1] == "complete"
    await emitter.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("transition", sorted(_TRANSITIONS))
async def test_no_transition_follows_a_superseded_flush(transition: str) -> None:
    store, handle, emitter = await _bound("fenced", EventOutcome.SUPERSEDED)
    handle.emit(PROBE_EVENT, {"probe": 1})
    with pytest.raises(EmitterUnusable):
        await _TRANSITIONS[transition](handle)

    assert store.log == ["events:1"]
    await emitter.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("handle_type", ["plain", "fenced"])
async def test_a_failed_stream_refuses_every_ending_also_after_the_segment_ended(handle_type: str) -> None:
    """After a failed flush the segment ends without a terminal write, and so does the worker after it."""
    store = _Store()

    async def broken(events):
        raise ConnectionError("the database went away")

    emitter = EventEmitter(broken, EventCatalog.build([]), segment_id="seg_x_1", attempt=1, interval=60.0)
    emitter.start()
    if handle_type == "fenced":
        handle = FencedRunHandle(store, "run_x", CancelSignal(), 1)  # type: ignore[arg-type]
    else:
        handle = RunHandle(store, "run_x", CancelSignal())  # type: ignore[arg-type]
    handle.closing = SegmentClosing(events=emitter)
    handle.emit(PROBE_EVENT, {"probe": 1})
    with pytest.raises(ConnectionError):
        await handle.complete({"answer": "done"})
    # The segment's end; the worker's last resort for a failed body comes after it.
    await emitter.aclose()

    with pytest.raises(EmitterUnusable):
        await handle.fail("the body failed")
    with pytest.raises(EmitterUnusable):
        handle.emit(PROBE_EVENT, {"probe": 2})
    assert store.log == []
