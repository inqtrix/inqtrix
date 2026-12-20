"""The phases of a run, ticked off from facts: the one phase reporter of every workflow.

A workflow declares its phases (:class:`~inqtrix.harness.contracts.workflows.WorkflowPhase`); the reporter
says where each stands. A workflow runs a phase as a block (:meth:`EventPhaseReporter.phase`); the
kernel's calls open theirs by the phase hint each carries (:meth:`EventPhaseReporter.on_tool_started`),
and its answer turn runs ``write`` as a block. Several phases may be active at once, and a phase ends only
by its own facts.

Only a change of a phase's state is durable: one row of ``inqtrix.agent.phase.changed`` in its second
version, sent through the callback the host connects (:func:`phase_rows`). What a phase counts between two
changes goes to the phase's progress reporter, bound for as long as the phase is active, and lives only on
the live channel. A row that carries the run's snapshot carries the phases in it as they stand after the
change: the snapshot holds them under ``phases``.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass, field
from typing import Any

from inqtrix.harness.contracts.budget import BudgetPurpose, bind_budget_purpose
from inqtrix.harness.contracts.errors import AgentCancelled
from inqtrix.harness.contracts.events import PHASE_CHANGED_EVENT
from inqtrix.harness.contracts.progress import ProgressReporter
from inqtrix.harness.contracts.workflows import (
    PhaseChangedPayload,
    PhaseCount,
    PhaseState,
    UndeclaredPhase,
    WorkflowPhase,
)

PhaseSpan = Callable[[str, str], AbstractContextManager[object]]
"""Opens the named span of one block of a phase, ``(phase_id, purpose)``, and binds the purpose to the
provider calls inside it; the host's tracing provides it (``inqtrix.observability.otel.phase_span``)."""

PhaseProgress = Callable[[str], AbstractContextManager[ProgressReporter]]
"""Binds a progress reporter to one phase, by its id, for as long as the phase is active; the end of the
binding ends the phase's progress scope (``inqtrix.harness.progress.phase_progress``)."""


def phase_rows(emit: Callable[[str, dict[str, Any]], object]) -> Callable[[PhaseChangedPayload], None]:
    """The row sender of a host whose run events go through *emit*: each change as one ``phase.changed``."""

    def send(row: PhaseChangedPayload) -> None:
        emit(PHASE_CHANGED_EVENT, {key: value for key, value in row.model_dump(mode="json").items() if value is not None})

    return send


@dataclass(slots=True)
class _Phase:
    """What the reporter knows of one declared phase.

    ``began`` orders the beginnings of the phases; ``calls`` are its open calls and ``blocks`` its
    running blocks. An active phase always holds its progress reporter, bound by ``binding``.
    """

    phase_id: str
    budget_purpose: BudgetPurpose
    state: PhaseState | None = None
    count: int | None = None
    total: int | None = None
    started_at: float | None = None
    finished_at: float | None = None
    began: int = 0
    calls: set[str] = field(default_factory=set)
    blocks: int = 0
    progress: ProgressReporter | None = None
    binding: ExitStack | None = None
    counts: dict[str, int] = field(default_factory=dict)
    snapshot: dict[str, Any] | None = None

    @property
    def idle(self) -> bool:
        """Whether nothing runs in the phase: no open call, no block."""
        return not self.calls and not self.blocks


