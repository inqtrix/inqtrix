"""One tail per process for the live events of runs, and one for those of indexing jobs: one read per wake, a queue per viewer.

A viewer of a run joins the tail of that run; its key is the tenant and the run, the tenant taken from the
read that checked the viewer's visibility. The tail reads the run's new rows once after each wake (a
commit announced them, ``runs/live_channel.py``) and on a fallback poll while the run has viewers, one
read at a time: a wake that comes during a read marks the tail, and exactly one more read follows. Each
read goes to every viewer's queue. A viewer whose queue overflows gets ``inqtrix.stream.gap`` of stored
events and ends alone; the others go on. A read that finds the rows after the tail's cursor gone (an in-memory ring
that rolled over between two reads) ends every viewer of that run with the same frame. Nothing here
takes a thread.

The poll waits for a wake two seconds while the live channel the hub follows hears every process, and
0.3 seconds while it does not; a change of the channel restarts every poll at the rate that holds then.

The indexing store keeps a hub of its own, keyed by tenant and job: where this module says run, that hub
reads a job. Each store mints its own ids (``run_`` and ``ix_``), so a wake finds a tail in one hub only.

A stream joins before it reads its replay, so whatever the tail reads after the join lands in its
queue, and the replay covers what came before. At the move from replay to live the viewer drops the
rows its replay already delivered, and a run's stream chains its frames (``prev_sequence``) on its own.

Beside the stored rows the tail has a second source, the transient frames the followed channel keeps of a
run (``runs/live_channel.py``, :class:`~inqtrix.runs.live_channel.ProgressChannel`): the newest frame of
each open scope. A progress wake passes the sequence check; the tail reads the run's progress once, one read
at a time like the rows, and each viewer takes of it only what it has not had, field by field. A joining
viewer gets the progress as it stands. Reads of the progress that fail cost one warning per outage and an
info line once a read works again; meanwhile the viewers get no progress, and the stored rows flow on. The
frames wait in a holding of the viewer's own, outside the limits of its queue, where a newer frame of a
field takes the place of the older one and the end of a scope removes its frame: a viewer that falls behind
keeps the newest state of each scope and never gets a gap frame from progress. A stream takes the frames of
its queue first, so its progress comes after its replay, after the live marker, and after the rows already
read. An indexing job keeps no progress: the hub of indexing jobs follows the same channel without it and
reads none.

The third source is the run's answer stream (:class:`~inqtrix.runs.live_channel.AnswerChannel`): the frames
of the newest attempt of the message the model writes, in order. The tail keeps the id of the last entry it
read and reads after it once per answer wake, one read at a time, never per viewer; its poll reads the stream
too while a message is open or the stream could not be read. It keeps the frames of the newest attempt, and a
viewer that joins gets them first, from the attempt's first frame on, apart from any limit. Each viewer holds
the answer frames that come live in a holding of its own, at most :data:`ANSWER_VIEWER_FRAMES`, apart from its
queue. A frame goes out only once the stored events it follows (its ``after_sequence``) reached the viewer,
ahead of the rows that wait; one that waits :data:`ANSWER_HOLD_SECONDS` makes the tail read the run once more.
Three things stop the live text of an attempt for one viewer, and each costs it a live gap frame (``scope``
``live``), never its stream: a frame that still waits after that read, a live frame beyond the holding's
limit, and an attempt whose first frames the stream no longer held (a live channel that restarted or trimmed
it). A read of the answer stream that fails tells each viewer once that its stream goes on without live text
(``inqtrix.stream.degraded``), and costs one warning per outage.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from inqtrix import aio
from inqtrix.harness.contracts.events import (
    STREAM_DEGRADED_EVENT,
    STREAM_GAP_EVENT,
    MessageRef,
    StreamDegradedPayload,
    StreamGapPayload,
)
from inqtrix.observability.metrics_defs import active_metrics
from inqtrix.runs.live_channel import AnswerChannel, LiveChannel, ProgressChannel, Wake
from inqtrix.runs.shared import EVENT_PAGE_LIMIT, FrameChain

log = logging.getLogger(__name__)

FALLBACK_POLL_SECONDS = 2.0
"""How long the tail of a watched run waits for a wake before it reads the run anyway. Every commit wakes
the tails of its runs in each process with viewers, over the live channel, so this poll only catches a
wake that got lost on its way."""

UNHEARD_POLL_SECONDS = 0.3
"""How often the tail of a watched run reads it while the live channel the hub follows does not hear the
other processes: their commits wake nobody here then, and the poll alone carries the stream, as often as
each viewer's own poll did before there was a tail."""

