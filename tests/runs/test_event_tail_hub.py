"""The process tail of run events: one read per wake for every viewer of a run, a queue per viewer.

A viewer joins the tail of its run before it reads its replay. The tail reads the run's new rows once
after a wake, or on its fallback poll when a wake got lost, one read at a time, and hands them to the
queue of every viewer; a viewer drops what its replay already delivered. A viewer whose queue is full
gets the gap frame and ends alone, the others go on.

The run's progress is the tail's second source: a joining viewer gets the newest frame of each open scope
after its replay and the live marker, and a viewer that falls behind keeps the newest frame of each scope,
outside the limits of its queue. Progress that cannot be read costs one warning per outage, without a
traceback, and an info line once a read works again; the stored rows flow on meanwhile.

The run's answer stream is the third: the tail reads it once per answer wake, for every viewer. A frame goes
out only once the stored events it follows reached its viewer, read once more after a hold; a frame that
cannot follow, a viewer whose holding of answer frames overflows, and an attempt that reached the tail
without its first frames each cost that viewer the live text of the attempt, as a live gap, never its stream.
A channel that cannot be read tells each stream once that it goes on without live text.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest
from prometheus_client import CollectorRegistry

from inqtrix.harness.contracts.events import (
    ANSWER_DELTA_EVENT,
    PROGRESS_EVENT,
    STREAM_GAP_EVENT,
    STREAM_LIVE_EVENT,
    AnswerDeltaPayload,
    MessageRef,
)
from inqtrix.harness.progress import ProgressPublisher
from inqtrix.observability import metrics_defs
from inqtrix.runs import event_tail
from inqtrix.runs.event_tail import TailHub, TailKey, TailSubscription
from inqtrix.runs.live_channel import LocalLiveChannel, Wake, answer_sender, progress_field, progress_sender
from inqtrix.server.routers.events import _Feed, _pump_tail
from inqtrix.server.routers.runs import TERMINAL_EVENTS, live_marker
from tests.harness.progress_probe import Clock, loop_turns

KEY = TailKey("default", "run_tail")
TAIL_LOGGER = "inqtrix.runs.event_tail"
DEGRADED = "inqtrix.stream.degraded"


class _Log:
    """A run's stored rows, read the way a store reads them for the tail: after a cursor, up to a limit."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.reads = 0
        self.gate: asyncio.Event | None = None

    def append(self, count: int = 1, *, text: str = "Zeile") -> int:
        for _ in range(count):
            sequence = len(self.rows) + 1
            self.rows.append(
                {
                    "type": "inqtrix.progress.message",
                    "run_id": KEY.run_id,
                    "sequence": sequence,
                    "created_at": 0.0,
                    "data": {"message": f"{text} {sequence}"},
                }
            )
        return len(self.rows)

    async def read(self, tenant_id: str, run_id: str, after: int, limit: int) -> list[dict[str, Any]]:
        assert (tenant_id, run_id) == KEY
        self.reads += 1
        if self.gate is not None:
            await self.gate.wait()
        return [row for row in self.rows if row["sequence"] > after][:limit]


def _stream(hub: TailHub, log: _Log, *, after: int = 0) -> TailSubscription:
    """A stream that joined the tail, then read its replay after *after*, and delivered it."""
    viewer = hub.join(KEY, head=len(log.rows))
    replay = [row for row in log.rows if row["sequence"] > after]
    subscription = TailSubscription(KEY.run_id, after=after, replay=replay, terminal=False, viewer=viewer)
    for row in replay:
        subscription.link(row)
    return subscription


def _wake(log: _Log) -> Wake:
    return Wake(KEY.tenant_id, KEY.run_id, len(log.rows))