class EventPhaseReporter:
    """The phases of one run segment: which are active, what each counted, and the rows that say so.

    Synchronous, and constant time per call: at most one pass over the declared phases. One caller at
    a time: the workflow calls it where its phases run.

    A phase the kernel's calls open ends when its last open call finished and another phase has begun
    since it began; the answer turn begins ``write``. A phase a workflow runs as a block ends with the
    block: ``done``, or ``failed`` when the block raises or its work failed (:meth:`fail`). A phase the run
    leaves out says so (:meth:`skip`). A stop of the run (:class:`AgentCancelled`) in a block ends the
    block's phase ``stopped``, with what it counted and what was noted for it: a stop is no failure. A
    cancelled task and a park (*parks*) leave the phase as it stands; the run's own state says that it
    stopped or waits. A phase entered again goes from ``done`` to ``active``, and each change is one
    durable row. A park never reaches the block's span: the span ends, then the park goes on. Every other
    exception passes through the span; the host's span records a stop as no error
    (``inqtrix.observability.otel.phase_span``).

    Counting: in a phase the calls open, ``count`` is the calls that finished and ``total`` the calls
    that started, both running on over every entry of the phase. A phase a workflow runs counts what it
    last reported through the reporter its block yields. Between two changes the count goes only to the
    phase's progress reporter; the row of the next change carries it.

    Args:
        phases: The phases the workflow declares; the reporter enters no other.
        emit: Sends one durable row of ``inqtrix.agent.phase.changed``.
        progress: Binds the progress reporter of one phase while it is active (scope ``phase``).
        span: Opens the named span of a block of one phase with its purpose bound.
        stored: The phases as the run's snapshot held them when its last segment ended (its ``phases``).
        snapshot: The run's snapshot as it stands; where given, every row carries it.
        parks: What a block raises where the run parks in it: the phase stays as it stands, no row, and the
            block's span ends without it.
        clock: The time of a change, in Unix seconds.
    """

    def __init__(
        self,
        phases: Sequence[WorkflowPhase],
        *,
        emit: Callable[[PhaseChangedPayload], None],
        progress: PhaseProgress,
        span: PhaseSpan,
        stored: Sequence[Mapping[str, Any]] = (),
        snapshot: Callable[[], Mapping[str, Any]] | None = None,
        parks: tuple[type[BaseException], ...] = (),
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._phases = {phase.phase_id: _Phase(phase.phase_id, phase.budget_purpose) for phase in phases}
        self._emit = emit
        self._progress = progress
        self._span = span
        self._run_snapshot = snapshot
        self._parks = parks
        self._clock = clock
        self._began = 0
        self._calls: dict[str, _Phase] = {}
        for entry in stored:
            row = PhaseChangedPayload.model_validate(entry)
            phase = self._phase(row.phase_id)
            phase.state, phase.count, phase.total = row.state, row.count, row.total
            phase.started_at, phase.finished_at = row.started_at, row.finished_at
            if phase.state == "active":
                self._bind(phase)

    def resume_calls(self, open_calls: Mapping[str, str | None]) -> None:
        """Hold open the calls the run's checkpoint shows started and not finished, each under the phase its
        hint names; a resumed phase ends only after them. A call without a hint belongs to no phase.

        A phase's total counts each of them, as when it started: a call that started after the snapshot
        was last written is open all the same.

        Raises:
            UndeclaredPhase: A hint names a phase the workflow does not declare.
        """
        for invocation_id, phase_id in open_calls.items():
            if phase_id is None:
                continue
            phase = self._phase(phase_id)
            phase.calls.add(invocation_id)
            self._calls[invocation_id] = phase
        for phase in self._phases.values():
            if phase.calls:
                phase.total = max(phase.total or 0, (phase.count or 0) + len(phase.calls))

    @contextmanager
    def phase(self, phase_id: str) -> Iterator[ProgressReporter]:
        """Run one block of *phase_id*: the phase begins, unless it is active, and ends with the block.

        The block runs in the phase's span, with the phase's id the purpose of every provider call
        inside it that binds none of its own.

        Yields:
            The phase's progress reporter; its last ``done`` and ``total`` are the phase's count.

        Raises:
            UndeclaredPhase: The workflow declares no such phase.
        """
        phase = self._phase(phase_id)
        parked: BaseException | None = None
        with self._span(phase_id, phase_id), bind_budget_purpose(phase.budget_purpose):
            self._begin(phase)
            phase.blocks += 1
            ended: PhaseState | None = None
            try:
                yield _BlockProgress(phase)
                ended = "done"
            except self._parks as park:
                # A park is no failure: the block's span ends without it, and the park goes on after the span.
                parked = park
            except AgentCancelled:
                ended = "stopped"
                raise
            except Exception:
                ended = "failed"
                raise
            finally:
                phase.blocks -= 1
                # A block whose phase already ended (:meth:`fail`, a stop in a block within) leaves it as it stands.
                if phase.state == "active" and (ended in ("failed", "stopped") or (ended == "done" and phase.idle)):
                    self._change(phase, ended)
        if parked is not None:
            raise parked

    def on_tool_started(self, invocation_id: str, phase_hint: str | None) -> None:
        """A call began: the phase its hint names begins, unless it is active, and holds the call open.

        A call without a hint belongs to no phase.

        Raises:
            UndeclaredPhase: The hint names a phase the workflow does not declare.
        """
        if phase_hint is None:
            return
        phase = self._phase(phase_hint)
        phase.calls.add(invocation_id)
        self._calls[invocation_id] = phase
        phase.count = phase.count or 0
        phase.total = (phase.total or 0) + 1
        if phase.state == "active":
            self._report(phase)
        else:
            self._begin(phase)

    def on_tool_finished(self, invocation_id: str) -> None:
        """A call ended: its phase counts it, and ends if nothing runs in it and another phase began since."""
        phase = self._calls.pop(invocation_id, None)
        if phase is None:
            return
        phase.calls.discard(invocation_id)
        phase.count = (phase.count or 0) + 1
        if phase.state != "active":
            return
        if phase.idle and phase.began < self._began:
            self._change(phase, "done")
        else:
            self._report(phase)

    def skip(self, phase_id: str) -> None:
        """The run leaves *phase_id* out: one row says so. A phase the run already entered stays as it stands.

        Raises:
            UndeclaredPhase: The workflow declares no such phase.
        """
        phase = self._phase(phase_id)
        if phase.state is None:
            self._change(phase, "skipped")

    def fail(self, phase_id: str) -> None:
        """The work of the active *phase_id* failed without raising: the phase ends ``failed`` now, and a block
        of it that still runs leaves it so. A phase that is not active stays as it stands. After it, no block of the
        phase reports any more: the binding of its progress is closed.

        Raises:
            UndeclaredPhase: The workflow declares no such phase.
        """
        phase = self._phase(phase_id)
        if phase.state == "active":
            self._change(phase, "failed")

    def note(
        self,
        phase_id: str,
        *,
        counts: Mapping[PhaseCount, int] | None = None,
        snapshot: Mapping[str, Any] | None = None,
    ) -> None:
        """Let the next row of *phase_id* carry the run's counts and, for research, the run's snapshot.

        Both ride that one row only; a later row carries what is noted again. A noted snapshot stands
        for the one the reporter would take from *snapshot*.

        Raises:
            UndeclaredPhase: The workflow declares no such phase.
        """
        phase = self._phase(phase_id)
        if counts is not None:
            phase.counts = dict(counts)
        if snapshot is not None:
            phase.snapshot = dict(snapshot)

    def snapshot(self) -> list[dict[str, Any]]:
        """The phases the run entered, as its snapshot holds them under ``phases``, in declared order."""
        return [
            {
                "phase_id": phase.phase_id,
                "state": phase.state,
                "count": phase.count,
                "total": phase.total,
                "started_at": phase.started_at,
                "finished_at": phase.finished_at,
            }
            for phase in self._phases.values()
            if phase.state is not None
        ]

    def _phase(self, phase_id: str) -> _Phase:
        try:
            return self._phases[phase_id]
        except KeyError:
            declared = ", ".join(self._phases) or "none"
            raise UndeclaredPhase(f"Phase {phase_id!r} is not declared by the workflow (declared: {declared}).") from None

    def _begin(self, phase: _Phase) -> None:
        """Make *phase* active; the phases that only waited for another to begin end first."""
        if phase.state == "active":
            return
        for other in self._phases.values():
            if other.state == "active" and other.idle:
                self._change(other, "done")
        self._began += 1
        phase.began = self._began
        if phase.started_at is None:
            phase.started_at = self._clock()
        phase.finished_at = None
        self._bind(phase)
        self._change(phase, "active")

    def _bind(self, phase: _Phase) -> None:
        """Bind the progress reporter of *phase* for as long as it is active."""
        binding = ExitStack()
        phase.progress = binding.enter_context(self._progress(phase.phase_id))
        phase.binding = binding

    def _change(self, phase: _Phase, state: PhaseState) -> None:
        """Send the durable row of *phase*'s new state, with what was noted for it and the run's snapshot."""
        phase.state = state
        if state != "active":
            phase.finished_at = self._clock()
        snapshot = phase.snapshot
        if snapshot is None and self._run_snapshot is not None:
            snapshot = dict(self._run_snapshot())
        row = PhaseChangedPayload(
            phase_id=phase.phase_id,
            state=state,
            count=phase.count,
            total=phase.total,
            started_at=phase.started_at,
            finished_at=phase.finished_at,
            counts=phase.counts,
            snapshot=None if snapshot is None else {**snapshot, "phases": self.snapshot()},
        )
        phase.counts, phase.snapshot = {}, None
        self._emit(row)
        if state != "active" and phase.binding is not None:
            binding, phase.binding, phase.progress = phase.binding, None, None
            binding.close()

    def _report(self, phase: _Phase) -> None:
        """Send the count of an active phase to its progress reporter: live only, no durable row."""
        assert phase.progress is not None
        phase.progress.update(done=phase.count, total=phase.total)


class _BlockProgress:
    """The progress reporter a block of a phase holds: it passes every report on unchanged and keeps the
    ``done`` and ``total`` it names as the phase's count."""

    __slots__ = ("_phase",)

    def __init__(self, phase: _Phase) -> None:
        self._phase = phase

    def update(self, **report: Any) -> None:
        """Report where the phase stands; a ``done`` or ``total`` becomes the phase's count."""
        if report.get("done") is not None:
            self._phase.count = report["done"]
        if report.get("total") is not None:
            self._phase.total = report["total"]
        assert self._phase.progress is not None
        self._phase.progress.update(**report)

    def warn(self, code: str) -> None:
        """Report a warning by its code."""
        assert self._phase.progress is not None
        self._phase.progress.warn(code)