QUEUE_FRAME_LIMIT = 1024
"""The most frames a viewer's queue holds; a read that would exceed it ends that viewer with a gap frame."""

QUEUE_BYTE_LIMIT = 256 * 1024
"""The most bytes of frames a viewer's queue holds; a read that would exceed it ends that viewer with a gap frame."""

ANSWER_VIEWER_FRAMES = 256
"""The most answer frames that came live a viewer holds, apart from the limits of its queue: a frame beyond them stops
the live text of its attempt for that viewer, with a live gap frame, never its stream. The frames an attempt held before
the viewer followed it live count against no limit."""

ANSWER_HOLD_SECONDS = 2.0
"""How long an answer frame waits for the stored events it follows to reach its viewer before the tail reads the run
once more; a frame that read does not free stops the live text of its attempt for that viewer."""

TailRead = Callable[[str, str, int, int], Awaitable[list[dict[str, Any]]]]
"""Reads a run's stored rows in sequence order: tenant, run, after which sequence, at most how many.
Raises :class:`TailOverrun` when the rows right after that sequence are gone."""

_GAP = object()
_STOPPED = object()
_PROGRESS = object()
"""The word in a viewer's queue that its holding has progress frames: at most one waits there."""
_ANSWER = object()
"""The word in a viewer's queue that answer frames wait in its holding: at most one waits there."""
_REREAD = object()
"""The word in a viewer's queue that the read of the run it asked for has run."""
_DEGRADED = object()
"""The word in a viewer's queue that the run's answer stream cannot be read: it comes once."""


class TailOverrun(Exception):
    """The rows right after a tail's cursor are gone: its viewers get the gap frame instead of a silent skip."""


class _LiveGap(NamedTuple):
    """Where the live text of an attempt stops for one viewer, held in its place among the answer frames."""

    message: Mapping[str, Any]
    requested: int
    earliest: int


def _attempt_of(item: Mapping[str, Any] | _LiveGap) -> tuple[Any, Any]:
    """The message and the attempt an answer frame, or a live gap, belongs to."""
    message = item.message if isinstance(item, _LiveGap) else item["data"]["message"]
    return message["message_id"], message["attempt"]


def _forwarded(frame: Mapping[str, Any]) -> None:
    """Count how long a live answer frame took from its writer to its viewer."""
    metrics = active_metrics()
    if metrics is not None:
        metrics.observe_answer_forwarding(time.time() - frame["data"]["received_at"])


def ends_stream(frame: Mapping[str, Any]) -> bool:
    """Whether *frame* is the last of its stream: the gap of stored events, after which its reader resumes with
    ``after``. A live gap ends nothing."""
    return frame.get("type") == STREAM_GAP_EVENT and frame.get("scope") == "durable"


def ring_rows_after(ring: Iterable[dict[str, Any]], after: int, limit: int) -> list[dict[str, Any]]:
    """The rows of an in-memory ring after *after*, at most *limit*: the tail read of a memory store.

    Raises:
        TailOverrun: The ring rolled over the row after *after* before the tail read it.
    """
    rows = [row for row in ring if row["sequence"] > after]
    if rows and rows[0]["sequence"] > after + 1:
        raise TailOverrun(after)
    return rows[:limit]


class TailKey(NamedTuple):
    """Whose rows a tail reads: the tenant from the viewer's checked visibility, and the run."""

    tenant_id: str
    run_id: str