async def _until(holds: Callable[[], bool], what: str) -> None:
    """Yield to the loop until *holds* is true, for five seconds at most."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5.0
    while not holds():
        assert loop.time() < deadline, f"never happened: {what}"
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_fifty_viewers_of_a_run_cost_one_read_per_wake_and_no_thread(monkeypatch) -> None:
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    log = _Log()
    log.append(3)
    hub = TailHub(log.read, job_kind="Test run")
    threads = threading.active_count()
    try:
        viewers = [_stream(hub, log) for _ in range(50)]
        log.append()
        hub.wake(_wake(log))
        frames = await asyncio.wait_for(asyncio.gather(*(viewer.next_frame(5.0) for viewer in viewers)), 10.0)

        assert [frame["sequence"] for frame in frames] == [4] * 50
        assert [frame["prev_sequence"] for frame in frames] == [3] * 50
        assert log.reads == 1, "the tail read once per viewer instead of once per wake"
        assert threading.active_count() == threads, "a viewer of the tail took a thread"
    finally:
        await hub.aclose()


@pytest.mark.asyncio
async def test_a_lost_wake_is_read_at_the_fallback_poll(monkeypatch) -> None:
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 0.05)
    log = _Log()
    log.append(2)
    hub = TailHub(log.read, job_kind="Test run")
    try:
        viewer = _stream(hub, log)
        log.append()  # committed, but its wake never came

        frame = await viewer.next_frame(5.0)

        assert frame is not None and frame["sequence"] == 3
    finally:
        await hub.aclose()


@pytest.mark.asyncio
async def test_a_lost_wake_comes_at_the_two_second_poll_while_the_channel_hears_every_wake() -> None:
    log = _Log()
    log.append(2)
    hub = TailHub(log.read, job_kind="Test run")
    channel = LocalLiveChannel()
    hub.follow(channel, progress=channel)
    try:
        viewer = _stream(hub, log)
        loop = asyncio.get_running_loop()
        lost_at = loop.time()
        log.append()  # committed, but its wake never came

        frame = await viewer.next_frame(5.0)
        waited = loop.time() - lost_at

        assert frame is not None and frame["sequence"] == 3
        assert waited <= 2.25, f"a lost wake waited {waited:.2f} s, longer than the two-second poll"
        assert waited >= 1.5, f"the tail polled after {waited:.2f} s while its channel hears every wake"
    finally:
        await hub.aclose()


@pytest.mark.asyncio
async def test_a_wake_during_a_read_brings_exactly_one_more_read(monkeypatch) -> None:
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    log = _Log()
    hub = TailHub(log.read, job_kind="Test run")
    try:
        viewer = _stream(hub, log)
        log.gate = asyncio.Event()
        log.append()
        hub.wake(_wake(log))
        await _until(lambda: log.reads == 1, "the first read")
        log.append()
        for _ in range(3):
            hub.wake(_wake(log))
        log.gate.set()

        frames = [await viewer.next_frame(5.0), await viewer.next_frame(5.0)]

        assert [frame["sequence"] for frame in frames if frame is not None] == [1, 2]
        assert log.reads == 2, "three wakes during one read must bring one more read, not three and not none"
    finally:
        await hub.aclose()


@pytest.mark.asyncio
async def test_a_viewer_joining_a_watched_run_gets_every_row_once_across_replay_and_live(monkeypatch) -> None:
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    log = _Log()
    log.append(5)
    hub = TailHub(log.read, job_kind="Test run")
    try:
        first = _stream(hub, log)
        log.append(2)
        hub.wake(_wake(log))
        assert [(await first.next_frame(5.0))["sequence"] for _ in range(2)] == [6, 7]

        # The second stream joins, a row commits, and its replay (read after the join) already holds it.
        viewer = hub.join(KEY, head=len(log.rows))
        log.append()
        hub.wake(_wake(log))
        replay = list(log.rows)
        second = TailSubscription(KEY.run_id, after=0, replay=replay, terminal=False, viewer=viewer)
        delivered = [second.link(row) for row in replay]
        assert (await first.next_frame(5.0))["sequence"] == 8
        log.append()
        hub.wake(_wake(log))
        delivered.append(await second.next_frame(5.0))

        assert [frame["sequence"] for frame in delivered] == list(range(1, 10))
        assert [frame["prev_sequence"] for frame in delivered] == list(range(0, 9))
    finally:
        await hub.aclose()


@pytest.mark.asyncio
async def test_a_full_queue_ends_only_that_viewer_with_a_gap_frame(monkeypatch) -> None:
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    log = _Log()
    hub = TailHub(log.read, job_kind="Test run")
    try:
        reader = _stream(hub, log)
        stalled = _stream(hub, log)
        received: list[int] = []
        for _burst in range(3):
            log.append(500)
            hub.wake(_wake(log))
            for _ in range(500):
                received.append((await reader.next_frame(5.0))["sequence"])

        stalled_frames = []
        while (frame := await stalled.next_frame(0.5)) is not None:
            stalled_frames.append(frame)

        assert received == list(range(1, 1501)), "the reader that keeps up lost frames to the stalled one"
        assert not reader.ended
        assert [frame["sequence"] for frame in stalled_frames[:-1]] == list(range(1, 1001))
        assert stalled_frames[-1] == {
            "type": STREAM_GAP_EVENT,
            "run_id": KEY.run_id,
            "scope": "durable",
            "after": 1000,
        }
        assert stalled.ended
        assert hub.viewers(KEY.run_id) == 1
    finally:
        await hub.aclose()


@pytest.mark.asyncio
async def test_a_queue_over_its_byte_budget_ends_its_viewer_with_a_gap_frame(monkeypatch) -> None:
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    log = _Log()
    hub = TailHub(log.read, job_kind="Test run")
    try:
        stalled = _stream(hub, log)
        for count in range(1, 4):
            log.append(text="x" * 100_000)
            hub.wake(_wake(log))
            await _until(lambda: log.reads == count, f"read {count}")

        frames = []
        while (frame := await stalled.next_frame(0.5)) is not None:
            frames.append(frame)

        assert [frame.get("sequence") for frame in frames] == [1, 2, None]
        assert frames[-1]["type"] == STREAM_GAP_EVENT and frames[-1]["after"] == 2
    finally:
        await hub.aclose()


@pytest.mark.asyncio
async def test_the_last_viewer_leaving_stops_the_tail_and_a_stop_ends_every_stream() -> None:
    log = _Log()
    hub = TailHub(log.read, job_kind="Test run")
    first, second = _stream(hub, log), _stream(hub, log)
    first.close()
    assert hub.viewers(KEY.run_id) == 1
    second.close()
    assert hub.viewers(KEY.run_id) == 0
    await _until(
        lambda: not [task for task in asyncio.all_tasks() if task.get_name().startswith("inqtrix-event-tail")],
        "the poll of a run nobody watches any more stopped",
    )

    third = _stream(hub, log)
    await hub.aclose()

    assert await third.next_frame(1.0) is None
    assert third.ended
    with pytest.raises(RuntimeError):
        hub.join(KEY, head=0)


def _publisher(channel: LocalLiveChannel, clock: Clock) -> ProgressPublisher:
    """The publisher of a segment of the run, sending into its progress over *channel*; the test pumps it."""
    send = progress_sender(
        channel, tenant_id=KEY.tenant_id, run_id=KEY.run_id, ancestor_run_ids=(), segment_id="seg_1", attempt=1
    )
    return ProgressPublisher(send, clock=clock)


def _progress_frame(scope_id: str, seq: int) -> dict[str, Any]:
    """A frame of the run's progress, as a segment's publisher writes it."""
    return {
        "type": PROGRESS_EVENT,
        "run_id": KEY.run_id,
        "parent_run_id": None,
        "segment_id": "seg_1",
        "attempt": 1,
        "data": {"scope": "invocation", "scope_id": scope_id, "seq": seq, "done": seq},
    }


@pytest.mark.asyncio
async def test_a_reconnect_gets_the_newest_frame_of_each_open_scope_after_its_replay_and_the_live_marker(
    monkeypatch,
) -> None:
    """A scope that ended is not delivered: what the run's progress holds is open."""
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    channel, clock = LocalLiveChannel(), Clock()
    log = _Log()
    log.append(2)
    hub = TailHub(log.read, job_kind="Test run")
    hub.follow(channel, progress=channel)
    publisher = _publisher(channel, clock)
    with publisher.bind("invocation", "call_open") as still_open:
        with publisher.bind("invocation", "call_ended") as ended:
            ended.update(done=1)
            still_open.update(done=1)
            await publisher.pump()
        clock.now += 1.0
        still_open.update(done=3)
        await publisher.pump()

        # The stream reconnects: it joins, reads its replay, and sends the replay and the marker before its live frames.
        viewer = hub.join(KEY, head=len(log.rows))
        stream = TailSubscription(KEY.run_id, after=0, replay=list(log.rows), terminal=False, viewer=viewer)
        merged: asyncio.Queue[Any] = asyncio.Queue()
        pump = asyncio.create_task(
            _pump_tail(_Feed(f"run:{KEY.run_id}", last_types=TERMINAL_EVENTS), stream, live_marker(KEY.run_id), merged)
        )
        try:
            frames = []
            with contextlib.suppress(TimeoutError):
                while len(frames) < 4:
                    frames.append((await asyncio.wait_for(merged.get(), 2.0))[1])
            await loop_turns(20)
            late = []
            while not merged.empty():
                late.append(merged.get_nowait()[1])
        finally:
            pump.cancel()
            stream.close()
            await hub.aclose()

    assert [frame["type"] for frame in frames] == ["inqtrix.progress.message"] * 2 + [STREAM_LIVE_EVENT, PROGRESS_EVENT], (
        "the reconnect did not get the run's progress after its replay and the live marker"
    )
    assert (frames[3]["data"]["scope_id"], frames[3]["data"]["done"]) == ("call_open", 3)
    assert late == [], "the stream delivered a scope that had ended"


