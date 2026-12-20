"""The progress of a segment: the newest state of each scope, sent throttled, and the reporters bound to one scope.

One :class:`ProgressPublisher` serves one segment, so every frame it sends comes from one run:
its slot per ``(scope, scope_id)`` is the slot of that origin run, scope and scope id. A
reporter bound to a scope (a call, a phase, the run's model turn) writes the newest state into
the scope's slot and returns at once; the publisher sends. The first report of a binding, a new
stage, a new warning and the end of the scope are due at once. Any other change waits for the
run's tick, which sends every changed slot in one bundle, at most once per
:data:`PROGRESS_INTERVAL_SECONDS`; the newest state replaces the one before, so a state the
tick never sent is no loss. A frame's ``seq`` counts per slot within the segment.

While a scope is bound, the provider attempts made under it count as its liveness, and its
reporter is the current one where the block runs (:func:`current_progress`). Once its scope
ended, a reporter raises :class:`ProgressOutOfScope`; a provider attempt that outlived the scope
counts into nothing, without an error. Where the host withholds references, as
it does for an incognito run whose channel may keep a copy on disk, the frames leave without
titles and references.

Where a call has no event path, :func:`span_progress` binds a :class:`SpanProgressReporter`,
which writes the newest state on the call's span and sends nothing. :func:`call_progress` names
the binding a call of a segment takes, :func:`phase_progress` the binding of a phase, which its
phase reporter holds for as long as the phase is active.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import math
import operator
import threading
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager

from inqtrix.harness.contracts.context import ExecutionContext, SegmentProgress
from inqtrix.harness.contracts.operations import Invocation
from inqtrix.harness.contracts.progress import (
    LATEST_REFS_MAX,
    FactKey,
    FinalProgress,
    LivenessCount,
    ProgressPayload,
    ProgressRef,
    ProgressReporter,
    ProgressScope,
    ProgressUnit,
    bind_liveness,
)
from inqtrix.harness.contracts.telemetry import INQTRIX_PROGRESS_PREFIX

try:  # Tracing is an optional extra; without it a span reporter writes nothing.
    from opentelemetry import trace as _trace
except ImportError:  # pragma: no cover - depends on the installed extras
    _trace = None

log = logging.getLogger(__name__)

PROGRESS_INTERVAL_SECONDS = 1.0
"""The run's tick: changes that are not due at once go out together at most this often."""

SendProgress = Callable[[Sequence[ProgressPayload]], Awaitable[None]]
"""Sends one bundle of the run's frames: one write and one wake, however many frames it holds."""

ProgressBinding = Callable[[Invocation], AbstractContextManager[ProgressReporter]]
"""Binds a reporter to one call for as long as its handler runs; ``dispatch`` takes one."""

_Key = tuple[ProgressScope, str]

_CURRENT: contextvars.ContextVar[ProgressReporter | None] = contextvars.ContextVar("inqtrix_progress", default=None)


class ProgressOutOfScope(RuntimeError):
    """A reporter was used after the scope it is bound to ended."""


def current_progress() -> ProgressReporter | None:
    """The reporter of the innermost scope bound where the caller runs; ``None`` outside a bound scope."""
    return _CURRENT.get()


def _checked(
    done: int | None, total: int | None, unit: ProgressUnit | None, facts: Mapping[FactKey, int] | None
) -> tuple[int | None, int | None, ProgressUnit | None, dict[FactKey, int]]:
    """The reported numbers as a frame takes them; a value outside the contract fails here, where it is reported.

    Raises:
        TypeError: A count is no integer.
        ValueError: The unit or a fact is not one of the closed sets.
    """
    return (
        None if done is None else operator.index(done),
        None if total is None else operator.index(total),
        None if unit is None else ProgressUnit(unit),
        {FactKey(key): operator.index(value) for key, value in (facts or {}).items()},
    )


class _Slot:
    """The newest state of one scope, and how far its frames went."""

    __slots__ = (
        "key", "operation_id", "seq", "stage", "done", "total", "unit", "facts",
        "latest", "warnings", "liveness", "first", "urgent", "final", "last",
    )

    def __init__(self, key: _Key, operation_id: str | None) -> None:
        self.key = key
        self.operation_id = operation_id
        self.seq = 0
        self.stage: str | None = None
        self.done: int | None = None
        self.total: int | None = None
        self.unit: ProgressUnit | None = None
        self.facts: dict[FactKey, int] = {}
        self.latest: tuple[ProgressRef, ...] = ()
        self.warnings: tuple[str, ...] = ()
        self.liveness: LivenessCount | None = None
        self.first = True  # the binding reported nothing yet: its first report is due at once
        self.urgent = False
        self.final = False
        self.last: FinalProgress | None = None  # the position of the last frame, the final one once the scope ended

    def position(self) -> FinalProgress:
        return FinalProgress(stage=self.stage, done=self.done, total=self.total, unit=self.unit)


