"""The answer of a segment while the model writes it: its text in bundles, through the run's reader guard, in order.

One :class:`AnswerStreamWriter` serves one segment. The stream of the segment's graph begins a message for each
model run of a turn that writes text (:class:`~inqtrix.harness.contracts.events.MessageRef`), hands it the text as
it arrives and ends the turn with how it ended. The writer sends each bundle as frames
(:class:`~inqtrix.harness.contracts.events.AnswerDeltaPayload`) through the host's outlet; a bundle goes out once
it reaches :data:`ANSWER_BUNDLE_BYTES`, else once its first part waited :data:`ANSWER_BUNDLE_SECONDS`.

The end of a text that may still become a citation label or an identifier of the run waits for what follows
(``hold_back`` of the host), and every bundle passes the run's one reader guard (``guard``) before it goes out:
the live text is a reader surface like the published answer, and an identifier cut by a bundle's border never
stands in a frame. Before every change of block, the end of a turn or the next message, what waits goes out; the
last frame of a turn says how it ended. A stop takes the guarded text of the message it cut off (:meth:`abort`).

A failed send costs the live text only: it is logged once, and the published answer comes as always.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable

from inqtrix.harness.contracts.context import AnswerOutlet
from inqtrix.harness.contracts.events import AnswerDeltaPayload, MessageRef, TurnOutcome

log = logging.getLogger(__name__)

ANSWER_BUNDLE_SECONDS = 0.1
"""The longest a bundle's first part waits before the bundle goes out."""

ANSWER_BUNDLE_BYTES = 512
"""The UTF-8 size at which a bundle goes out at once."""


class AnswerStreamWriter:
    """The answer of one segment as the model writes it, sent in bundles through *outlet*.

    Args:
        outlet: The host's side of the run's live answer stream.
        hold_back: How many characters at the end of a text wait for what follows.
        guard: The run's one reader guard, applied to every bundle.
        interval: The longest a bundle's first part waits.
        max_bytes: The size at which a bundle goes out at once.
        clock: The monotonic clock the interval is measured with.
        wall_clock: The clock a frame's ``received_at`` reads.
    """

    def __init__(
        self,
        outlet: AnswerOutlet,
        *,
        hold_back: Callable[[str], int],
        guard: Callable[[str], str],
        interval: float = ANSWER_BUNDLE_SECONDS,
        max_bytes: int = ANSWER_BUNDLE_BYTES,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._outlet = outlet
        self._hold_back = hold_back
        self._guard = guard
        self._interval = interval
        self._max_bytes = max_bytes
        self._clock = clock
        self._wall_clock = wall_clock
        self._message: MessageRef | None = None
        self._after_sequence = 0
        self._ordinal = 0
        self._offset = 0
        self._written: list[str] = []
        self._outcome: TurnOutcome | None = None
        self._begun = False
        self._pending = ""
        self._pending_bytes = 0
        self._pending_since: float | None = None
        self._received_at: float | None = None
        self._queue: list[AnswerDeltaPayload] = []
        self._sending = asyncio.Lock()
        self._wake: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None
        self._closed = False
        self._warned = False

    async def begin(self, message: MessageRef) -> None:
        """Begin *message*: what waits of the message before goes out, then its frames follow the run's newest
        stored event."""
        if self._closed:
            return
        self._cut(final=True)
        await self._send_queued()
        self._after_sequence = await self._outlet.durable_sequence()
        self._message = message
        self._ordinal = self._offset = 0
        self._written = []
        self._outcome = None
        self._begun = False
        self._received_at = None
        if self._task is None:
            self._wake = asyncio.Event()
            self._task = asyncio.get_running_loop().create_task(self._run(), name="inqtrix-answer-writer")

    def stream_answer_text(self, text: str) -> None:
        """Take the next *text* the model wrote in the current message; it goes out with its bundle."""
        if self._closed or self._message is None or self._outcome is not None or not text:
            return
        if self._pending_since is None:
            self._pending_since = self._clock()
        if self._received_at is None:
            self._received_at = self._wall_clock()
        self._pending += text
        self._pending_bytes += len(text.encode("utf-8"))
        if self._pending_bytes >= self._max_bytes:
            self._cut(final=False)
        self._poke()

    async def end_turn(self, outcome: TurnOutcome) -> None:
        """End the current message's turn: the rest goes out, and the last frame names *outcome*."""
        if self._closed or self._message is None or self._outcome is not None:
            return
        self._cut(final=True, outcome=outcome)
        self._outcome = outcome
        await self._send_queued()

    def abort(self) -> str:
        """Stop sending, and give the text of the message the stop cut off, through the run's reader guard.

        Empty where no message began or its turn ended with tool calls. A second call gives the same text.
        """
        self.close()
        if self._message is None or self._outcome == "tool_call":
            return ""
        rest = self._guard(self._pending) if self._pending else ""
        return "".join(self._written) + rest

    def close(self) -> None:
        """Stop sending; what still waits stays unsent."""
        self._closed = True
        if self._task is not None:
            self._task.cancel()

    def _cut(self, *, final: bool, outcome: TurnOutcome | None = None) -> None:
        """Make the waiting text a frame: all of it where *final*, else all but the end the host holds back.

        With *outcome* the frame is the turn's last; where the turn's text already went out, an empty frame
        carries it.
        """
        if self._message is None:
            return
        text = self._pending
        keep = 0 if final else min(max(self._hold_back(text), 0), len(text))
        ready, self._pending = text[: len(text) - keep], text[len(text) - keep :]
        self._pending_bytes = len(self._pending.encode("utf-8"))
        # The end held back waits for new text, not for the interval.
        self._pending_since = None
        if ready:
            self._frame(self._guard(ready), outcome)
        elif outcome is not None and self._ordinal:
            self._frame("", outcome)
        if not self._pending:
            self._received_at = None

    def _frame(self, delta: str, outcome: TurnOutcome | None) -> None:
        assert self._message is not None
        self._queue.append(
            AnswerDeltaPayload(
                message=self._message,
                ordinal=self._ordinal,
                offset=self._offset,
                delta=delta,
                after_sequence=self._after_sequence,
                turn_outcome=outcome,
                received_at=self._received_at if self._received_at is not None else self._wall_clock(),
            )
        )
        self._ordinal += 1
        self._offset += len(delta.encode("utf-8"))
        self._written.append(delta)

    async def _send_queued(self) -> None:
        """Send every queued frame in order, one bundle at a time; a failed send is logged once."""
        async with self._sending:
            while self._queue:
                frames, self._queue = self._queue, []
                try:
                    await self._outlet.send(frames, not self._begun)
                except Exception as exc:  # noqa: BLE001 - a failed send costs the live text, never the answer
                    if not self._warned:
                        self._warned = True
                        log.warning(
                            "A bundle of %d answer frames was not sent (error_type=%s); the run's live text "
                            "stops short, its answer comes complete.",
                            len(frames),
                            type(exc).__name__,
                        )
                else:
                    self._begun = True

    def _poke(self) -> None:
        if self._wake is not None:
            self._wake.set()

    async def _run(self) -> None:
        wake = self._wake
        assert wake is not None
        while not self._closed:
            wake.clear()
            since = self._pending_since
            if since is not None and self._clock() - since >= self._interval:
                self._cut(final=False)
            if self._queue:
                await self._send_queued()
                continue
            since = self._pending_since
            if since is None:
                await wake.wait()
                continue
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(max(0.0, since + self._interval - self._clock())):
                    await wake.wait()