@pytest.mark.asyncio
async def test_progress_never_overflows_a_viewers_queue_and_keeps_the_newest_frame_of_each_field(monkeypatch) -> None:
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    channel = LocalLiveChannel()
    log = _Log()
    hub = TailHub(log.read, job_kind="Test run")
    hub.follow(channel, progress=channel)
    try:
        stalled = _stream(hub, log)
        last = 2 * event_tail.QUEUE_FRAME_LIMIT
        for seq in range(1, last + 1):
            await channel.write_progress(
                KEY.tenant_id,
                [KEY.run_id],
                {progress_field(KEY.run_id, "invocation", scope): _progress_frame(scope, seq) for scope in ("a", "b")},
            )
            await asyncio.sleep(0)  # the tail reads the run's progress while the viewer does not read
        await loop_turns(20)

        frames = []
        while (frame := await stalled.next_frame(0.2)) is not None:
            frames.append(frame)

        assert [(frame["data"]["scope_id"], frame["data"]["seq"]) for frame in frames] == [("a", last), ("b", last)]
        assert not stalled.ended, "progress drove the viewer into a gap"
        assert hub.viewers(KEY.run_id) == 1
    finally:
        await hub.aclose()


class _UnreadableProgress(LocalLiveChannel):
    """A channel whose progress cannot be read while :attr:`failing` holds, as over a Valkey out of reach."""

    def __init__(self) -> None:
        super().__init__()
        self.failing = True
        self.reads = 0

    async def read_progress(self, tenant_id: str, run_id: str) -> dict[str, dict[str, Any]]:
        self.reads += 1
        if self.failing:
            raise ConnectionError("Valkey cannot be reached")
        return await super().read_progress(tenant_id, run_id)