class ScopeReporter:
    """The progress of one scope, bound to it for as long as the scope runs.

    Synchronous and O(1): a report writes the newest state into the scope's slot and returns;
    the publisher sends. The provider attempts counted in :attr:`liveness` go out as the scope's
    liveness. Once the scope ended, every report raises :class:`ProgressOutOfScope`, while an
    attempt that outlived the scope counts on without a frame and without an error.
    """

    __slots__ = ("_publisher", "_slot", "_open", "liveness")

    def __init__(self, publisher: ProgressPublisher, slot: _Slot) -> None:
        self._publisher = publisher
        self._slot = slot
        self._open = True
        self.liveness = LivenessCount(on_change=self._attempted)

    def update(
        self,
        *,
        stage: str | None = None,
        done: int | None = None,
        total: int | None = None,
        unit: ProgressUnit | None = None,
        facts: Mapping[FactKey, int] | None = None,
        latest: Sequence[ProgressRef] = (),
    ) -> None:
        """Report the newest stage, count, unit, facts and partial results; what is not given stays.

        A fact replaces its value before, and the frame keeps the three newest partial results.

        Raises:
            ProgressOutOfScope: The scope ended.
            TypeError: A count is no integer.
            ValueError: The unit or a fact is not one of the closed sets.
        """
        done, total, unit, counted = _checked(done, total, unit, facts)
        self._publisher._report(
            self, stage=stage, done=done, total=total, unit=unit, facts=counted, latest=tuple(latest)
        )

    def warn(self, code: str) -> None:
        """Report a warning by its code; a new one goes out at once.

        Raises:
            ProgressOutOfScope: The scope ended.
        """
        self._publisher._report(self, warning=code)

    def _attempted(self) -> None:
        # A request may outlive its scope, as one does whose task a cancel cleaned up: the scope sent its last
        # frame, so the attempt hook's count goes nowhere, and that is no error.
        with contextlib.suppress(ProgressOutOfScope):
            self._publisher._report(self)


