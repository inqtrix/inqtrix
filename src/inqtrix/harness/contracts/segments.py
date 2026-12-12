"""What one run segment is bound to, and what its body leaves for the segment's end.

A dispatch binds every segment it starts (:class:`SegmentBinding`). The body fills the
binding's :class:`SegmentClosing`; the run service's outermost frame runs it once,
after the segment's terminal write, also when the body raised. A stop of the run sets
its :class:`CancelSignal`; the frame then stops the body through :class:`BodyStop`.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

#: How long the frame waits for the rest of a segment's end. The rest goes on after
#: that; the worker's drain and the API's shutdown wait for it.
FINALIZE_TIMEOUT_SECONDS = 10.0


class CancelSignal(threading.Event):
    """The one cancel entry of a run: set from any thread, heard on the process loop.

    The places that stop a run set it as they always set the run's cancel event. Its
    ``set`` also hands every watcher to the loop the watcher came from, once.
    """

    def __init__(self) -> None:
        super().__init__()
        self._watch_lock = threading.Lock()
        self._watchers: list[tuple[asyncio.AbstractEventLoop, Callable[[], None]]] = []

    def set(self) -> None:
        with self._watch_lock:
            super().set()
            watchers, self._watchers = self._watchers, []
        for loop, watcher in watchers:
            # A loop that has closed runs nothing any more; the stop has nothing left to reach.
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(watcher)

    def watch(self, watcher: Callable[[], None]) -> Callable[[], None]:
        """Call *watcher* on the running loop once the signal is set; returns what ends the watch."""
        loop = asyncio.get_running_loop()
        entry = (loop, watcher)
        with self._watch_lock:
            if not self.is_set():
                self._watchers.append(entry)
                return lambda: self._unwatch(entry)
        loop.call_soon(watcher)
        return lambda: None

    def _unwatch(self, entry: tuple[asyncio.AbstractEventLoop, Callable[[], None]]) -> None:
        with self._watch_lock:
            if entry in self._watchers:
                self._watchers.remove(entry)


class BodyStop:
    """Stops a segment's body on the process loop once its run's signal is set.

    The frame binds the body's task and calls the stop from the signal. A body that waits
    on the transition lane is not cancelled there: the lane's thread reads the signal
    itself, and the stop follows when the body leaves the lane.

    Attributes:
        requested: The stop cancelled the body; the frame ends the segment as stopped.
    """

    def __init__(self) -> None:
        self._body: asyncio.Task[Any] | None = None
        self._lanes = 0
        self._deferred = False
        self.requested = False

    def bind(self, body: asyncio.Task[Any]) -> None:
        """Make *body* the task this stop cancels."""
        self._body = body

    def __call__(self) -> None:
        body = self._body
        if body is None or body.done() or self.requested:
            return
        if self._lanes:
            self._deferred = True
            return
        self.requested = True
        body.cancel()

    @contextlib.contextmanager
    def on_legacy_lane(self) -> Iterator[None]:
        """Mark the body as waiting on the transition lane while the block runs."""
        self._lanes += 1
        try:
            yield
        finally:
            self._lanes -= 1
            if not self._lanes and self._deferred:
                self._deferred = False
                self()


@dataclass
class SegmentClosing:
    """What a body leaves for the end of its segment.

    Attributes:
        usage: The segment's live token usage; the frame books it against the quota,
            also when the body raised.
        open_calls: Ends the calls, and a progress line, a stopped body had started
            and not ended.
        outcome_record: Sends the run's outcome record for a stop, with its ``final``,
            before the frame's terminal write: the run's event log ends with that write.
        close_thread: Ends the body's thread once the run's terminal write has landed:
            the transcript first, where the segment has not archived one, then the
            checkpoint.
    """

    usage: Callable[[], Mapping[str, int]] | None = None
    open_calls: Callable[[], Awaitable[None]] | None = None
    outcome_record: Callable[[str], Awaitable[None]] | None = None
    close_thread: Callable[[], Awaitable[None]] | None = None


@dataclass(frozen=True)
class SegmentBinding:
    """What the dispatch and its claim say about one execution segment.

    Attributes:
        segment_id: The segment's stable id.
        attempt: The claim attempt of a durable run; the segment's count in the
            memory store.
        fence_attempt: The attempt a write must still hold; ``None`` where the
            run cannot be reclaimed.
        authority: The awaited authority probe of the segment. It checks the
            run also without an actor.
        note_loaded_skills: Hands the probe the skills earlier segments loaded,
            by revision; where another editor continues the run, it rechecks
            them for both subjects.
        closing: What the body leaves for the end of the segment.
        stop: Stops the segment's body when its run is cancelled.
    """

    segment_id: str
    attempt: int
    fence_attempt: int | None
    authority: Callable[[], Awaitable[None]] = field(repr=False, compare=False)
    note_loaded_skills: Callable[[Mapping[str, int]], None] = field(repr=False, compare=False)
    closing: SegmentClosing = field(default_factory=SegmentClosing, repr=False, compare=False)
    stop: BodyStop = field(default_factory=BodyStop, repr=False, compare=False)