@pytest.mark.asyncio
async def test_progress_that_cannot_be_read_costs_one_warning_per_outage_and_the_stored_rows_flow_on(
    monkeypatch, caplog
) -> None:
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    channel = _UnreadableProgress()
    log = _Log()
    hub = TailHub(log.read, job_kind="Test run")
    hub.follow(channel, progress=channel)
    field = progress_field(KEY.run_id, "invocation", "a")
    try:
        with caplog.at_level(logging.INFO, logger=TAIL_LOGGER):
            stream = _stream(hub, log)
            await _until(lambda: channel.reads == 1, "the join read the run's progress")
            for seq in range(1, 4):
                await channel.write_progress(KEY.tenant_id, [KEY.run_id], {field: _progress_frame("a", seq)})
                await _until(lambda reads=seq + 1: channel.reads == reads, f"progress wake {seq} read the progress")
            log.append()
            hub.wake(_wake(log))
            during = await stream.next_frame(5.0)
            channel.failing = False
            await channel.write_progress(KEY.tenant_id, [KEY.run_id], {field: _progress_frame("a", 4)})
            after = await stream.next_frame(5.0)
    finally:
        await hub.aclose()

    assert during is not None and during["sequence"] == 1, "the stored rows stopped with the progress"
    assert after is not None and (after["type"], after["data"]["seq"]) == (PROGRESS_EVENT, 4)
    records = [record for record in caplog.records if record.name == TAIL_LOGGER]
    assert [(record.levelno, bool(record.exc_info)) for record in records] == [
        (logging.WARNING, False),
        (logging.INFO, False),
    ], "four failed reads of the progress did not cost one warning without a traceback, and the next read its info line"