class ProgressPublisher:
    """The progress of one segment: a slot per scope, sent throttled through *send*.

    Args:
        send: Sends one bundle of frames; the segment wires the run's live channel.
        withhold_references: Whether the frames leave without titles and references: the host
            withholds them for an incognito run whose channel may keep a copy on disk.
        clock: The clock the tick is measured with.
        interval: The run's tick.
    """

    def __init__(
        self,
        send: SendProgress,
        *,
        withhold_references: bool = False,
        clock: Callable[[], float] = time.monotonic,
        interval: float = PROGRESS_INTERVAL_SECONDS,
    ) -> None:
        self._send = send
        self._withhold_references = withhold_references
        self._clock = clock
        self._interval = interval
        self._lock = threading.Lock()
        self._slots: dict[_Key, _Slot] = {}
        self._dirty: dict[_Key, _Slot] = {}
        self._ticked_at = -math.inf
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None
        self._closing = False

    @contextmanager
    def bind(self, scope: ProgressScope, scope_id: str, *, operation_id: str | None = None) -> Iterator[ScopeReporter]:
        """Bind a reporter to one scope for as long as the block runs, and the provider attempts made in it as its liveness.

        Inside the block the reporter is the current one (:func:`current_progress`). The end of the
        block ends the scope: its newest state goes out at once as its final frame, and the
        reporter raises from then on. A scope bound again goes on counting its frames.
        """
        reporter = self._open(scope, scope_id, operation_id)
        token = _CURRENT.set(reporter)
        try:
            with bind_liveness(reporter.liveness):
                yield reporter
        finally:
            _CURRENT.reset(token)
            self._end(reporter)

    def invocation(self, invocation: Invocation) -> AbstractContextManager[ScopeReporter]:
        """The binding of one call, under its invocation id: what ``dispatch`` takes as its *progress*."""
        return self.bind("invocation", invocation.invocation_id, operation_id=invocation.operation_id)

    @contextmanager
    def phase(self, phase_id: str) -> Iterator[ScopeReporter]:
        """The binding of one phase, held while the phase is active: what the run's phase reporter binds.

        A phase opens with one call and may end with another, so its reporter is never the current
        one and counts no provider attempts: the calls in it bind their own. The end of the binding
        ends the scope, as :meth:`bind` does.
        """
        reporter = self._open("phase", phase_id, None)
        try:
            yield reporter
        finally:
            self._end(reporter)

    def _open(self, scope: ProgressScope, scope_id: str, operation_id: str | None) -> ScopeReporter:
        """A reporter of the scope's slot, which a new binding opens again: its first report is due at once."""
        key: _Key = (scope, scope_id)
        with self._lock:
            slot = self._slots.get(key)
            if slot is None:
                slot = self._slots[key] = _Slot(key, operation_id)
            slot.first, slot.final = True, False
            reporter = ScopeReporter(self, slot)
            slot.liveness = reporter.liveness
        return reporter

    def final_progress(self, scope: ProgressScope, scope_id: str) -> FinalProgress | None:
        """The position of the scope's last frame, as a call's finished event keeps it; ``None`` where it sent none."""
        with self._lock:
            slot = self._slots.get((scope, scope_id))
            return slot.last if slot is not None else None

    async def pump(self) -> float | None:
        """Send what is due, in one bundle; return how long until the tick is due for what still waits, else ``None``.

        Due at once is every slot whose binding reported first, whose stage changed, that got a
        new warning or whose scope ended. Any other changed slot is due once the run's last bundle
        is an interval old. A started publisher pumps by itself (:meth:`start`).
        """
        with self._lock:
            now = self._clock()
            tick = now - self._ticked_at >= self._interval
            frames = [self._frame(slot) for slot in list(self._dirty.values()) if tick or slot.urgent]
            if tick and frames:
                self._ticked_at = now
            wait = self._ticked_at + self._interval - now if self._dirty else None
        await self._deliver(frames)
        return wait

    def start(self) -> None:
        """Send from here on, on the running loop; the segment calls it once, where it begins."""
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._task = self._loop.create_task(self._run(), name="inqtrix-progress-publisher")

    async def aclose(self) -> None:
        """Stop sending; what still waits goes out in one last bundle."""
        task = self._task
        self._closing = True
        if task is not None:
            try:
                self._poke()
                await asyncio.wait({task})
            finally:
                # Only a caller that is itself cancelled gets here with the sender still running.
                task.cancel()
        with self._lock:
            frames = [self._frame(slot) for slot in list(self._dirty.values())]
        await self._deliver(frames)

    def _report(
        self,
        reporter: ScopeReporter,
        *,
        stage: str | None = None,
        done: int | None = None,
        total: int | None = None,
        unit: ProgressUnit | None = None,
        facts: Mapping[FactKey, int] | None = None,
        latest: tuple[ProgressRef, ...] = (),
        warning: str | None = None,
    ) -> None:
        with self._lock:
            slot = reporter._slot
            if not reporter._open:
                scope, scope_id = slot.key
                raise ProgressOutOfScope(f"The {scope} {scope_id} reported progress after it ended.")
            urgent, slot.first = slot.first, False
            if stage is not None and stage != slot.stage:
                slot.stage, urgent = stage, True
            if done is not None:
                slot.done = done
            if total is not None:
                slot.total = total
            if unit is not None:
                slot.unit = unit
            if facts:
                slot.facts.update(facts)
            if latest:
                slot.latest = (*slot.latest, *latest)[-LATEST_REFS_MAX:]
            if warning is not None and warning not in slot.warnings:
                slot.warnings, urgent = (*slot.warnings, warning), True
            self._mark(slot, urgent)

    def _end(self, reporter: ScopeReporter) -> None:
        with self._lock:
            reporter._open = False
            slot = reporter._slot
            if slot.seq == 0 and slot.key not in self._dirty:
                return  # the scope reported nothing: there is no frame to end
            slot.final = True
            slot.last = slot.position()
            self._mark(slot, urgent=True)

    def _mark(self, slot: _Slot, urgent: bool) -> None:
        # Under the lock. While slots wait, the sender waits for the tick: it needs a wake only
        # for a slot that is due at once, or for the first change after it went idle.
        idle = not self._dirty
        self._dirty[slot.key] = slot
        slot.urgent = slot.urgent or urgent
        if urgent or idle:
            self._poke()

    def _frame(self, slot: _Slot) -> ProgressPayload:
        # Under the lock: the slot's newest state as its next frame.
        del self._dirty[slot.key]
        slot.seq += 1
        slot.urgent = False
        slot.last = slot.position()
        scope, scope_id = slot.key
        return ProgressPayload(
            scope=scope,
            scope_id=scope_id,
            operation_id=slot.operation_id,
            seq=slot.seq,
            stage=slot.stage,
            done=slot.done,
            total=slot.total,
            unit=slot.unit,
            facts=dict(slot.facts),
            # Withheld, the frames carry only numbers, stages and codes, never what a title or
            # a reference could tell.
            latest=() if self._withhold_references else slot.latest,
            warnings=slot.warnings,
            liveness=slot.liveness.liveness() if slot.liveness is not None else None,
            final=slot.final,
        )

    async def _deliver(self, frames: list[ProgressPayload]) -> None:
        if not frames:
            return
        try:
            await self._send(frames)
        except Exception as exc:  # noqa: BLE001 — a frame is a passing state, and the next one replaces it
            log.warning(
                "A bundle of %d progress frames was not sent (error_type=%s).", len(frames), type(exc).__name__
            )

    def _poke(self) -> None:
        loop, wake = self._loop, self._wake
        if loop is None or wake is None:
            return  # not started: whoever pumps sends
        with contextlib.suppress(RuntimeError):  # a closed loop has no sender left to wake
            loop.call_soon_threadsafe(wake.set)

    async def _run(self) -> None:
        wake = self._wake
        assert wake is not None
        while not self._closing:
            wake.clear()
            wait = await self.pump()
            if self._closing:
                return
            if wait is None:
                await wake.wait()
                continue
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(wait):
                    await wake.wait()


