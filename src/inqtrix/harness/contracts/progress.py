"""How a running operation reports where it stands: standard library and pydantic only.

A progress frame (``inqtrix.operation.progress``) is transient. It carries facts, numbers,
references and the liveness of one scope, never prose, and the newest frame of a scope
replaces the one before. What stays of a call is its finished event: the position of its last
frame (:class:`FinalProgress`), and the facts and warnings of its result.

The liveness of a scope is counted where every provider attempt passes: the host binds a
:class:`LivenessCount` for as long as a scope runs (:func:`bind_liveness`), and the observer at
the provider attempt hook counts into the one bound where the attempt runs
(:func:`current_liveness`).
"""

from __future__ import annotations

import contextvars
import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from enum import StrEnum
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from inqtrix.harness.contracts.budget import BudgetView
from inqtrix.harness.contracts.errors import ErrorCode

PROGRESS_TITLE_MAX = 120
"""The longest title a reference carries."""

LATEST_REFS_MAX = 3
"""The most partial results a frame carries: the newest."""

ProgressScope = Literal["invocation", "phase", "run"]
"""What a frame reports on: one call by its invocation id, one phase by its id, or the run itself (``model_turn``)."""


class ProgressUnit(StrEnum):
    """What a frame counts: a closed set, whose plurals and wording the frontend owns."""

    STEP = "step"
    CALL = "call"
    QUERY = "query"
    SOURCE = "source"
    DOCUMENT = "document"
    WINDOW = "window"
    PAGE = "page"
    ITEM = "item"
    COLLECTION = "collection"


class FactKey(StrEnum):
    """A fact a frame or a result counts: a closed set, widened only with a contract bump."""

    RESULTS = "results"
    SOURCES = "sources"
    REFERENCES = "references"
    CLAIMS = "claims"
    SKIPPED = "skipped"
    FAILED = "failed"


class _Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ProgressRef(_Contract):
    """A partial result as a reference, never its text; the title is the one free text a frame carries."""

    kind: Literal["source", "document", "artifact", "child_run"]
    ref_id: str
    title: str = Field(default="", max_length=PROGRESS_TITLE_MAX)


class Liveness(_Contract):
    """The provider attempts of a scope as the host counts them; no plugin fills it.

    Attributes:
        provider_calls: The model and search requests made.
        retries: The requests whose failure announced another attempt.
        last_attempt_at: When the last request began or ended, as a wall-clock timestamp.
        budget: The originating run's state after its latest settled attempt.
        waiting_for: What the scope waits for at the provider's gate, if it waits.
        waiting_since: Since when it waits there.
    """

    provider_calls: int
    retries: int
    last_attempt_at: float | None
    budget: BudgetView | None = None
    waiting_for: Literal["capacity"] | None = None
    waiting_since: float | None = None


class ProgressPayload(_Contract):
    """One frame of ``inqtrix.operation.progress``: the newest state of one scope.

    Attributes:
        scope: What the frame reports on.
        scope_id: The invocation id, the phase id, or ``model_turn``.
        operation_id: The operation of a call; ``None`` for a phase or the run.
        seq: The frame's number within its scope, counted per segment: a new segment begins anew.
        stage: The stage the operation declares (``Presentation.progress``).
        done: How far the scope got, in its unit.
        total: How far it will go, where it knows.
        unit: What it counts.
        facts: The facts so far; each value replaces the one before, never adds to it.
        latest: The newest partial results, at most three.
        warnings: Codes, each with a label the catalog names.
        liveness: The provider attempts so far.
        final: Whether the scope ended with this frame.
    """

    scope: ProgressScope
    scope_id: str
    operation_id: str | None = None
    seq: int
    stage: str | None = None
    done: int | None = None
    total: int | None = None
    unit: ProgressUnit | None = None
    facts: Mapping[FactKey, int] = Field(default_factory=dict)
    latest: tuple[ProgressRef, ...] = Field(default=(), max_length=LATEST_REFS_MAX)
    warnings: tuple[str, ...] = ()
    liveness: Liveness | None = None
    final: bool = False


class ProgressStage(_Contract):
    """One stage an operation declares, with the frontend's translation key of its label."""

    stage_id: str
    label_key: str


class ProgressSpec(_Contract):
    """The stages and the unit an operation's progress declares (``Presentation.progress``)."""

    stages: tuple[ProgressStage, ...] = ()
    unit: ProgressUnit | None = None


class FinalProgress(_Contract):
    """The position of a call's last frame, as its finished event keeps it; facts and warnings come from its result."""

    stage: str | None = None
    done: int | None = None
    total: int | None = None
    unit: ProgressUnit | None = None


