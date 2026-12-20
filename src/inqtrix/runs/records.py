"""Records, statuses and handles of a run, shared by every run store.

The Postgres store, the services and the worker name these types without the
in-memory store behind :mod:`inqtrix.runs.memory_store`.
"""

from __future__ import annotations

import logging
import uuid
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from inqtrix.auth.principal import Principal
from inqtrix.runs.shared import (
    TERMINAL_RUN_STATUS_VALUES,
    answer_artifact_id,
    run_segment_id,
    answer_publication_id,
)
from inqtrix.harness.contracts.events import (
    ANSWER_INTERRUPTED_EVENT,
    ANSWER_READY_EVENT,
    ANSWER_STARTED_EVENT,
    PendingEvent,
)
from inqtrix.harness.contracts.segments import CancelSignal, ProgressRoute, SegmentClosing

if TYPE_CHECKING:
    from inqtrix.runs.memory_store import RunStore

log = logging.getLogger(__name__)

RunWork = Callable[["RunHandle"], Awaitable[None]]
"""A run body: the store's dispatch awaits it on the process loop."""


class RunStatus(StrEnum):
    """Lifecycle status for a native in-memory run.

    The ``waiting_*`` statuses are the parked, NON-terminal states of
    an agent run suspended mid-graph: the run holds no execution slot,
    is excluded from the lost-execution fence and the stuck-row failsafe
    (it is legitimately idle), and resumes through ``resume_run``.
    Without a queue worker its work lives in the process that parked it,
    so the restart sweep ends a parked run of an earlier process at the
    start. ``waiting_for_approval`` and
    ``waiting_for_input`` wait on a human decision;
    ``waiting_for_children`` waits on the terminal write of the last
    child research run the agent submitted (the store wakes the parent
    itself — no human involved). An unanswered wait is auto-cancelled
    after ``waiting_ttl_seconds`` (visible, reason ``approval_timeout``
    or ``children_timeout``) — never silently forever.
    """

    QUEUED = "queued"
    RUNNING = "running"
    WAITING_FOR_APPROVAL = "waiting_for_approval"
    WAITING_FOR_INPUT = "waiting_for_input"
    WAITING_FOR_CHILDREN = "waiting_for_children"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


# Enum twin of the shared string set (shared.py may not import this layer);
# deriving it here keeps the two representations from drifting.
TERMINAL_RUN_STATUSES = frozenset(
    RunStatus(value) for value in TERMINAL_RUN_STATUS_VALUES
)

HUMAN_WAIT_STATUSES = frozenset({RunStatus.WAITING_FOR_APPROVAL, RunStatus.WAITING_FOR_INPUT})
WAITING_RUN_STATUSES = HUMAN_WAIT_STATUSES | {RunStatus.WAITING_FOR_CHILDREN}


class RunQueueFull(RuntimeError):
    """Raised when the native run queue has no free slot."""


class RunPerUserLimit(RunQueueFull):
    """Raised when the submitting user hit their in-flight run cap.

    Subclass of :class:`RunQueueFull` so every existing 429 path keeps
    working; the router distinguishes it to tell the caller THEIR cap
    was hit (retry after own runs finish), not the shared queue.
    Only queued and running roots count. A parked run and children
    hold no personal slot.
    """


class RunActive(RuntimeError):
    """Raised when a delete targets a run that is still queued or running.

    Deletion is terminal-only: removing a record an executing worker still
    holds would let its final write resurrect a half-gone run. The caller
    cancels first, then deletes once the run reaches a terminal state.
    """


class RunSessionActive(RuntimeError):
    """Raised when a session already has an active root agent run."""


class RunParentInactive(RuntimeError):
    """Raised when a child submit races a cancelled or terminal ancestor."""


IMPORTED_RUN_CONTRACT = 1
"""The workflow contract of an imported report. It never runs, so no claim
reads its binding; it takes the first contract."""


