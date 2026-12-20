"""The emitter of a segment: emission time, its segment and calls, failed flushes, two sources, the flusher's end,
unknown and retired types, payloads the model of their type refuses."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Sequence

import pytest
from pydantic import ValidationError

from inqtrix.harness.contracts.events import (
    TOOL_FINISHED_EVENT,
    TOOL_STARTED_EVENT,
    EventOutcome,
    PendingEvent,
)
from inqtrix.harness.events import EmitterUnusable, EventCatalog, EventEmitter, RetiredEventType, UnknownEventType
from inqtrix.harness.testing import PROBE_EVENT

RETIRED = ("inqtrix.agent.activity", "inqtrix.node.started", "inqtrix.node.finished", "inqtrix.node.failed")
"""The types the catalog keeps only so that stored runs replay."""

SEGMENT = "seg_emitter_2"
ATTEMPT = 3


class _Sink:
    """A flush that records its bundles and answers with a fixed outcome or error."""

    def __init__(self, outcome: EventOutcome = EventOutcome.LANDED, error: Exception | None = None, delay: float = 0.0):
        self.bundles: list[list[PendingEvent]] = []
        self.written_at: list[float] = []
        self.outcome = outcome
        self.error = error
        self.delay = delay

    async def __call__(self, events: Sequence[PendingEvent]) -> list[EventOutcome]:
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        self.bundles.append(list(events))
        self.written_at.append(time.time())
        return [self.outcome] * len(events)

    @property
    def probes(self) -> list[object]:
        return [event.payload["probe"] for bundle in self.bundles for event in bundle]


def _emitter(sink: _Sink, **limits: float) -> EventEmitter:
    emitter = EventEmitter(sink, EventCatalog.build([]), segment_id=SEGMENT, attempt=ATTEMPT, **limits)
    emitter.start()
    return emitter


@pytest.mark.asyncio
async def test_an_event_keeps_the_time_it_was_queued() -> None:
    sink = _Sink()
    emitter = _emitter(sink)
    before = time.time()
    emitter.emit(PROBE_EVENT, {"probe": 1})
    queued = time.time()
    await asyncio.sleep(0.1)
    await emitter.flush()
    await emitter.aclose()

    stamped = sink.bundles[0][0].created_at
    assert before <= stamped <= queued
    assert sink.written_at[0] - stamped >= 0.05


@pytest.mark.asyncio
async def test_every_event_names_its_segment_and_attempt_and_a_call_event_its_call() -> None:
    sink = _Sink()
    emitter = _emitter(sink)
    emitter.emit(TOOL_STARTED_EVENT, {"tool": "web_instant", "invocation_id": "call_7"})
    emitter.emit(PROBE_EVENT, {"probe": 1})
    emitter.emit(TOOL_FINISHED_EVENT, {"tool": "web_instant", "invocation_id": "call_7", "outcome": "ok"})
    await emitter.flush()
    await emitter.aclose()

    assert [
        (event.event_type, event.segment_id, event.attempt, event.invocation_id) for event in sink.bundles[0]
    ] == [
        (TOOL_STARTED_EVENT, SEGMENT, ATTEMPT, "call_7"),
        (PROBE_EVENT, SEGMENT, ATTEMPT, None),
        (TOOL_FINISHED_EVENT, SEGMENT, ATTEMPT, "call_7"),
    ]


@pytest.mark.asyncio
async def test_flush_gives_the_outcome_of_every_event_also_when_the_flusher_wrote_it_before() -> None:
    sink = _Sink()
    emitter = _emitter(sink, interval=0.01)
    ticket = emitter.emit(PROBE_EVENT, {"probe": 1})
    await asyncio.sleep(0.1)
    assert sink.probes == [1]
    assert await emitter.flush() == [EventOutcome.LANDED]
    assert ticket.outcome is EventOutcome.LANDED
    await emitter.aclose()


@pytest.mark.asyncio
async def test_a_failed_flush_raises_and_the_emitter_takes_nothing_more() -> None:
    sink = _Sink(error=RuntimeError("database gone"))
    emitter = _emitter(sink)
    emitter.emit(PROBE_EVENT, {"probe": 1})
    with pytest.raises(RuntimeError, match="database gone"):
        await emitter.flush()

    with pytest.raises(EmitterUnusable):
        emitter.emit(PROBE_EVENT, {"probe": 2})
    with pytest.raises(EmitterUnusable):
        await emitter.flush()
    await emitter.aclose()
    assert sink.bundles == []


@pytest.mark.asyncio
async def test_a_superseded_flush_reports_it_and_then_the_emitter_takes_nothing_more() -> None:
    sink = _Sink(outcome=EventOutcome.SUPERSEDED)
    emitter = _emitter(sink)
    emitter.emit(PROBE_EVENT, {"probe": 1})
    assert await emitter.flush() == [EventOutcome.SUPERSEDED]

    with pytest.raises(EmitterUnusable):
        emitter.check_usable()
    with pytest.raises(EmitterUnusable):
        emitter.emit(PROBE_EVENT, {"probe": 2})
    with pytest.raises(EmitterUnusable):
        await emitter.flush()
    await emitter.aclose()


@pytest.mark.asyncio
async def test_two_sources_keep_their_own_order_and_the_loop_wakes_for_a_thread() -> None:
    sink = _Sink()
    emitter = _emitter(sink, interval=0.01, max_events=1000)

    def from_thread() -> None:
        for number in range(50):
            emitter.emit(PROBE_EVENT, {"probe": ("thread", number)})

    thread = threading.Thread(target=from_thread)
    thread.start()
    for number in range(50):
        emitter.emit(PROBE_EVENT, {"probe": ("loop", number)})
        await asyncio.sleep(0)
    thread.join()
    # No flush call: the flusher alone must have been woken by both sources.
    for _ in range(100):
        if len(sink.probes) == 100:
            break
        await asyncio.sleep(0.02)

    probes = sink.probes
    assert len(probes) == 100
    for source in ("thread", "loop"):
        assert [number for name, number in probes if name == source] == list(range(50))
    await emitter.aclose()


@pytest.mark.asyncio
async def test_a_thread_alone_wakes_an_idle_loop() -> None:
    sink = _Sink()
    written = asyncio.Event()
    inner = sink.__call__

    async def noting(events):
        outcomes = await inner(events)
        written.set()
        return outcomes

    emitter = EventEmitter(noting, EventCatalog.build([]), segment_id=SEGMENT, attempt=ATTEMPT, interval=0.01)
    emitter.start()

    def late() -> None:
        # By now the loop sleeps in its selector with nothing else to do: only a thread-safe wake
        # brings it back before the timeout.
        time.sleep(0.3)
        emitter.emit(PROBE_EVENT, {"probe": "late"})

    thread = threading.Thread(target=late)
    thread.start()
    await asyncio.wait_for(written.wait(), 2.0)
    thread.join()
    assert sink.probes == ["late"]
    await emitter.aclose()


@pytest.mark.asyncio
async def test_the_flusher_ends_with_the_segment() -> None:
    sink = _Sink()
    emitter = _emitter(sink)
    flusher = emitter._task
    assert flusher is not None and not flusher.done()
    emitter.emit(PROBE_EVENT, {"probe": 1})
    # Bounded: a flusher that never ends would hold the segment's end forever.
    await asyncio.wait_for(emitter.aclose(), 2.0)

    assert flusher.done()
    assert sink.probes == [1]
    assert emitter.closed
    with pytest.raises(EmitterUnusable):
        emitter.emit(PROBE_EVENT, {"probe": 2})
    assert not [task for task in asyncio.all_tasks() if task.get_name() == "inqtrix-event-flusher"]


@pytest.mark.asyncio
async def test_an_unknown_type_raises_loudly_and_queues_nothing() -> None:
    sink = _Sink()
    emitter = _emitter(sink)
    with pytest.raises(UnknownEventType):
        emitter.emit("inqtrix.never.sent", {"probe": 1})
    await emitter.flush()
    await emitter.aclose()
    assert sink.bundles == []


@pytest.mark.asyncio
async def test_a_payload_the_model_of_its_type_refuses_fails_at_the_emit_and_queues_nothing() -> None:
    """A finished call in the shape of the first version: no outcome, and a status and a preview its model
    has no place for."""
    sink = _Sink()
    emitter = _emitter(sink)
    with pytest.raises(ValidationError):
        emitter.emit(
            TOOL_FINISHED_EVENT,
            {"tool": "web_instant", "invocation_id": "call_7", "status": "success", "result_preview": "3 Treffer"},
        )
    await emitter.flush()
    await emitter.aclose()
    assert sink.bundles == []


@pytest.mark.asyncio
async def test_thirty_two_events_flush_without_waiting_for_the_interval() -> None:
    sink = _Sink()
    emitter = _emitter(sink, interval=30.0)
    for number in range(32):
        emitter.emit(PROBE_EVENT, {"probe": number})
    for _ in range(100):
        if sink.bundles:
            break
        await asyncio.sleep(0.02)
    assert [len(bundle) for bundle in sink.bundles] == [32]
    await emitter.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("event_type", RETIRED)
async def test_a_retired_type_raises_loudly_and_queues_nothing(event_type: str) -> None:
    sink = _Sink()
    emitter = _emitter(sink)
    with pytest.raises(RetiredEventType):
        emitter.emit(event_type, {"probe": 1})
    await emitter.flush()
    await emitter.aclose()
    assert sink.bundles == []