class _Answers(LocalLiveChannel):
    """The channel of one process, counting the reads of the answer stream; while :attr:`failing` holds, as over a
    Valkey out of reach, those reads fail."""

    def __init__(self) -> None:
        super().__init__()
        self.answer_reads = 0
        self.failing = False
        self.gate: asyncio.Event | None = None

    async def read_answer(self, tenant_id: str, run_id: str, after: str | None = None) -> list[tuple[str, dict]]:
        self.answer_reads += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.failing:
            raise ConnectionError("Valkey cannot be reached")
        return await super().read_answer(tenant_id, run_id, after)


def _answer_hub(log: _Log, channel: LocalLiveChannel) -> TailHub:
    """The hub of a store whose tail follows *channel* for its wakes, the run's progress and its answer stream."""
    hub = TailHub(log.read, job_kind="Test run")
    hub.follow(channel, progress=channel, answers=channel)
    return hub


def _answer_sender(channel: LocalLiveChannel) -> Any:
    """How a segment of the run sends its answer over *channel*."""
    return answer_sender(channel, tenant_id=KEY.tenant_id, run_id=KEY.run_id, segment_id="seg_1", attempt=1)


def _delta(
    ordinal: int, *, after: int = 0, message: str = "msg_1", outcome: str | None = None, received_at: float | None = None
) -> AnswerDeltaPayload:
    """Frame *ordinal* of the first attempt of *message*, following the stored event *after*."""
    return AnswerDeltaPayload(
        message=MessageRef(message_id=message, attempt=1),
        ordinal=ordinal,
        offset=ordinal * 6,
        delta=f"Wort{ordinal} ",
        after_sequence=after,
        turn_outcome=outcome,
        received_at=time.time() if received_at is None else received_at,
    )


def _told(frame: dict[str, Any] | None) -> Any:
    """What a frame of a stream says, short: a row's sequence, an answer frame's message and ordinal, else its type."""
    if frame is None:
        return None
    if frame["type"] == ANSWER_DELTA_EVENT:
        return (frame["data"]["message"]["message_id"], frame["data"]["ordinal"])
    return frame.get("sequence", frame["type"])


def _live_gap(message: str, requested: int, earliest: int) -> dict[str, Any]:
    return {
        "type": STREAM_GAP_EVENT,
        "run_id": KEY.run_id,
        "scope": "live",
        "message": {"message_id": message, "attempt": 1},
        "requested_ordinal": requested,
        "earliest_ordinal": earliest,
    }


async def _drained(stream: TailSubscription, limit: int = 50) -> list[dict[str, Any]]:
    """Every frame *stream* delivers until none comes for half a second, at most *limit*."""
    frames = []
    while len(frames) < limit and (frame := await stream.next_frame(0.5)) is not None:
        frames.append(frame)
    return frames