class ToolFinishedPayload(_Contract):
    """The durable end of one call, ``inqtrix.agent.tool.finished`` in schema version 2.

    Attributes:
        invocation_id: The call.
        tool: The tool the call was made by, or the row the kernel writes for a step of its own: the desk
            words the row by it, and a delegating parent reads it as the step of a role.
        operation_id: Its operation; ``None`` for a call that reached none: a tool the kernel answers itself,
            a role's typed result, the review role, a call the run answered before it ran.
        call_ordinal: Its place among the run's calls; ``None`` where the segment counted none: a role's typed
            result, a call its segment did not start, the review role.
        result_call: Whether the call delivered a role's typed result: no step of the role's work, which a
            delegating parent never takes up.
        outcome: How it ended: ``ok``, ``empty`` where its result counts no results, ``cancelled``,
            ``declined`` where its user declined it at its approval card, or the code of its failure.
        final_progress: The position of its last frame; ``None`` where it sent none.
        result_facts: The facts of its result (``OperationResult.facts``), the one source of a call's facts.
        warnings: The codes of its result's warnings.
        snapshot: The run's snapshot as the call left it, which becomes the run's own; ``None`` where the end
            carries none.
    """

    invocation_id: str
    tool: str
    operation_id: str | None = None
    call_ordinal: int | None = None
    result_call: bool = False
    outcome: Literal["ok", "empty", "cancelled", "declined"] | ErrorCode
    final_progress: FinalProgress | None = None
    result_facts: Mapping[FactKey, int] = Field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    snapshot: dict[str, Any] | None = None


class ProgressReporter(Protocol):
    """The progress of one scope, already bound to it; whoever reports passes no ids.

    Synchronous and non-blocking: a report writes the newest state and returns. Once its scope
    ended, a report raises.
    """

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
        """Report the newest stage, count, unit, facts and partial results; what is not given stays."""
        ...

    def warn(self, code: str) -> None:
        """Report a warning by its code."""
        ...


class LivenessCount:
    """The provider attempts of one bound scope: how many began, how many announced a retry, and when the last began or ended.

    The host binds one per scope (:func:`bind_liveness`); the observer at the provider attempt
    hook counts into it. Synchronous and O(1); *on_change* runs after every count.
    """

    __slots__ = ("provider_calls", "retries", "last_attempt_at", "budget", "_on_change", "_waits")

    def __init__(self, on_change: Callable[[], None] | None = None) -> None:
        self._waits: dict[object, float] = {}
        self.provider_calls = 0
        self.retries = 0
        self.last_attempt_at: float | None = None
        self.budget: BudgetView | None = None
        self._on_change = on_change

    def waiting(self, ticket: object, since: float | None) -> None:
        """Parallel calls in one scope leave the oldest live wait visible."""
        if since is None:
            self._waits.pop(ticket, None)
        else:
            self._waits[ticket] = since
        self._changed()

    def attempt_started(self, at: float) -> None:
        """Count one request that began at *at*."""
        self.provider_calls += 1
        self.last_attempt_at = at
        self._changed()

    def attempt_ended(self, at: float, *, retried: bool) -> None:
        """Count the end of a request at *at*, and a retry where its failure announced one."""
        if retried:
            self.retries += 1
        self.last_attempt_at = at
        self._changed()

    def liveness(self) -> Liveness | None:
        """The count as a frame carries it, including a wait before the first request."""
        since = next(iter(self._waits.values()), None)
        if not self.provider_calls and since is None:
            return None
        return Liveness(
            waiting_for="capacity" if since is not None else None, waiting_since=since,
            provider_calls=self.provider_calls, retries=self.retries,
            last_attempt_at=self.last_attempt_at, budget=self.budget,
        )

    def _changed(self) -> None:
        if self._on_change is not None:
            try:
                self._on_change()
            except Exception:  # noqa: BLE001 — reporting cannot interrupt admission or cancellation
                logging.getLogger(__name__).warning("Provider activity and capacity progress could not be published.")


_LIVENESS: contextvars.ContextVar[LivenessCount | None] = contextvars.ContextVar("inqtrix_liveness", default=None)


@contextmanager
def bind_liveness(count: LivenessCount) -> Iterator[None]:
    """Let the provider attempts made in this context, and in the tasks and threads it is copied to, count into *count*."""
    token = _LIVENESS.set(count)
    try:
        yield
    finally:
        _LIVENESS.reset(token)


def current_liveness() -> LivenessCount | None:
    """The count bound where the caller runs; ``None`` outside a bound scope."""
    return _LIVENESS.get()