@dataclass
class RunRecord:
    """Mutable server-side state for one native run."""

    run_id: str
    question: str
    stack_name: str
    workspace_id: str | None
    created_at: float
    work: RunWork | None = field(repr=False)
    mode: str
    workflow_contract: int
    """The run's binding: its mode and the workflow contract it was accepted
    under. Mirrors the durable ``runs`` columns; neither has a default."""
    created_by_user_id: uuid.UUID | None = None
    """Canonical user UUID that owns the run.

    The value is server-resolved from the principal, unlike ``workspace_id``,
    which is the client-supplied UI namespace. ``None`` identifies an
    ownerless run in an unscoped deployment.
    """
    created_by_tenant_id: str | None = None
    """Tenant of the submitting principal."""
    execution_actor_user_id: uuid.UUID | None = None
    """User whose current authority governs the next execution segment."""
    execution_scopes: frozenset[str] = frozenset()
    """Scope ceiling captured from the request that started the segment."""
    request_payload: dict[str, Any] = field(default_factory=dict, repr=False)
    """Persisted execution input used to restore immutable dependencies.

    This mirrors the durable run row without exposing the payload through the
    public run summary. Keeping the same source in both backends prevents
    control-plane validation from deriving a second dependency scope.
    """
    source_run_id: str | None = None
    """Client-local identity of an imported report.

    It is an idempotency key inside the importing owner's scope, never the
    public server run id. Native runs leave it ``None``.
    """
    agent_overrides: dict[str, Any] = field(default_factory=dict)
    kind: str = "standard"
    """Run role in an agent tree: ``standard`` (every historical run),
    ``agent`` (an agent root) or ``agent_child`` (a research, knowledge or
    role run an agent run spawned). Summaries omit the default."""
    parent_run_id: str | None = None
    """The spawning agent run for ``agent_child`` rows; ``None`` else."""
    root_run_id: str | None = None
    """The tree root (== parent for one-level trees); ``None`` else."""
    session_id: str | None = None
    """Saved Agent or Knowledge session this run belongs to; ``None`` else."""
    incognito: bool = False
    """An incognito knowledge ask (marked in its request payload): removed
    ``incognito_ttl_seconds`` after it ended, ahead of the ordinary
    retention. Mirrors the durable ``runs.incognito`` column."""
    origin_key: str | None = None
    """Idempotency key of the SUBMITTING tool call for agent children:
    a kernel tool re-executing after park/resume finds its
    already-submitted child by this key instead of spawning a second
    one. Summaries expose it only when set."""
    parent_task_id: str | None = None
    """Internal correlation key of an agent child in its parent (the
    submitting call's origin key), copied from the durable replay body.
    It is never part of the public run summary; the store uses it only to
    project child progress onto the parent run's row."""
    parent_task_attempt: int | None = None
    """Logical parent-task attempt; independent of run claim fencing."""
    status: RunStatus = RunStatus.QUEUED
    started_at: float | None = None
    finished_at: float | None = None
    finished_monotonic: float | None = None
    segment_count: int = 0
    current_segment_id: str | None = None
    current_segment_reason: str | None = None
    queued_since: float | None = None
    active_started_at: float | None = None
    active_seconds: float = 0.0
    waiting_seconds: float = 0.0
    queued_seconds: float = 0.0
    waiting_since: float | None = None
    """Unix time the run entered a waiting status (TTL anchor);
    cleared on resume."""
    park_in_flight: bool = False
    """Set between ``mark_waiting`` and the parking worker's unwind;
    a resume in that window defers its dispatch (``resume_requested``)
    to the unwind instead of racing the still-live worker."""
    resume_requested: bool = False
    """A resume arrived while ``park_in_flight``; the parking worker's
    unwind performs the deferred re-dispatch."""
    snapshot: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    cancel_event: CancelSignal = field(default_factory=CancelSignal, repr=False)
    cancel_reason: str | None = None
    """Reason of the latest cancel request on a running run; the cancelled
    terminal names it. Kept apart from ``events``, whose ring drops old
    entries of a long run."""
    event_seq: int = 0
    events: deque[dict[str, Any]] = field(default_factory=deque, repr=False)
    # Latest execution segment's OTel trace id. Captured OUTSIDE the
    # bounded SSE replay ring: long runs evict old events from `events`,
    # and the admin trace surface must survive that.
    trace_id: str | None = None
    # The attempt markers of the run's calls that are not idempotent, captured outside the
    # bounded replay ring like the trace id: a resumed segment counts them.
    attempt_markers: list[dict[str, Any]] = field(default_factory=list, repr=False)

    def occupies_user_slot(self, actor: uuid.UUID) -> bool:
        """Admission counts queued roots too. Dispatch only competes with executing roots."""
        return (
            self.execution_actor_user_id == actor
            and self.parent_run_id is None
            and self.status in (RunStatus.RUNNING, RunStatus.QUEUED)
        )

    @property
    def work_profile(self) -> str | None:
        """Internal work profile of a role child, read from the replay body.

        Summaries expose it only when set, so a client can tell a role run
        from a delegated child without opening it."""
        return (self.request_payload.get("body") or {}).get("work_profile") or None

    @property
    def cancel_requested(self) -> bool:
        """Whether a cancel is pending on a still-executing run.

        Only RUNNING can carry a pending cancel: queued and waiting runs
        cancel synchronously to a terminal state, and terminal runs must
        not re-expose the flag. Mirrors the Postgres store's persisted
        ``cancel_requested`` column so both backends summarize alike.
        """
        return self.status is RunStatus.RUNNING and self.cancel_event.is_set()

    def begin_segment(self, *, reason: str) -> None:
        """Advance the segment identity while the owning store holds its lock."""
        self.segment_count += 1
        self.current_segment_id = run_segment_id(self.run_id, self.segment_count)
        self.current_segment_reason = reason

    def close_active_interval(self, now: float) -> None:
        """End the active interval under the run store lock."""
        if self.active_started_at is not None:
            self.active_seconds += max(0.0, now - self.active_started_at)
            self.active_started_at = None

    def close_waiting_interval(self, now: float) -> None:
        """End the waiting interval under the run store lock."""
        if self.waiting_since is not None:
            from inqtrix.observability.otel import record_run_wait
            from inqtrix.observability.propagation import TELEMETRY_FIELD

            record_run_wait(self.run_id, self.status.value, self.waiting_since, now, self.request_payload.get(TELEMETRY_FIELD))
            self.waiting_seconds += max(0.0, now - self.waiting_since)
            self.waiting_since = None

    def close_queued_interval(self, now: float) -> None:
        """End the queued interval under the run store lock."""
        if self.queued_since is not None:
            self.queued_seconds += max(0.0, now - self.queued_since)
            self.queued_since = None

    def close_current_interval(self, now: float) -> None:
        """End the current interval under the run store lock."""
        if self.status is RunStatus.RUNNING:
            self.close_active_interval(now)
        elif self.status in WAITING_RUN_STATUSES:
            self.close_waiting_interval(now)
        elif self.status is RunStatus.QUEUED:
            self.close_queued_interval(now)

    def progress_route(self, records: Mapping[str, RunRecord], tenant_id: str) -> ProgressRoute:
        """Where this run's progress goes, its lineage read from *records* under the lock of its dispatch.

        *tenant_id* is the tenant its viewers watch it under; the ancestors run from the parent up to
        the root.
        """
        ancestors: list[str] = []
        parent = records.get(self.parent_run_id or "")
        while parent is not None:
            ancestors.append(parent.run_id)
            parent = records.get(parent.parent_run_id or "")
        return ProgressRoute(tenant_id, tuple(ancestors), self.incognito)