@pytest.mark.asyncio
async def test_an_answer_frame_waits_for_its_durable_events(monkeypatch) -> None:
    """A frame goes out once the stored events up to its ``after_sequence`` reached its viewer. Where their wake got
    lost, the tail reads the run once more after the frame waited ``ANSWER_HOLD_SECONDS``; a frame whose events that
    read does not find either costs the viewer the live text of its attempt, never its stream."""
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    monkeypatch.setattr(event_tail, "ANSWER_HOLD_SECONDS", 0.2)
    channel, log = LocalLiveChannel(), _Log()
    log.append(2)
    hub = _answer_hub(log, channel)
    send = _answer_sender(channel)
    try:
        stream = _stream(hub, log)
        await loop_turns()
        finished = log.append()  # the tool's end is stored, but its wake got lost
        await send([_delta(0, after=finished)], True)
        followed = [await stream.next_frame(5.0), await stream.next_frame(5.0)]
        await send([_delta(0, after=finished + 5, message="msg_2")], True)  # its stored events never come
        lost = await stream.next_frame(5.0)
        log.append()
        hub.wake(_wake(log))
        later = await stream.next_frame(5.0)
    finally:
        await hub.aclose()

    assert [_told(frame) for frame in followed] == [finished, ("msg_1", 0)], "the frame overtook its stored event"
    assert lost == _live_gap("msg_2", 0, 0)
    assert _told(later) == finished + 1 and not stream.ended, "the live gap ended the stream"


@pytest.mark.asyncio
async def test_a_slow_viewer_gets_a_live_gap_and_keeps_its_stream(monkeypatch) -> None:
    """The answer frames a viewer holds have a bound of their own, apart from its queue's: a viewer that does not read
    past ``ANSWER_VIEWER_FRAMES`` gets what it holds and a live gap for that attempt alone, keeps its stream, and once
    it caught up gets the next attempt, while a viewer that reads gets every frame."""
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    monkeypatch.setattr(event_tail, "ANSWER_VIEWER_FRAMES", 4)
    monkeypatch.setattr(event_tail, "QUEUE_FRAME_LIMIT", 2)
    channel, log = LocalLiveChannel(), _Log()
    hub = _answer_hub(log, channel)
    send = _answer_sender(channel)
    try:
        reader, stalled = _stream(hub, log), _stream(hub, log)
        await loop_turns()
        received = []
        for ordinal in range(10):
            await send([_delta(ordinal)], ordinal == 0)
            received.append(await reader.next_frame(5.0))
        behind = await _drained(stalled)
        await send([_delta(0, message="msg_2")], True)
        received.append(await reader.next_frame(5.0))
        log.append()
        hub.wake(_wake(log))
        received.append(await reader.next_frame(5.0))
        caught_up = await _drained(stalled)
        watching = hub.viewers(KEY.run_id)
    finally:
        await hub.aclose()

    assert [_told(frame) for frame in received] == [("msg_1", n) for n in range(10)] + [("msg_2", 0), 1]
    assert [_told(frame) for frame in behind] == [("msg_1", n) for n in range(4)] + [STREAM_GAP_EVENT]
    assert behind[-1] == _live_gap("msg_1", 4, 4)
    assert [_told(frame) for frame in caught_up] == [("msg_2", 0), 1]
    assert not stalled.ended and watching == 2, "the overflow of answer frames ended the stream"


@pytest.mark.asyncio
async def test_a_viewer_that_joins_mid_attempt_gets_it_from_its_first_frame_or_a_live_gap(monkeypatch) -> None:
    """A viewer that joins while a message is being written gets the attempt from its first frame on, ahead of the
    frames that follow, each once, however long the attempt already is; an attempt whose first frames the run's answer
    stream no longer holds, as after a restart of the live channel, costs it the live text of that attempt."""
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    monkeypatch.setattr(event_tail, "ANSWER_VIEWER_FRAMES", 4)
    channel, log = LocalLiveChannel(), _Log()
    hub = _answer_hub(log, channel)
    send = _answer_sender(channel)
    try:
        first = _stream(hub, log)
        await loop_turns()
        for ordinal in range(6):
            await send([_delta(ordinal)], ordinal == 0)
            assert _told(await first.next_frame(5.0)) == ("msg_1", ordinal)
        joined = _stream(hub, log)
        await send([_delta(6, outcome="answer")], False)
        await loop_turns()  # the next frame comes live while the joined viewer still holds the attempt's six
        rejoined = await _drained(joined)
        await send([_delta(ordinal, message="msg_2") for ordinal in (2, 3)], True)  # its first frames are gone
        followed = await _drained(first)
        late = _stream(hub, log)
        cut = await _drained(late)
    finally:
        await hub.aclose()

    assert [_told(frame) for frame in rejoined] == [("msg_1", n) for n in range(7)]
    assert [_told(frame) for frame in followed] == [("msg_1", 6), STREAM_GAP_EVENT]
    assert followed[-1] == _live_gap("msg_2", 0, 2)
    assert cut == [followed[-1]] and not late.ended