@dataclass(eq=False)
class _Tail:
    """The tail of one run: where its reads stand, who watches, whether a read runs."""

    key: TailKey
    loop: asyncio.AbstractEventLoop
    cursor: int
    viewers: set["TailViewer"] = field(default_factory=set)
    reading: bool = False
    dirty: bool = False
    rereaders: set["TailViewer"] = field(default_factory=set)
    """The viewers that asked for the read that runs, or the next one, and learn when it ran."""
    reading_progress: bool = False
    progress_dirty: bool = False
    reading_answer: bool = False
    answer_dirty: bool = False
    answer_read: bool = False
    """A read of the answer stream worked: the frames of later reads came live."""
    answer_after: str | None = None
    """The entry of the run's answer stream the tail read last."""
    answer: list[dict[str, Any]] = field(default_factory=list)
    """The frames of the newest attempt the tail read, in order."""
    answer_failing: bool = False
    closed: bool = False
    failures: int = 0
    poller: asyncio.Task[None] | None = None


def _progress_mark(frame: Mapping[str, Any]) -> tuple[Any, Any, Any]:
    """Which frame of its field *frame* is: its segment, its attempt and its number there."""
    return frame.get("segment_id"), frame.get("attempt"), (frame.get("data") or {}).get("seq")


class TailViewer:
    """One viewer's place at the tail of a run: its queue, how much the queue holds, its progress and its answer."""

    def __init__(self, hub: "TailHub", tail: _Tail) -> None:
        self._hub = hub
        self._tail = tail
        self.queue: asyncio.Queue[Any] = asyncio.Queue()
        self._frames = 0
        self._bytes = 0
        self._held: dict[str, dict[str, Any]] = {}
        """The progress frames waiting for this viewer, the newest of each field."""
        self._had: dict[str, tuple[Any, Any, Any]] = {}
        """The last progress frame this viewer got or holds, by field; a field whose scope ended is gone."""
        self._told = False
        """Whether the word that frames are held waits in the queue."""
        self._backlog: deque[dict[str, Any] | _LiveGap] = deque()
        """The answer frames an attempt held before this viewer followed it live; they go out first."""
        self._answers: deque[dict[str, Any] | _LiveGap] = deque()
        """The answer frames that came live since, at most :data:`ANSWER_VIEWER_FRAMES`, and the live gaps among them."""
        self._attempt: tuple[Any, Any] | None = None
        """The attempt of a message this viewer follows, whose frame :attr:`_next` it gets next."""
        self._next = 0
        self._lost = False
        """The live text of :attr:`_attempt` stopped for this viewer: none of its frames follow."""
        self._answer_told = False
        """Whether the word that answer frames are held waits in the queue."""
        self._waiting_since: float | None = None
        """Since when the first answer frame held waits for the stored events it follows."""
        self._reread: str | None = None
        """``asked`` while the read that frame asked for runs, ``done`` once it ran."""
        self._degraded = False

    def offer(self, rows: list[tuple[dict[str, Any], int]]) -> bool:
        """Queue *rows* with their sizes; ``False``, with the gap frame queued instead, when they would overflow."""
        frames = self._frames + len(rows)
        size = self._bytes + sum(length for _row, length in rows)
        if frames > QUEUE_FRAME_LIMIT or size > QUEUE_BYTE_LIMIT:
            self.queue.put_nowait(_GAP)
            return False
        for item in rows:
            self.queue.put_nowait(item)
        self._frames, self._bytes = frames, size
        return True

    def taken(self, length: int) -> None:
        """One row of *length* bytes left the queue."""
        self._frames -= 1
        self._bytes -= length

    def offer_progress(self, progress: Mapping[str, dict[str, Any]]) -> None:
        """Hold the frames of *progress*, a run's progress as it stands, that this viewer has not had yet.

        A newer frame of a field takes the place of the one held; a field no longer there has ended, and its
        held frame goes. The holding is outside the limits of the queue: only one word waits there.
        """
        for ended in [key for key in self._had if key not in progress]:
            del self._had[ended]
            self._held.pop(ended, None)
        for key, frame in progress.items():
            mark = _progress_mark(frame)
            if self._had.get(key) != mark:
                self._had[key] = mark
                self._held[key] = frame
        if self._held and not self._told:
            self._told = True
            self.queue.put_nowait(_PROGRESS)

    def take_progress(self) -> dict[str, Any] | None:
        """The oldest held progress frame, or ``None`` when none is held."""
        if not self._held:
            return None
        return self._held.pop(next(iter(self._held)))

    def word_taken(self) -> None:
        """The word that progress frames are held left the queue; the next frame held puts it there again."""
        self._told = False

    def offer_answer(self, frames: Iterable[dict[str, Any]], *, backlog: bool) -> None:
        """Hold *frames*, answer frames of the run in order, as far as this viewer may still get them.

        A frame of another attempt starts that attempt anew, and a frame this viewer had goes. A frame after a hole
        (the frames before it never reached the tail) and a live frame beyond :data:`ANSWER_VIEWER_FRAMES` stop the
        attempt's live text for this viewer: a live gap follows the frames it holds, and nothing more of the attempt.
        With *backlog* the frames came before this viewer followed the attempt live, and no limit counts them.
        """
        held = self._backlog if backlog else self._answers
        for frame in frames:
            data = frame["data"]
            attempt, ordinal = _attempt_of(frame), data["ordinal"]
            if attempt != self._attempt:
                self._attempt, self._next, self._lost = attempt, 0, False
            if self._lost or ordinal < self._next:
                continue
            if ordinal > self._next or (not backlog and len(self._answers) >= ANSWER_VIEWER_FRAMES):
                held.append(_LiveGap(data["message"], self._next, ordinal))
                self._lost = True
                continue
            held.append(frame)
            self._next = ordinal + 1
        if (self._backlog or self._answers) and not self._answer_told:
            self._answer_told = True
            self.queue.put_nowait(_ANSWER)

    def next_answer(self, delivered: int, now: float) -> dict[str, Any] | _LiveGap | None:
        """The answer frame, or live gap, this viewer gets next, now that the stored events up to *delivered* reached it.

        ``None`` while none is held, or while the first one held waits for the stored events it follows (its
        ``after_sequence``). Once it waited :data:`ANSWER_HOLD_SECONDS`, the tail reads the run once more; where that
        read does not free it, the frame and the rest of its attempt go, and a live gap takes their place.
        """
        held = self._backlog or self._answers
        if not held:
            return None
        first = held[0]
        if isinstance(first, _LiveGap) or first["data"]["after_sequence"] <= delivered:
            held.popleft()
            self._waiting_since = self._reread = None
            if held is self._answers and not isinstance(first, _LiveGap):
                _forwarded(first)
            return first
        if self._reread == "done":
            attempt = _attempt_of(first)
            for frames in (self._backlog, self._answers):
                kept = [item for item in frames if _attempt_of(item) != attempt]
                frames.clear()
                frames.extend(kept)
            self._lost = self._lost or attempt == self._attempt
            self._waiting_since = self._reread = None
            ordinal = first["data"]["ordinal"]
            return _LiveGap(first["data"]["message"], ordinal, ordinal)
        if self._waiting_since is None:
            self._waiting_since = now
        if self._reread is None and now >= self._waiting_since + ANSWER_HOLD_SECONDS:
            self._reread = "asked"
            self._hub._reread(self)
        return None

    def hold_ends(self) -> float | None:
        """When the answer frame that waits has waited long enough for the tail to read the run once more."""
        if self._waiting_since is None or self._reread is not None:
            return None
        return self._waiting_since + ANSWER_HOLD_SECONDS

    def reread_done(self) -> None:
        """The read of the run this viewer asked for has run."""
        if self._reread == "asked":
            self._reread = "done"

    def answer_word_taken(self) -> None:
        """The word that answer frames are held left the queue; the next frame held puts it there again."""
        self._answer_told = False

    def degrade(self) -> None:
        """The run's answer stream cannot be read: this viewer learns it once."""
        if not self._degraded:
            self._degraded = True
            self.queue.put_nowait(_DEGRADED)

    def stop(self) -> None:
        """The tail stopped: whoever waits on the queue learns that nothing follows."""
        self.queue.put_nowait(_STOPPED)

    def leave(self) -> None:
        """Leave the tail of the run; callable from any thread."""
        aio.call_on(self._tail.loop, self._hub._leave, self)