class RunHandle:
    """Worker-side handle for updating one run without exposing the store.

    The segment awaits the lifecycle methods on the process loop. ``emit`` and
    ``wait`` stay synchronous for engine bodies on the transition lane.
    """

    def __init__(
        self,
        store: "RunStore",
        run_id: str,
        cancel_event: CancelSignal,
        *,
        segment_id: str | None = None,
        segment_attempt: int = 0,
        progress_route: ProgressRoute | None = None,
        previous_budget: dict[str, Any] | None = None,
    ) -> None:
        self._store = store
        self.run_id = run_id
        self.cancel_event = cancel_event
        self.segment_id = segment_id
        """The execution segment this handle runs, named by the dispatch that made it;
        ``None`` for a handle made outside a dispatch."""
        self.segment_attempt = segment_attempt
        """The attempt of that segment: the claim attempt of a durable run, the
        segment's count in the memory store."""
        self.progress_route = progress_route
        """Where the segment's progress goes, as the claim read it from the run; ``None``
        for a handle made outside a dispatch."""
        self.previous_budget = previous_budget
        self.parked = False
        """This execution parked its run via :meth:`wait` — the worker
        loop reads it to skip the auto-complete safety net and to
        finish the park handoff in its unwind."""
        self.waiting_for = ""
        """The status this execution parked its run in; empty while it has not parked."""
        self.terminal_landed = False
        """Whether this execution's terminal write landed. ``False`` before one, and
        where the store refused it because another attempt holds the run: then
        the segment's end leaves the run's thread to that attempt."""
        self.closing: SegmentClosing | None = None
        """What the segment's body leaves for its end, set where the dispatch binds the segment;
        its ``events`` is the segment's event emitter."""

    def _emitter(self) -> Any:
        """The segment's emitter while it runs, and a failed one also after the segment ended.

        ``None`` outside a segment and after one that ended well: then the store writes directly.
        A failed or superseded stream stays in charge, so every later emit and transition raises
        and no terminal write follows it, also not the worker's after the segment.
        """
        emitter = self.closing.events if self.closing is not None else None
        if emitter is None or (emitter.closed and not emitter.unusable):
            return None
        return emitter

    async def _flush_events(self) -> None:
        """Write the segment's queued events before the run ends or parks.

        Raises:
            EmitterUnusable: The segment's stream failed or a newer attempt owns the run; nothing follows.
        """
        emitter = self._emitter()
        if emitter is not None:
            await emitter.flush()
            emitter.check_usable()

    def emit(self, event_type: str, payload: dict[str, Any] | None = None) -> None:
        """Emit one structured event for this run.

        Deliberately unguarded. Revocation is enforced at the documented
        safepoints — around provider/search calls, at tool, knowledge,
        skill, child-run and segment boundaries, and around the final
        publication (see ``docs/architecture/agent-platform.md``). Event
        emission is not one of them: it produces no external effect that
        a check could still recall, and bytes already streamed to a
        viewer cannot be taken back. The read path re-authorizes every
        SSE frame independently, which is what actually stops delivery.
        """
        emitter = self._emitter()
        if emitter is not None:
            emitter.emit(event_type, payload or {})
            return
        self._store.emit(self.run_id, event_type, payload or {})

    async def aemit(self, event_type: str, payload: dict[str, Any] | None = None) -> None:
        """:meth:`emit` for the segment on the process loop."""
        emitter = self._emitter()
        if emitter is not None:
            emitter.emit(event_type, payload or {})
            return
        await self._store.aemit(self.run_id, event_type, payload or {})

    async def _aemit_stored(self, event_type: str, payload: dict[str, Any]) -> int | None:
        """Write one event straight into the run's log, after what the segment still queues, under this handle's fence
        (:attr:`publication_fence_attempt`, as its own emits are fenced).

        Returns:
            The run's newest sequence once the event is stored; ``None`` where the log dropped it, because the run had
            ended or another attempt holds it.
        """
        await self._flush_events()
        stored: list[int] = []
        await self._store.aflush_events(
            self.run_id, [PendingEvent(event_type, payload)], self.publication_fence_attempt, landed=stored.append
        )
        return stored[-1] if stored else None

    async def effective_principal(self, fallback: Principal | None) -> Principal | None:
        """Return the actor persisted for this execution segment."""
        return await self._store.aexecution_principal(self.run_id, fallback=fallback)

    @property
    def publication_fence_attempt(self) -> int | None:
        """Durable claim attempt owning artifact publication, if any.

        In-process execution cannot be reclaimed by a second worker and has
        no attempt fence.  The queue-worker handle overrides this value.
        """
        return None

    async def total_elapsed_seconds(self) -> float:
        """Return durable wall time from first start through this segment.

        The store performs an internal lifecycle read and uses the same timing
        projection as the public summary. A worker must not call the public
        visibility-gated ``get`` path for its own scoped run.
        """

        return await self._store.atotal_elapsed_seconds(self.run_id)

    async def emit_answer(
        self,
        answer: str,
        *,
        reference_labels: "list[str] | None" = None,
        send_text: Callable[[int], Awaitable[None]] | None = None,
        before_ready: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """Publish a finished answer through one explicit lifecycle: ``answer.started``, then ``answer.ready``.

        The run's log keeps this bracket and no row of the answer's text: the run's result holds the text whole, an
        agent's answer artifact too, and a reader of the run's stream gets it as transient frames of the run's live
        answer stream. ``answer.ready`` names the answer's UTF-8 size. The publication is ONE boundary: the caller
        brackets this call with the final-publication safepoint.

        ``send_text`` sends the answer's text as such frames, between the two events, and gets the sequence of the
        stored ``answer.started``, which its frames follow. A run without model turns sends its answer here; an
        agent's answer went out while its model wrote it. The start then goes straight into the run's log, after
        what the segment still queues; a start the log dropped (the run had ended, or another attempt holds it)
        sends no text.

        ``before_ready`` is the central answer publisher's commit hook. It runs after the text and before
        ``answer.ready``; an exception emits ``answer.interrupted`` with the UTF-8 bytes of the text the
        publication handed its live stream so far and the stage it stopped in, and propagates so the run cannot
        claim a successful publication.
        """
        artifact_id = answer_artifact_id(self.run_id)
        publication_id = answer_publication_id(self.run_id)
        started = {
            "artifact_id": artifact_id,
            "publication_id": publication_id,
            "status": "writing",
            # The labels the finished answer cites. They are known
            # here — the model turn and the citation validation are
            # both done before publication starts — and a surface
            # that has them renders the answer's citations linked
            # from the start, instead of rewriting the whole body
            # the moment the references land, which reads as the
            # message being re-inserted.
            **(
                {"reference_labels": list(reference_labels)}
                if reference_labels
                else {}
            ),
        }
        size = len((answer or "").encode("utf-8"))
        follows: int | None = None
        if send_text is None:
            await self.aemit(ANSWER_STARTED_EVENT, started)
        else:
            follows = await self._aemit_stored(ANSWER_STARTED_EVENT, started)
        offset = 0
        stage = "streaming"
        try:
            if send_text is not None and follows is not None:
                await send_text(follows)
                offset = size
            if before_ready is not None:
                stage = "finalizing"
                await before_ready()
            stage = "publishing_ready"
            await self.aemit(
                ANSWER_READY_EVENT,
                {
                    "artifact_id": artifact_id,
                    "publication_id": publication_id,
                    "bytes": size,
                    "status": "ready",
                },
            )
        except BaseException:
            await self.aemit(
                ANSWER_INTERRUPTED_EVENT,
                {
                    "artifact_id": artifact_id,
                    "publication_id": publication_id,
                    "offset": offset,
                    "status": "interrupted",
                    "stage": stage,
                },
            )
            raise

    async def complete(
        self, result: dict[str, Any], snapshot: dict[str, Any] | None = None
    ) -> None:
        """Mark the run completed and store its short-lived result payload."""
        await self._flush_events()
        landed = await self._store.acomplete(
            self.run_id, result, snapshot=snapshot, full_answer=self.closing is not None and self.closing.full_answer,
        )
        self.terminal_landed = landed is not False

    async def fail(self, message: str, *, error_type: str = "server_error", meter: str | None = None, detail_code: str = "") -> None:
        """Mark the run failed."""
        await self._flush_events()
        landed = await self._store.afail(
            self.run_id, message, error_type=error_type, meter=meter, detail_code=detail_code,
        )
        self.terminal_landed = landed is not False

    async def cancel(self, reason: str = "cancelled") -> None:
        """Mark the run cancelled after the worker observed the cancel event."""
        if self.terminal_landed:
            # A landed terminal write is final.
            return
        await self._flush_events()
        landed = await self._store.amark_cancelled(self.run_id, reason=reason)
        self.terminal_landed = landed is not False

    async def wait(self, status: "RunStatus | str") -> None:
        """Park the run in a waiting status (agent interrupt observed).

        A successful wait retains the closure for :meth:`RunStore.resume_run`.
        A pending stop raises AgentCancelled so the segment
        can settle its usage before writing the terminal event.
        """
        await self._flush_events()
        parked = await self._store.amark_waiting(self.run_id, status=status)
        if not parked:
            from inqtrix.harness.contracts.errors import AgentCancelled

            raise AgentCancelled("Run cancelled.")
        self.parked = True
        self.waiting_for = str(getattr(status, "value", status))