class _TurnGraph:
    """A graph whose root's model writes *texts* in one step, part by part, as the messages stream carries them; with
    *dies* its stream stops after them for good, as the stream of a worker that died."""

    def __init__(self, model_run: str, texts: list[str], *, dies: bool) -> None:
        self._model_run, self._texts, self._dies = model_run, texts, dies

    def astream(self, graph_input: Any, **kwargs: Any) -> Any:
        from langchain_core.messages import AIMessage, AIMessageChunk

        metadata = {"langgraph_node": "model", "langgraph_step": 3, "langgraph_checkpoint_ns": "model:t1"}

        async def parts() -> Any:
            for text in self._texts:
                yield ("messages", (AIMessageChunk(content=text, id=self._model_run), metadata))
            if self._dies:
                await asyncio.Event().wait()
            yield ("updates", {"model": {"messages": [AIMessage(content="".join(self._texts), id=self._model_run)]}})

        return parts()


@pytest.mark.asyncio
async def test_a_turn_that_runs_again_after_a_takeover_reaches_its_viewer_from_its_first_frame(monkeypatch) -> None:
    """The worker that wrote the turn died, and the next one runs the segment again under the next claim attempt: the
    turn of the same step is a later attempt of its message, which a viewer that followed the first one gets from its
    first frame on, with no frame of it taken for one the viewer had and no live gap."""
    pytest.importorskip("langchain_core")
    from types import SimpleNamespace

    from inqtrix.harness.answer_stream import AnswerStreamWriter
    from inqtrix.harness.runtime.segment import stream_segment

    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    channel, log = LocalLiveChannel(), _Log()
    hub = _answer_hub(log, channel)
    segment_id = "seg_takeover_1"

    class _Outlet:
        """The host's side of the live answer of the segment's execution under claim attempt *claim*."""

        def __init__(self, claim: int) -> None:
            self._send = answer_sender(
                channel, tenant_id=KEY.tenant_id, run_id=KEY.run_id, segment_id=segment_id, attempt=claim
            )

        async def send(self, frames: Any, begins: bool) -> None:
            await self._send(frames, begins)

        async def durable_sequence(self) -> int:
            return 0

    async def unread(_update: Any) -> list[Any]:
        return []

    async def execution(claim: int, graph: _TurnGraph) -> None:
        writer = AnswerStreamWriter(_Outlet(claim), hold_back=lambda _text: 0, guard=lambda text: text, max_bytes=1)
        context = SimpleNamespace(
            answer=writer, execution=SimpleNamespace(run_id=KEY.run_id, segment_id=segment_id, attempt=claim)
        )
        await stream_segment(graph, None, config={}, context=context, observe=unread, durability="sync")

    try:
        stream = _stream(hub, log)
        await loop_turns()
        dying = asyncio.ensure_future(execution(1, _TurnGraph("lc_run--a", ["Der ", "erste ", "Versuch"], dies=True)))
        died = [await stream.next_frame(5.0) for _ in range(3)]
        dying.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await dying
        await execution(2, _TurnGraph("lc_run--b", ["Die ", "Antwort."], dies=False))
        took_over = await _drained(stream)
    finally:
        await hub.aclose()

    message = died[0]["data"]["message"]["message_id"]
    assert [_told(frame) for frame in died] == [(message, ordinal) for ordinal in range(3)]
    assert [_told(frame) for frame in took_over] == [(message, ordinal) for ordinal in range(len(took_over))]
    assert "".join(frame["data"]["delta"] for frame in took_over) == "Die Antwort."
    assert took_over[0]["data"]["message"]["attempt"] > died[0]["data"]["message"]["attempt"]