class SpanProgressReporter:
    """The progress of a call without an event path: its newest state as attributes of the call's span; nothing is sent.

    The span is the one current where the call was bound; without tracing nothing is written.
    Partial results stay off the span. Once the call ended, every report raises
    :class:`ProgressOutOfScope`.
    """

    __slots__ = ("_span", "_open", "_warnings")

    def __init__(self) -> None:
        self._span = _trace.get_current_span() if _trace is not None else None
        self._open = True
        self._warnings: tuple[str, ...] = ()

    def update(
        self,
        *,
        stage: str | None = None,
        done: int | None = None,
        total: int | None = None,
        unit: ProgressUnit | None = None,
        facts: Mapping[FactKey, int] | None = None,
        latest: Sequence[ProgressRef] = (),
    ) -> None:
        """Write the newest stage, count, total, unit and facts on the call's span.

        Raises:
            ProgressOutOfScope: The call ended.
            TypeError: A count is no integer.
            ValueError: The unit or a fact is not one of the closed sets.
        """
        self._check_open()
        done, total, unit, counted = _checked(done, total, unit, facts)
        values: dict[str, object] = {
            "stage": stage,
            "done": done,
            "total": total,
            "unit": unit.value if unit is not None else None,
        }
        values.update({f"facts.{key.value}": value for key, value in counted.items()})
        for name, value in values.items():
            if value is not None:
                self._set(name, value)

    def warn(self, code: str) -> None:
        """Add a warning's code to the call's span.

        Raises:
            ProgressOutOfScope: The call ended.
        """
        self._check_open()
        if code not in self._warnings:
            self._warnings = (*self._warnings, code)
            self._set("warnings", self._warnings)

    def _check_open(self) -> None:
        if not self._open:
            raise ProgressOutOfScope("A call reported progress after it ended.")

    def _set(self, name: str, value: object) -> None:
        span = self._span
        if span is not None and span.is_recording():
            span.set_attribute(INQTRIX_PROGRESS_PREFIX + name, value)


@contextmanager
def _span_reporter() -> Iterator[SpanProgressReporter]:
    reporter = SpanProgressReporter()
    try:
        yield reporter
    finally:
        reporter._open = False


def span_progress(invocation: Invocation) -> AbstractContextManager[SpanProgressReporter]:
    """The binding of a call without an event path: a span reporter, for as long as the call runs."""
    del invocation  # the reporter marks the call's own span, which names the call already
    return _span_reporter()


def span_phase(phase_id: str) -> AbstractContextManager[SpanProgressReporter]:
    """The binding of a phase without a publisher: a span reporter of the span its block runs in."""
    del phase_id  # the block's span names the phase already
    return _span_reporter()


def call_progress(ctx: ExecutionContext) -> ProgressBinding:
    """The binding a call of the segment *ctx* reports through: its publisher, else the call's span."""
    return ctx.progress.invocation if ctx.progress is not None else span_progress


def phase_progress(progress: SegmentProgress | None) -> Callable[[str], AbstractContextManager[ProgressReporter]]:
    """The binding a phase reports through: the segment's publisher *progress*, else the span of its block.

    A workflow that runs without a publisher (research, knowledge) passes ``None``.
    """
    return progress.phase if progress is not None else span_phase