class TailHub:
    """The tails of the runs this process's viewers watch, read through one read callable.

    Args:
        read: Reads a run's stored rows after a sequence.
        job_kind: The label the viewer histogram counts the joins under.
    """

    def __init__(self, read: TailRead, *, job_kind: str) -> None:
        self._read_rows = read
        self._job_kind = job_kind
        self._tails: dict[TailKey, _Tail] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._closed = False
        self._channel_hears = True
        self._progress: ProgressChannel | None = None
        self._progress_outage = False
        """Whether the reads of the progress fail: the outage's one warning came, the next read that works ends it."""
        self._answers: AnswerChannel | None = None
        self._answer_outage = False
        """Whether the reads of the answer streams fail, as :attr:`_progress_outage` says of the progress."""

    def follow(
        self, channel: LiveChannel, *, progress: ProgressChannel | None, answers: AnswerChannel | None = None
    ) -> None:
        """Take the wakes of *channel*, poll at the unheard rate while it does not hear the other processes,
        and read the transient frames of a run from *progress* and the run's answer stream from *answers*.

        A hub that follows no channel is woken by its own store, or by nobody, and polls at the fallback
        rate. A hub that follows without them (``None``), the one of indexing jobs, gives no transient
        frames and reads none.
        """
        self._progress = progress
        self._answers = answers
        channel.listen(self.wake)
        channel.watch(self._hearing_changed)

    @property
    def poll_seconds(self) -> float:
        """How long the tail of a watched run waits for a wake before it reads the run anyway."""
        return FALLBACK_POLL_SECONDS if self._channel_hears else UNHEARD_POLL_SECONDS

    def join(self, key: TailKey, *, head: int) -> TailViewer:
        """Join the tail of *key* on the running loop.

        Args:
            head: The run's last sequence as the read that checked the viewer saw it; a new tail reads
                after it. The viewer's replay, read after this join, covers it.

        Raises:
            RuntimeError: The hub stopped, or no loop runs here.
        """
        if self._closed:
            raise RuntimeError("the event tail of this store has stopped")
        tail = self._tails.get(key)
        fresh = tail is None
        if tail is None:
            loop = asyncio.get_running_loop()
            tail = self._tails[key] = _Tail(key=key, loop=loop, cursor=head)
            tail.poller = self._start(tail, self._poll(tail))
        viewer = TailViewer(self, tail)
        tail.viewers.add(viewer)
        metrics = active_metrics()
        if metrics is not None:
            metrics.observe_stream_viewers(job_kind=self._job_kind, concurrent=len(tail.viewers))
        # The new viewer has had no progress yet: the next read hands it the progress as it stands.
        self._read_progress_soon(tail)
        if fresh:
            # The tail's first read of the answer stream hands each viewer the newest attempt from its start.
            self._read_answer_soon(tail)
        else:
            viewer.offer_answer(tail.answer, backlog=True)
            if tail.answer_failing:
                viewer.degrade()
        return viewer

    def wake(self, wake: Wake) -> None:
        """The run of *wake* has new rows, new progress or a new answer bundle: its tail reads them soon. Callable from
        any thread."""
        tail = self._tails.get(TailKey(wake.tenant_id, wake.run_id))
        if tail is None or tail.loop.is_closed():
            return
        if wake.kind == "progress":
            tail.loop.call_soon_threadsafe(self._read_progress_soon, tail)
        elif wake.kind == "answer":
            tail.loop.call_soon_threadsafe(self._read_answer_soon, tail)
        else:
            tail.loop.call_soon_threadsafe(self._woken, tail, wake.sequence)

    def viewers(self, run_id: str) -> int:
        """How many viewers watch *run_id*."""
        return sum(len(tail.viewers) for key, tail in list(self._tails.items()) if key.run_id == run_id)

    async def aclose(self) -> None:
        """Stop every tail and end every viewer's stream; a join after this is refused."""
        self._closed = True
        tails = list(self._tails.values())
        self._tails.clear()
        for tail in tails:
            tail.closed = True
            for viewer in list(tail.viewers):
                aio.call_on(tail.loop, viewer.stop)
            tail.viewers.clear()
        loop = asyncio.get_running_loop()
        own = {task for task in self._tasks if task.get_loop() is loop}
        for task in own:
            task.cancel()
        if own:
            await asyncio.wait(own)

    def _start(self, tail: _Tail, work: Any) -> asyncio.Task[None]:
        task = tail.loop.create_task(work, name=f"inqtrix-event-tail-{tail.key.run_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _woken(self, tail: _Tail, sequence: int) -> None:
        if not tail.closed and sequence > tail.cursor:
            self._read_soon(tail)

    def _hearing_changed(self, hears: bool) -> None:
        """The followed channel began or stopped hearing the other processes: every poll starts over at once."""
        if hears == self._channel_hears:
            return
        self._channel_hears = hears
        for tail in list(self._tails.values()):
            aio.call_on(tail.loop, self._repoll, tail)

    def _repoll(self, tail: _Tail) -> None:
        if tail.closed:
            return
        if tail.poller is not None:
            tail.poller.cancel()
        tail.poller = self._start(tail, self._poll(tail))

    def _read_soon(self, tail: _Tail) -> None:
        """One read at a time: a wake during a read marks the tail for exactly one more."""
        if tail.reading:
            tail.dirty = True
            return
        tail.reading = True
        self._start(tail, self._read(tail))

    def _read_progress_soon(self, tail: _Tail) -> None:
        """One read of the run's progress at a time, as for its rows; none without a channel that keeps progress."""
        if tail.closed or self._progress is None:
            return
        if tail.reading_progress:
            tail.progress_dirty = True
            return
        tail.reading_progress = True
        self._start(tail, self._read_progress(tail, self._progress))

    async def _read_progress(self, tail: _Tail, channel: ProgressChannel) -> None:
        try:
            while not tail.closed:
                tail.progress_dirty = False
                try:
                    progress = await channel.read_progress(tail.key.tenant_id, tail.key.run_id)
                except Exception as error:  # noqa: BLE001 - progress passes; the next progress wake reads again
                    if not self._progress_outage:
                        self._progress_outage = True
                        log.warning(
                            "Reading the progress of %s %s for its viewers failed (error_type=%s); until a read"
                            " works again, viewers get no progress, and their stored events go on.",
                            self._job_kind,
                            tail.key.run_id,
                            type(error).__name__,
                        )
                    return
                if self._progress_outage:
                    self._progress_outage = False
                    log.info(
                        "Reading the progress of %s %s for its viewers works again.", self._job_kind, tail.key.run_id
                    )
                if not tail.closed:
                    for viewer in list(tail.viewers):
                        viewer.offer_progress(progress)
                if not tail.progress_dirty:
                    return
        finally:
            tail.reading_progress = False

    def _read_answer_soon(self, tail: _Tail) -> None:
        """One read of the run's answer stream at a time, as for its rows; none without a channel that keeps answers."""
        if tail.closed or self._answers is None:
            return
        if tail.reading_answer:
            tail.answer_dirty = True
            return
        tail.reading_answer = True
        self._start(tail, self._read_answer(tail, self._answers))

    async def _read_answer(self, tail: _Tail, channel: AnswerChannel) -> None:
        try:
            while not tail.closed:
                tail.answer_dirty = False
                backlog = not tail.answer_read
                try:
                    entries = await channel.read_answer(tail.key.tenant_id, tail.key.run_id, tail.answer_after)
                except Exception as error:  # noqa: BLE001 - the live text passes; the next answer wake or poll reads again
                    tail.answer_failing = True
                    if not self._answer_outage:
                        self._answer_outage = True
                        log.warning(
                            "Reading the answer stream of %s %s for its viewers failed (error_type=%s); until a read"
                            " works again, viewers get no live answer text, and their stored events go on.",
                            self._job_kind,
                            tail.key.run_id,
                            type(error).__name__,
                        )
                    for viewer in list(tail.viewers):
                        viewer.degrade()
                    return
                tail.answer_failing, tail.answer_read = False, True
                if self._answer_outage:
                    self._answer_outage = False
                    log.info(
                        "Reading the answer stream of %s %s for its viewers works again.",
                        self._job_kind,
                        tail.key.run_id,
                    )
                frames = []
                for entry_id, frame in entries:
                    tail.answer_after = entry_id
                    if not tail.answer or _attempt_of(frame) != _attempt_of(tail.answer[-1]):
                        tail.answer = []
                    tail.answer.append(frame)
                    frames.append(frame)
                if frames and not tail.closed:
                    for viewer in list(tail.viewers):
                        viewer.offer_answer(frames, backlog=backlog)
                if not tail.answer_dirty:
                    return
        finally:
            tail.reading_answer = False

    async def _poll(self, tail: _Tail) -> None:
        while True:
            await asyncio.sleep(self.poll_seconds)
            if not tail.reading:
                self._read_soon(tail)
            # A message still being written, or a stream that could not be read: a lost wake waits no longer.
            open_message = bool(tail.answer) and tail.answer[-1]["data"].get("turn_outcome") is None
            if not tail.reading_answer and (open_message or tail.answer_failing):
                self._read_answer_soon(tail)

    def _reread(self, viewer: TailViewer) -> None:
        """Read the run once more for *viewer*, whose answer frame waits for the stored events it follows; once a read
        that began after this ran, its queue says so."""
        tail = viewer._tail
        tail.rereaders.add(viewer)
        self._read_soon(tail)

    async def _read(self, tail: _Tail) -> None:
        try:
            while not tail.closed:
                tail.dirty = False
                try:
                    rows = await self._read_rows(tail.key.tenant_id, tail.key.run_id, tail.cursor, EVENT_PAGE_LIMIT)
                except TailOverrun:
                    self._overrun(tail)
                    return
                except Exception:  # noqa: BLE001 - the next wake or poll reads again
                    tail.failures += 1
                    log.warning(
                        "Reading the new events of %s %s for its viewers failed (attempt %d); the next poll"
                        " retries.",
                        self._job_kind,
                        tail.key.run_id,
                        tail.failures,
                        exc_info=tail.failures == 1,
                    )
                    return
                tail.failures = 0
                if rows and not tail.closed:
                    tail.cursor = rows[-1]["sequence"]
                    self._hand_out(tail, rows)
                if not tail.dirty and len(rows) < EVENT_PAGE_LIMIT:
                    return
        finally:
            tail.reading = False
            # A viewer that asked for this read learns that it ran, after the rows it handed out.
            for viewer in tail.rereaders:
                viewer.queue.put_nowait(_REREAD)
            tail.rereaders.clear()

    def _hand_out(self, tail: _Tail, rows: list[dict[str, Any]]) -> None:
        sized = [(row, len(json.dumps(row, ensure_ascii=False, default=str))) for row in rows]
        for viewer in list(tail.viewers):
            if not viewer.offer(sized):
                tail.viewers.discard(viewer)
        if not tail.viewers:
            self._drop(tail)

    def _overrun(self, tail: _Tail) -> None:
        """The rows after the tail's cursor are gone: every viewer ends with the gap frame and reconnects."""
        for viewer in list(tail.viewers):
            viewer.queue.put_nowait(_GAP)
        tail.viewers.clear()
        self._drop(tail)

    def _leave(self, viewer: TailViewer) -> None:
        tail = viewer._tail
        tail.viewers.discard(viewer)
        tail.rereaders.discard(viewer)
        if not tail.viewers:
            self._drop(tail)

    def _drop(self, tail: _Tail) -> None:
        """Forget the tail of a run nobody watches any more; its poll stops, a read in flight ends unused."""
        if self._tails.get(tail.key) is tail:
            del self._tails[tail.key]
        tail.closed = True
        if tail.poller is not None:
            tail.poller.cancel()


class TailSubscription:
    """What a reader of a run's or a job's events gets: the stored replay, then the live frames of its viewer.

    A run's frames carry ``prev_sequence``, one chain for the whole delivery: the replay's frames through
    :meth:`link`, the live ones from :meth:`next_frame` (see :class:`~inqtrix.runs.shared.FrameChain`). A
    job's stream has no reader of that chain, so its frames are the stored rows as they are
    (``chained=False``).

    Attributes:
        stream_id: The run or the job whose events these are; the gap frame names it under *id_field*.
        replay: The stored events after the reader's cursor.
        terminal: The run had ended when the replay was read, and no page is left unread; for a job, its
            stream had sent its last event.
        has_more: The one-shot read stopped at its limit; never set together with ``terminal``.
    """

    def __init__(
        self,
        stream_id: str,
        *,
        after: int,
        replay: list[dict[str, Any]],
        terminal: bool,
        has_more: bool = False,
        viewer: TailViewer | None = None,
        id_field: str = "run_id",
        chained: bool = True,
    ) -> None:
        self.stream_id = stream_id
        self.replay = replay
        self.terminal = terminal
        self.has_more = has_more
        self._id_field = id_field
        self._chain = FrameChain(after) if chained else None
        self._last = after
        self._viewer = viewer
        self._ended = viewer is None

    @property
    def ended(self) -> bool:
        """No live frame follows: the read has no viewer, it got its gap of stored events, or the tail stopped."""
        return self._ended

    def link(self, event: dict[str, Any]) -> dict[str, Any]:
        """*event* as this delivery hands it out: with its ``prev_sequence`` when the delivery chains its frames."""
        self._last = event["sequence"]
        return event if self._chain is None else self._chain.link(event)

    async def next_frame(self, timeout: float | None) -> dict[str, Any] | None:
        """The next live frame, as :meth:`link` hands it out; ``None`` when none came within *timeout*, or at the end.

        A row the replay already delivered is dropped here. The gap of stored events is the last frame. An
        answer frame goes out once the stored events it follows were delivered, ahead of the rows that wait
        (:meth:`TailViewer.next_answer`), and a live gap in its place where it cannot follow. A progress frame
        comes once the queue is empty, as the run's progress gave it. Neither carries a sequence, nor is it
        chained. With *timeout* ``None`` the wait has no limit.
        """
        viewer = self._viewer
        if viewer is None or self._ended:
            return None
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        while True:
            answer = viewer.next_answer(self._last, loop.time())
            if isinstance(answer, _LiveGap):
                return self._gap(
                    StreamGapPayload(
                        scope="live",
                        message=MessageRef.model_validate(answer.message),
                        requested_ordinal=answer.requested,
                        earliest_ordinal=answer.earliest,
                    )
                )
            if answer is not None:
                return answer
            if viewer.queue.empty() and (progress := viewer.take_progress()) is not None:
                return progress
            # A frame that waits for its stored events wakes this wait when it has waited long enough.
            hold = viewer.hold_ends()
            wake_at = deadline if hold is None else hold if deadline is None else min(deadline, hold)
            try:
                async with asyncio.timeout_at(wake_at):
                    item = await viewer.queue.get()
            except TimeoutError:
                if deadline is not None and loop.time() >= deadline:
                    return None
                continue
            if item is _PROGRESS:
                viewer.word_taken()
                continue
            if item is _ANSWER:
                viewer.answer_word_taken()
                continue
            if item is _REREAD:
                viewer.reread_done()
                continue
            if item is _DEGRADED:
                degraded = StreamDegradedPayload(reason="live_channel_unavailable")
                return {"type": STREAM_DEGRADED_EVENT, self._id_field: self.stream_id, **degraded.model_dump()}
            if item is _STOPPED:
                self._ended = True
                return None
            if item is _GAP:
                self._ended = True
                return self._gap(StreamGapPayload(scope="durable", after=self._last))
            row, length = item
            viewer.taken(length)
            if row["sequence"] > self._last:
                return self.link(row)

    def _gap(self, gap: StreamGapPayload) -> dict[str, Any]:
        """The gap frame *gap* describes, naming this delivery's run or job."""
        return {"type": STREAM_GAP_EVENT, self._id_field: self.stream_id, **gap.model_dump(mode="json", exclude_none=True)}

    def close(self) -> None:
        """Leave the tail; idempotent, callable from any thread."""
        viewer, self._viewer = self._viewer, None
        self._ended = True
        if viewer is not None:
            viewer.leave()