@pytest.mark.asyncio
async def test_one_answer_read_per_wake_and_process(monkeypatch) -> None:
    """Fifty viewers of a run cost one read of its answer stream when they join and one per answer wake, never one per
    viewer; the wakes that come during a read bring exactly one more."""
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    channel, log = _Answers(), _Log()
    hub = _answer_hub(log, channel)
    send = _answer_sender(channel)

    async def every_viewer() -> list[Any]:
        return await asyncio.wait_for(asyncio.gather(*(viewer.next_frame(5.0) for viewer in viewers)), 10.0)

    try:
        viewers = [_stream(hub, log) for _ in range(50)]
        await loop_turns()
        joined = channel.answer_reads
        await send([_delta(0)], True)
        first = await every_viewer()
        channel.gate = asyncio.Event()
        await send([_delta(1)], False)
        await _until(lambda: channel.answer_reads == joined + 2, "the read of the second bundle began")
        for ordinal in (2, 3):
            await send([_delta(ordinal)], False)  # their wakes come during that read
        channel.gate.set()
        later = [await every_viewer() for _ in range(3)]
    finally:
        await hub.aclose()

    assert joined == 1, "the joins read the answer stream once per viewer, not once for the run"
    assert [_told(frame) for frame in first] == [("msg_1", 0)] * 50
    assert [[_told(frame) for frame in frames] for frames in later] == [[("msg_1", n)] * 50 for n in (1, 2, 3)]
    assert channel.answer_reads == 4, "the tail read the answer stream per viewer or per wake, not once per wake"


@pytest.mark.asyncio
async def test_an_unreadable_channel_sends_degraded_once(monkeypatch, caplog) -> None:
    """While the answer stream cannot be read, each stream learns it once and goes on with the stored events; the
    outage costs one warning without a traceback, and the frames come again once a read works."""
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 0.05)
    channel, log = _Answers(), _Log()
    channel.failing = True
    hub = _answer_hub(log, channel)
    try:
        with caplog.at_level(logging.INFO, logger=TAIL_LOGGER):
            stream = _stream(hub, log)
            await _until(lambda: channel.answer_reads >= 3, "the poll read the unreadable answer stream again")
            log.append()
            hub.wake(_wake(log))
            during = await _drained(stream)
            channel.failing = False
            await _answer_sender(channel)([_delta(0)], True)
            after = await stream.next_frame(5.0)
    finally:
        await hub.aclose()

    assert during == [{"type": DEGRADED, "run_id": KEY.run_id, "reason": "live_channel_unavailable"}, during[-1]]
    assert _told(during[-1]) == 1, "the stored rows stopped with the answer stream"
    assert _told(after) == ("msg_1", 0)
    records = [record for record in caplog.records if record.name == TAIL_LOGGER]
    assert [(record.levelno, bool(record.exc_info)) for record in records] == [
        (logging.WARNING, False),
        (logging.INFO, False),
    ], "the failed reads of the answer stream did not cost one warning, and the next read its info line"


@pytest.mark.asyncio
async def test_the_forwarding_delay_is_measured(monkeypatch) -> None:
    """Each answer frame the API hands to its viewer counts how long it took from the writer to here."""
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    registry = CollectorRegistry()
    monkeypatch.setattr(metrics_defs, "_active", metrics_defs.build_call_metrics(registry))
    channel, log = LocalLiveChannel(), _Log()
    hub = _answer_hub(log, channel)
    try:
        stream = _stream(hub, log)
        await loop_turns()
        await _answer_sender(channel)([_delta(0, received_at=time.time() - 0.5)], True)
        frame = await stream.next_frame(5.0)
    finally:
        await hub.aclose()

    assert frame is not None and frame["data"]["received_at"] > 0
    assert registry.get_sample_value("inqtrix_answer_forwarding_delay_seconds_count") == 1
    assert 0.5 <= registry.get_sample_value("inqtrix_answer_forwarding_delay_seconds_sum") < 5.0
