"""Durable run store: records, events, and results in Postgres.

Same public surface as the in-memory
:class:`~inqtrix.runs.memory_store.RunStore` — the runs router and
:class:`~inqtrix.services.run_service.RunService` cannot tell the
backends apart. Two execution modes:

* ``queue`` and ``dispatch_queue`` are both ``None``
  (``INQTRIX_STORAGE_BACKEND=postgres`` alone):
  records, events, and results are durable; execution stays in this
  process with the same thread-dispatch semantics as the memory store.
* an external dispatch queue set (``INQTRIX_QUEUE_BACKEND=valkey``): accepted runs are
  persisted and dispatched to the job stream; ``inqtrix-worker``
  processes claim and execute them. The run row is the source of
  truth — a lost stream message is recoverable from Postgres, and the
  guarded status transitions make at-least-once delivery idempotent.

Every operation is a coroutine on the process loop (asyncpg); job bodies on
threads reach it through its sync name. Sequence numbers are allocated via
``UPDATE runs SET event_seq = event_seq + 1 RETURNING event_seq`` —
serialized on the row lock, gap-free across processes, which is what
keeps the SSE stream byte-compatible with the in-memory store.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass
from functools import partial
from queue import Empty, SimpleQueue
from typing import TYPE_CHECKING, Any, NamedTuple

from pydantic import BaseModel, ValidationError
from sqlalchemy import (
    Text,
    and_,
    any_,
    bindparam,
    case,
    delete,
    event,
    exists,
    false,
    func,
    literal,
    or_,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from inqtrix.storage.migration_contract import (
    assert_schema_head,
)
from inqtrix.auth.log_redaction import log_authorization_denial
from inqtrix.auth.permissions import SharePermission, share_permissions_satisfying
from inqtrix.auth.principal import Principal, UserContext
from inqtrix.auth.shares import ShareFacts
from inqtrix.constants import RUN_INCOGNITO_RETENTION_SECONDS
from inqtrix.constants import DEFAULT_LANE_WEIGHTS
from inqtrix.harness.contracts.capacity import TierLane
from inqtrix.runs.admission import LaneSchedule, lane_for
from inqtrix.harness.contracts.errors import AuthorizationRevoked
from inqtrix.harness.contracts.ports import ensure_run_attempt
from inqtrix.harness.contracts.segments import ProgressRoute
from inqtrix.execution_failures import terminate_native_run
from inqtrix.observability.propagation import TELEMETRY_FIELD, inject_traceparent
from inqtrix.observability.otel import record_run_wait
from inqtrix.runs.durable_store import (
    DEFAULT_TENANT,
    ClaimDeferred,
    DurableJobStoreBase,
    _LocalJob,
    claim_condition,
)
from inqtrix.runs.event_tail import TailHub, TailKey, TailSubscription
from inqtrix.pagination import encode_cursor
from inqtrix.runs.budget_postgres import PostgresBudgetLedger, change_human_wait, end_budget, insert_child, insert_root
from inqtrix.harness.contracts.budget import BudgetExtension, BudgetView, RootBudget
from inqtrix.harness.contracts.ports import BudgetTransitions
from inqtrix.quota.models import RunQuota
from inqtrix.runs.ports import CheckpointCleanup, RunStoreMetrics
from inqtrix.runs.shared import (
    snapshot_with_budget,
    ADMIN_CANCEL_REASON,
    BINDING_ASKED_STATUS,
    EVENT_PAGE_LIMIT,
    binding_overview_payload,
    bridge_to_loop,
    clipped_question,
    access_annotation as _access_annotation,
    build_run_summary,
    question_was_clipped,
    run_elapsed_seconds,
    run_list_summary,
    run_segment_id,
    stored_event,
    terminal_audit_outcome,
)
from inqtrix.runs.event_sink import LockedRunPath, append_events
from inqtrix.runtime_logging import new_run_id
from inqtrix.exceptions import RunAccessDenied, RunCleanupFailed, RunNotFound
from inqtrix.runs.records import (
    HUMAN_WAIT_STATUSES,
    IMPORTED_RUN_CONTRACT,
    TERMINAL_RUN_STATUSES,
    WAITING_RUN_STATUSES,
    RunActive,
    RunHandle,
    RunParentInactive,
    RunPerUserLimit,
    RunQueueFull,
    RunSessionActive,
    RunStatus,
    RunWork,
)
from inqtrix.storage.runs_orm import run_events, runs
from inqtrix.storage.agent_control_orm import (
    run_approvals,
    run_artifacts,
    run_clarifications,
    run_plan_tasks,
    run_plans,
)
from inqtrix.project.agent_sessions_ports import Followup, input_hold_reason
from inqtrix.storage.agent_sessions_orm import agent_inputs, agent_sessions, first_turn_id
from inqtrix.storage.user_events_postgres import append_user_invalidation
from inqtrix.storage.agent_memory_orm import agent_feedback, agent_memory_candidates
from inqtrix.storage.identity_orm import active_account, resource_shares, users, workspace_members
from inqtrix.storage.knowledge_sessions_orm import knowledge_sessions
from inqtrix.auth.audit_entries import build_audit_entry
from inqtrix.observability.incognito import incognito_request
from inqtrix.observability.metrics_defs import active_metrics
from inqtrix.storage.resource_access import (
    append_resource_effects,
    lock_active_users,
    lock_resource_access,
    revoke_resource_shares,
)
from inqtrix.urls import sanitize_error
from inqtrix.harness.contracts import binding as run_binding
from inqtrix.harness.contracts.binding import (
    BindingVerdict,
    RunBinding,
    RunBindingNewer,
    WorkflowUnavailable,
    check_run_binding,
)
from inqtrix.harness.contracts.events import (
    EventOutcome,
    PendingEvent,
    RUN_CANCELLED_EVENT,
    RUN_CANCEL_REQUESTED_EVENT,
    RUN_COMPLETED_EVENT,
    RUN_FAILED_EVENT,
    RUN_QUEUED_EVENT,
    RUN_RESUMED_EVENT,
    RUN_STARTED_EVENT,
    RUN_TRACE_EVENT,
    RUN_WAITING_EVENT,
)
from inqtrix.harness.contracts.events import BUDGET_UPDATED_EVENT, TOOL_ATTEMPT_EVENT

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

    from inqtrix.auth.permissions import AuditSink
    from inqtrix.runs.valkey_queue import ValkeyRunQueue

log = logging.getLogger(__name__)

_TERMINAL_VALUES = tuple(status.value for status in TERMINAL_RUN_STATUSES)

_WAITING_VALUES = tuple(status.value for status in WAITING_RUN_STATUSES)

_CLAIM_STATUSES = (RunStatus.QUEUED.value, RunStatus.RUNNING.value)
"""The statuses a claim may find a run in; which running run it takes, the run's lease decides (``claim_condition``)."""

_BINDING_END_REASONS = {
    BindingVerdict.RETIRE_OLDER: "workflow_contract_changed",
    BindingVerdict.RETIRED_MODE: "workflow_retired",
}
"""Verdicts that end a run, with the reason its cancel event carries."""

_ACTIVE_AGENT_SESSION_CONSTRAINT = "uq_runs_active_agent_session"

_STUCK_ROW_MAX_AGE_SECONDS = 7 * 86_400.0
"""Age at which a never-terminal row is force-failed regardless of mode —
the honest end of the line when every other recovery path missed it. The
terminal write starts the ordinary completed-TTL retention clock, so
request payloads (user conversation content) stay bounded: this cap plus
the terminal retention, exactly like any ordinarily failed run."""

_EXECUTION_LOST_ERROR = {
    "message": (
        "Execution of this run was lost; no process is running it."
    ),
    "type": "execution_lost",
}

_TERMINAL_EVENT_TYPES = frozenset(
    {RUN_COMPLETED_EVENT, RUN_FAILED_EVENT, RUN_CANCELLED_EVENT}
)

_POST_COMMIT_HANDOFF_KEY = "inqtrix_run_post_commit_handoffs"

_RETENTION_BATCH_SIZE = 100
"""Retention candidates one transaction of the sweep deletes at most; their roots stay held only that long."""


class _ReplayPage(NamedTuple):
    """One replay read of a run's stored events (see ``_replay_db``)."""

    events: list[dict[str, Any]]
    has_more: bool
    terminal: bool


class _SubtreeCancel(NamedTuple):
    """What one walk over a run's subtree did (see ``_cancel_live_subtree_db``)."""

    run_ids: tuple[str, ...]
    """Every run of the subtree, the walked run first, terminal ones included."""
    cancelled: tuple[str, ...]
    """The descendants the walk ended or asked to stop."""
    woken_parents: tuple[str, ...]
    """Parents a descendant's terminal write woke."""


def _elapsed_sql(start_column: Any, now: float) -> Any:
    """Non-negative SQL duration from a nullable interval anchor."""
    return func.greatest(
        literal(0.0), literal(now) - func.coalesce(start_column, literal(now))
    )


def _terminal_timing_values(now: float) -> dict[str, Any]:
    """Close whichever runtime interval is open before terminalization."""
    return {
        "active_seconds": runs.c.active_seconds
        + case(
            (
                runs.c.status == RunStatus.RUNNING.value,
                _elapsed_sql(runs.c.active_started_at, now),
            ),
            else_=literal(0.0),
        ),
        "waiting_seconds": runs.c.waiting_seconds
        + case(
            (
                runs.c.status.in_(_WAITING_VALUES),
                _elapsed_sql(runs.c.waiting_since, now),
            ),
            else_=literal(0.0),
        ),
        "queued_seconds": runs.c.queued_seconds
        + case(
            (
                runs.c.status == RunStatus.QUEUED.value,
                _elapsed_sql(runs.c.queued_since, now),
            ),
            else_=literal(0.0),
        ),
        "active_started_at": None,
        "waiting_since": None,
        "queued_since": None,
    }


def _resume_reason_value(status: str) -> str:
    if status == RunStatus.WAITING_FOR_APPROVAL.value:
        return "approval"
    if status == RunStatus.WAITING_FOR_INPUT.value:
        return "input"
    if status == RunStatus.WAITING_FOR_CHILDREN.value:
        return "children"
    return "resume"


@dataclass(frozen=True)
class _RowView:
    """Flat view of one ``runs`` row for the shared summary builder."""

    run_id: str
    status: str
    question: str
    stack_name: str
    workspace_id: str | None
    mode: str
    agent_overrides: dict[str, Any]
    created_at: float
    started_at: float | None
    finished_at: float | None
    segment_count: int
    current_segment_id: str | None
    queued_since: float | None
    active_started_at: float | None
    active_seconds: float
    waiting_seconds: float
    queued_seconds: float
    waiting_since: float | None
    snapshot: dict[str, Any]
    error: dict[str, Any] | None
    kind: str = "standard"
    parent_run_id: str | None = None
    root_run_id: str | None = None
    session_id: str | None = None
    origin_key: str | None = None
    #: Internal work profile of a role child, lifted like ``origin_key``.
    work_profile: str | None = None
    cancel_requested: bool = False
    #: What the user actually asked, lifted from the durable payload.
    #: The column is clipped to keep list rows small; this never reaches
    #: a list response — only the single-run read publishes it.
    question_full: str | None = None
    #: The row's event allocator: the sequence of the last event this run
    #: emitted. It travels in the summary so a client holding both the
    #: summary and the event stream can tell which of the two is ahead.
    event_seq: int = 0


@dataclass(frozen=True)
class ClaimedRun:
    """Result of a successful worker claim on a queued run."""

    run_id: str
    tenant_id: str
    attempt: int
    request_payload: dict[str, Any]
    workspace_id: str | None = None
    kind: str = "standard"
    # Persisted attribution of the submitter, so the worker can meter
    # the run against the right quota subject without a live principal.
    created_by_user_id: uuid.UUID | None = None
    created_by_tenant_id: str | None = None
    execution_actor_user_id: uuid.UUID | None = None
    execution_scopes: tuple[str, ...] = ()
    #: The execution segment this claim runs.
    segment_id: str | None = None
    #: Where the segment's progress goes: the run's tenant, its ancestors on the locked path, whether it is incognito.
    progress_route: ProgressRoute | None = None
    previous_budget: dict[str, Any] | None = None
    queued_at: float | None = None
    """Start of the queue interval this claim closed. A running takeover has none."""


def _never_claimed(row: Mapping[str, Any]) -> bool:
    """Whether a locked run row never ran: no claim, so no checkpoint thread."""
    return int(row.get("attempt") or 0) == 0

class PostgresRunStore(DurableJobStoreBase):
    """Durable run registry with the in-memory store's public surface.

    Args:
        engine: Async engine OWNED by this store, whose connections live on
            the process loop.
        app_role: Restricted database role assumed per transaction
            (``SET LOCAL ROLE``) so forced RLS applies.
        queue: Job queue for worker dispatch; ``None`` keeps execution
            ownership in this process. The claim-mode worker deliberately
            leaves this ``None`` because it claims through
            :class:`WorkerLoop`.
        dispatch_queue: Optional external queue used only for submissions,
            resumes, and child-triggered parent wakes. Defaults to *queue*;
            the claim-mode worker passes Valkey here while keeping *queue*
            ``None`` so ownership/fencing semantics do not change.
        max_concurrent: In-process execution slots (no-queue mode) and
            part of the queue-saturation formula.
        max_queue_size: Waiting-run bound; exceeding it with all slots
            busy rejects submissions (HTTP 429 upstream).
        completed_ttl_seconds: Retention for terminal runs; the sweep
            deletes older rows (events cascade).
        incognito_ttl_seconds: Retention for terminal incognito knowledge
            runs; the same sweep deletes them after this shorter window,
            and every read hides them from its end on.
        worker_id: Identity stamped into ``claimed_by`` for runs this
            process executes or fences.
        audit: Optional audit sink; visibility denials are persisted
            here in addition to the operator log line. The in-memory
            store deliberately logs denials only: it is sync/threaded,
            the audit sink is async.
        recover_orphans: Whether this instance runs the restart sweep,
            which fails every open row a previous process created,
            parked ones included. ``None`` infers from ``queue``
            (no-queue single API process sweeps, queue mode never); the
            queue-backed WORKER passes an explicit ``False`` because its
            ``queue=None`` is claim-mode wiring and stream reclaim owns
            crash recovery there.
        lease_seconds: How long a claim keeps its run alive without a
            renewal. Only the worker process sets it: its loop renews the
            lease with every heartbeat. ``None`` (the API process): its
            claims hold no lease.

    Tenancy: run rows live in the single deployment tenant
    (``default``) at the RLS layer — exactly like the in-memory store,
    per-user visibility is the ``(created_by_user_id, created_by_tenant_id)``
    predicate, never the row tenant.
    """

    _dispatch_thread_prefix = "inqtrix-run"
    _job_kind = "Native run"

    def __init__(
        self,
        *,
        engine: "AsyncEngine",
        app_role: str,
        queue: "ValkeyRunQueue | None" = None,
        dispatch_queue: "ValkeyRunQueue | None" = None,
        max_concurrent: int,
        max_queue_size: int,
        completed_ttl_seconds: int,
        worker_id: str,
        audit: "AuditSink | None" = None,
        waiting_ttl_seconds: float = 7 * 24 * 3600.0,
        queued_ttl_seconds: float = 2 * 3600.0,
        max_concurrent_per_user: int | None = None,
        lane_weights: tuple[int, int, int] = DEFAULT_LANE_WEIGHTS,
        restrict_to_workspace_members: bool = False,
        sharing_enabled: bool = True,
        recover_orphans: bool | None = None,
        audit_service_starts: bool = True,
        checkpoint_cleanup: CheckpointCleanup | None = None,
        incognito_ttl_seconds: int = RUN_INCOGNITO_RETENTION_SECONDS,
        lease_seconds: float | None = None,
    ) -> None:
        # Validate BEFORE super().__init__ adopts the engine — a config
        # error must not leak it.
        if float(waiting_ttl_seconds) <= 0:
            raise ValueError(
                f"waiting_ttl_seconds must be > 0, got {waiting_ttl_seconds}"
            )
        if float(queued_ttl_seconds) <= 0:
            raise ValueError(
                f"queued_ttl_seconds must be > 0, got {queued_ttl_seconds}"
            )
        # The engine/session/dispatch plumbing lives in
        # DurableJobStoreBase; this store adds only its sizing,
        # retention, and audit state.
        super().__init__(
            engine=engine,
            app_role=app_role,
            worker_id=worker_id,
            queue=queue,
            recover_orphans=recover_orphans,
            lease_seconds=lease_seconds,
        )
        self.budget_ledger_factory = partial(
            PostgresBudgetLedger, factory=self._session_factory, tenant_id=DEFAULT_TENANT, app_role=self._app_role,
        )
        self.budget_transitions: BudgetTransitions | None = None
        self._max_concurrent = max_concurrent
        self._dispatch_queue = dispatch_queue if dispatch_queue is not None else queue
        self._max_queue_size = max_queue_size
        self._completed_ttl_seconds = completed_ttl_seconds
        self._incognito_ttl_seconds = incognito_ttl_seconds
        self._audit = audit
        self._audit_service_starts = bool(audit_service_starts)
        self._checkpoint_cleanup = checkpoint_cleanup
        self._waiting_ttl_seconds = float(waiting_ttl_seconds)
        self._queued_ttl_seconds = float(queued_ttl_seconds)
        self._sharing_enabled = sharing_enabled
        self._max_concurrent_per_user = max_concurrent_per_user
        self._schedule = LaneSchedule(lane_weights)
        self._restrict_to_workspace_members = restrict_to_workspace_members
        # TTL-swept waiting run ids, handed over from the cleanup
        # transaction once it committed; _release_swept_locals() then
        # releases their retained no-queue closures.
        self._swept_waiting: SimpleQueue[str] = SimpleQueue()
        # Parents flipped waiting_for_children -> queued by a child's
        # terminal write (or the park-time self-heal). Same handoff
        # pattern as _swept_waiting: the transaction only records the id
        # post-commit, the operation dispatches it afterwards in
        # _dispatch_woken_parents().
        self._parents_to_wake: SimpleQueue[str] = SimpleQueue()
        # Child cascades of runs that ended on their own path (failure, time
        # out, restart, lost authority, binding end, a cancel landing):
        # (run id, its status, its subtree) once the transaction committed;
        # _dispatch_woken_parents() projects them into local work handles.
        self._cascades: SimpleQueue[tuple[str, str, tuple[str, ...]]] = SimpleQueue()
        # The tail that feeds the live viewers of this store's runs in this process.
        self._tail = TailHub(self._read_events_after, job_kind=self._job_kind)

    async def astart(self) -> None:
        """Make orphans of the previous process terminal before the first client read.

        Without a queue worker every open run an earlier process created
        ends here, a parked one's included: the recovery step runs once,
        then the sweep. A failure loses nothing: the flag clears only once
        a sweep committed, so the recovery step retries it on its clock, at
        most every ``_RESTART_SWEEP_RETRY_SECONDS``, and the lost-execution
        fence still catches queued and running orphans meanwhile; startup
        gains no new hard dependency.
        """
        if not self._sweep_orphans:
            return
        try:
            await self.arecover()
            await self.asweep()
        except Exception:  # noqa: BLE001 — the periodic sweep retries
            log.warning(
                "Startup cleanup failed; the periodic sweep retries it.",
                exc_info=True,
            )

    start = bridge_to_loop(astart)

    async def _release_swept_locals(self) -> None:
        """Apply post-commit handoffs produced by a sweep or an expiry pass.

        The transaction records swept ids and parents to wake only
        from SQLAlchemy's ``after_commit`` hook. The caller may
        therefore safely release retained closures and dispatch resumed
        parents without observing state that later rolls back.
        """
        swept: list[str] = []
        while True:
            try:
                swept.append(self._swept_waiting.get_nowait())
            except Empty:
                break
        if swept:
            with self._lock:
                for run_id in swept:
                    local = self._local.pop(run_id, None)
                    if local is not None:
                        local.cancel_event.set()
                        local.work = None
        await self._dispatch_woken_parents()

    def _register_post_commit_handoffs(
        self,
        session: "AsyncSession",
        *,
        wait: tuple[str, str, float, float, Mapping[str, Any]] | None = None,
        swept_run_ids: Sequence[str] = (),
        woken_parent_ids: Sequence[str] = (),
        cascades: Sequence[tuple[str, str, tuple[str, ...]]] = (),
    ) -> None:
        """Publish a transaction's local side effects only after it commits.

        Swept waits release their retained closures, woken parents dispatch,
        child cascades (run id, its status, its subtree) signal the local
        work handles of the runs they ended or asked to stop. A transaction
        that rolls back publishes nothing.
        """
        if not swept_run_ids and not woken_parent_ids and not cascades and wait is None:
            return
        sync_session = session.sync_session
        pending = sync_session.info.setdefault(
            _POST_COMMIT_HANDOFF_KEY,
            {
                "swept": [],
                "parents": [],
                "cascades": [],
                "registered": False,
            },
        )
        pending["swept"].extend(swept_run_ids)
        pending["parents"].extend(woken_parent_ids)
        pending["cascades"].extend(cascades)
        if wait is not None:
            pending.setdefault("waits", []).append(wait)
        if pending["registered"]:
            return
        pending["registered"] = True

        @event.listens_for(sync_session, "after_commit", once=True)
        def _publish(committed_session: Any) -> None:
            committed = committed_session.info.pop(_POST_COMMIT_HANDOFF_KEY, {})
            for interval in committed.get("waits", ()):
                record_run_wait(*interval)
            for run_id in committed.get("swept", ()):
                self._swept_waiting.put(run_id)
            for parent_id in committed.get("parents", ()):
                self._parents_to_wake.put(parent_id)
            for cascade in committed.get("cascades", ()):
                self._cascades.put(cascade)

    async def _dispatch_woken_parents(self, *, kick: bool = True) -> None:
        """Dispatch parents whose last child's terminal write woke them.

        Also drains the committed child cascades first — every
        terminal-landing mutator passes through here, making it the
        ONE chokepoint where committed cascades project into local
        handles.

        The DB rows already flipped ``waiting_for_children -> queued``
        inside the child's terminal transaction (or the park-time
        self-heal); this performs the mode-appropriate dispatch outside
        that transaction.

        Queue mode enqueues a fresh dispatch message (any worker resumes
        from payload + checkpoint); a lost enqueue is healed by the
        reconciler, exactly like :meth:`resume_run`. No-queue mode
        re-appends the retained closure, honoring the park handshake —
        and a parent whose closure is gone (process restarted while
        parked) is logged loudly: it cannot resume in-process and ends
        through the restart sweep or the lost-execution fence, never
        silently. ``kick=False`` is for the dispatcher's own claim: the
        dispatcher starts what this re-appends in its own loop, and
        kicking it from inside would wait on itself.
        """
        self._drain_cascades()
        requeued = False
        while True:
            try:
                parent_id = self._parents_to_wake.get_nowait()
            except Empty:
                break
            if self._dispatch_queue is not None:
                try:
                    await self._dispatch_queue.enqueue(
                        run_id=parent_id, tenant_id=DEFAULT_TENANT, lane=TierLane.CONTINUATION,
                    )
                except Exception:  # noqa: BLE001 — row committed; reconciler heals
                    log.warning(
                        "Child-completion dispatch for parent run %s could not be sent;"
                        " the reconciler will retry.",
                        parent_id,
                        exc_info=True,
                    )
                continue
            with self._lock:
                local = self._local.get(parent_id)
                if local is None or local.work is None:
                    log.warning(
                        "Parent run %s was woken by its children, but no execution "
                        "remains after a restart in no-queue mode; the run cannot "
                        "resume.",
                        parent_id,
                    )
                    continue
                if local.park_in_flight:
                    local.resume_requested = True
                else:
                    local.parked = False
                    self._pending.append(parent_id)
                    requeued = True
        if requeued and kick:
            await self._dispatch_now()

    # -- public surface (RunStore parity) -------------------------------- #

    async def asubmit(
        self,
        *,
        question: str,
        stack_name: str,
        work: RunWork,
        mode: str,
        workflow_contract: int,
        agent_overrides: dict[str, Any] | None = None,
        workspace_id: str | None = None,
        created_by_user_id: uuid.UUID | None = None,
        created_by_tenant_id: str | None = None,
        execution_scopes: frozenset[str] = frozenset(),
        request_payload: dict[str, Any] | None = None,
        kind: str = "standard",
        parent_run_id: str | None = None,
        root_run_id: str | None = None,
        expected_parent_attempt: int | None = None,
        session_id: str | None = None,
        origin_key: str | None = None,
        child_batch_size: int = 1,
        root_budget: RootBudget | None = None,
        run_quota: RunQuota | None = None,
        followup: Followup | None = None,
    ) -> dict[str, Any]:
        """Persist one queued run, then dispatch locally or enqueue.

        ``origin_key`` needs no column here: the run service embeds it
        into ``request_payload["body"]`` and the row view lifts it back
        out for summaries.

        With ``expected_parent_attempt`` set, a new agent child is created
        only while its parent row is running, not stopping and at that
        attempt, checked under the parent's path lock.

        Raises:
            RunQueueFull: When the waiting queue is full and every
                execution slot is busy (queue-mode counts are
                cluster-wide via the database).
            RunAttemptFenced: The parent is no longer that attempt's to
                write; no child was created.
        """
        # Best-effort fence before admission (bounded by grace +
        # throttle): a lost execution should stop holding a concurrency
        # slot against new submissions within that window.
        await self._expire_lost_executions()
        durable_payload = dict(request_payload or {})
        # Carry the submitter's trace context in the run row (W3C
        # traceparent): the queue message stays (run_id, tenant_id), the
        # worker extracts from the row — one trace across the boundary.
        inject_traceparent(durable_payload)
        if origin_key:
            body = dict(durable_payload.get("body") or {})
            body["origin_key"] = origin_key
            durable_payload["body"] = body
        summary, created = await self._submit_db(
            followup=followup,
            child_batch_size=child_batch_size,
            root_budget=root_budget,
            run_quota=run_quota,
            tenant_id=DEFAULT_TENANT,
            question=clipped_question(question),
            stack_name=stack_name,
            agent_overrides=dict(agent_overrides or {}),
            mode=mode,
            workflow_contract=workflow_contract,
            workspace_id=workspace_id,
            created_by_user_id=created_by_user_id,
            created_by_tenant_id=created_by_tenant_id,
            execution_actor_user_id=created_by_user_id,
            execution_scopes=sorted(execution_scopes),
            request_payload=durable_payload or None,
            kind=kind,
            parent_run_id=parent_run_id,
            root_run_id=root_run_id,
            expected_parent_attempt=expected_parent_attempt,
            session_id=session_id,
            # The retention sweep's index of the flag the run service
            # put into the request; written once, never updated.
            incognito=incognito_request(durable_payload),
        )
        await self._release_swept_locals()
        if not created:
            return summary
        run_id = summary["run_id"]
        lane = lane_for(root_budget.tier if root_budget else mode, continuing=parent_run_id is not None)
        if self._dispatch_queue is not None:
            try:
                await self._dispatch_queue.enqueue(run_id=run_id, tenant_id=DEFAULT_TENANT, lane=lane)
            except Exception:  # noqa: BLE001 — row is committed; visible
                # The run row is the source of truth: the worker
                # reconciler re-dispatches stale queued rows, so a
                # broker blip must not turn an accepted run into a 500.
                log.warning(
                    "Dispatch message for run %s could not be sent; the reconciler will"
                    " retry.",
                    run_id,
                    exc_info=True,
                )
        else:
            with self._lock:
                self._local[run_id] = _LocalJob(work=work, lane=lane)
                self._pending.append(run_id)
            await self._dispatch_now()
        return summary

    submit = bridge_to_loop(asubmit)

    async def aimport_completed_run(
        self,
        *,
        source_run_id: str,
        question: str,
        stack_name: str,
        result: dict[str, Any],
        mode: str,
        status: str = "completed",
        agent_overrides: dict[str, Any] | None = None,
        snapshot: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
        created_at: float | None = None,
        workspace_id: str | None = None,
        created_by_user_id: uuid.UUID | None = None,
        created_by_tenant_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist an already-terminal imported run durably. See the port.

        Never queues or dispatches — the row is written terminal in one shot.

        Raises:
            ValueError: When *status* is not a terminal status.
        """
        if status not in _TERMINAL_VALUES:
            raise ValueError(
                f"import_completed_run requires a terminal status, got {status!r}"
            )
        source_run_id = source_run_id.strip()
        if not source_run_id:
            raise ValueError("source_run_id must not be empty")
        if len(source_run_id) > 255:
            raise ValueError("source_run_id must not exceed 255 characters")
        return await self._import_completed_run_db(
            tenant_id=DEFAULT_TENANT,
            source_run_id=source_run_id,
            question=clipped_question(question),
            stack_name=stack_name,
            result=result,
            status=status,
            mode=mode,
            agent_overrides=dict(agent_overrides or {}),
            snapshot=dict(snapshot or {}),
            error=dict(error) if error else None,
            created_at=created_at,
            workspace_id=workspace_id,
            created_by_user_id=created_by_user_id,
            created_by_tenant_id=created_by_tenant_id,
        )

    import_completed_run = bridge_to_loop(aimport_completed_run)

    async def aget(
        self,
        run_id: str,
        *,
        workspace_id: str | None = None,
        visible_to: "UserContext | None" = None,
    ) -> dict[str, Any]:
        """Return a public summary for *run_id*; like every read, it leaves expiry and retention to the sweep."""
        return await self._summary_db(run_id, workspace_id, visible_to)

    get = bridge_to_loop(aget)

    async def alist(
        self,
        *,
        workspace_id: str | None = None,
        visible_to: "UserContext | None" = None,
    ) -> list[dict[str, Any]]:
        """Return public summaries, newest first (unbounded)."""
        return await self._list_db(workspace_id, visible_to)

    list = bridge_to_loop(alist)

    async def alist_session_runs(
        self,
        session_id: str,
        *,
        visible_to: "UserContext | None" = None,
    ) -> list[dict[str, Any]]:
        """Visible summaries of one agent session, oldest first."""
        return await self._list_session_runs_db(session_id, visible_to)

    list_session_runs = bridge_to_loop(alist_session_runs)

    async def asession_owners(self, session_id: str) -> set[tuple[str | None, str | None]]:
        """Return every recorded owner identity for ``session_id``."""
        return await self._session_owners_db(session_id)

    session_owners = bridge_to_loop(asession_owners)

    async def adelete_agent_session_aggregate(
        self,
        session_id: str,
        *,
        tenant_id: str,
        requester_user_id: uuid.UUID | None,
        workspace_id: str | None,
        run_ids: tuple[str, ...],
    ) -> None:
        """Remove the fenced run lineage and every run-owned child row."""

        await self._delete_session_aggregate(
            session_id,
            session_kind="agent",
            tenant_id=tenant_id,
            requester_user_id=requester_user_id,
            workspace_id=workspace_id,
            run_ids=run_ids,
        )

    delete_agent_session_aggregate = bridge_to_loop(adelete_agent_session_aggregate)

    async def adelete_knowledge_session_aggregate(
        self,
        session_id: str,
        *,
        tenant_id: str,
        requester_user_id: uuid.UUID | None,
        workspace_id: str | None,
        run_ids: tuple[str, ...],
    ) -> None:
        """Remove the fenced Knowledge runs and every run-owned child row."""

        await self._delete_session_aggregate(
            session_id,
            session_kind="knowledge",
            tenant_id=tenant_id,
            requester_user_id=requester_user_id,
            workspace_id=workspace_id,
            run_ids=run_ids,
        )

    delete_knowledge_session_aggregate = bridge_to_loop(adelete_knowledge_session_aggregate)

    async def _delete_session_aggregate(
        self,
        session_id: str,
        *,
        session_kind: str,
        tenant_id: str,
        requester_user_id: uuid.UUID | None,
        workspace_id: str | None,
        run_ids: tuple[str, ...],
    ) -> None:
        with self._lock:
            for run_id in run_ids:
                local = self._local.get(run_id)
                if local is not None:
                    local.cancel_event.set()
        await self._delete_session_aggregate_db(
            session_id,
            session_kind=session_kind,
            tenant_id=tenant_id,
            requester_user_id=requester_user_id,
            workspace_id=workspace_id,
            run_ids=run_ids,
        )
        await self._release_swept_locals()

    async def aprepare_agent_session_aggregate_deletion(
        self,
        session_id: str,
        *,
        tenant_id: str,
        requester_user_id: uuid.UUID | None,
        workspace_id: str | None,
        run_ids: tuple[str, ...],
    ) -> None:
        """Request cancellation and prove no worker can still checkpoint.

        Running work receives a durable cancel request and this attempt stops
        visibly. A retry may remove checkpoints only after every run reached a
        terminal state, preventing a late worker checkpoint from surviving the
        session deletion.
        """

        await self._prepare_session_aggregate_deletion(
            session_id,
            session_kind="agent",
            tenant_id=tenant_id,
            requester_user_id=requester_user_id,
            workspace_id=workspace_id,
            run_ids=run_ids,
        )

    prepare_agent_session_aggregate_deletion = bridge_to_loop(aprepare_agent_session_aggregate_deletion)

    async def aprepare_knowledge_session_aggregate_deletion(
        self,
        session_id: str,
        *,
        tenant_id: str,
        requester_user_id: uuid.UUID | None,
        workspace_id: str | None,
        run_ids: tuple[str, ...],
    ) -> None:
        """Fence saved Knowledge runs before their session is removed."""

        await self._prepare_session_aggregate_deletion(
            session_id,
            session_kind="knowledge",
            tenant_id=tenant_id,
            requester_user_id=requester_user_id,
            workspace_id=workspace_id,
            run_ids=run_ids,
        )

    prepare_knowledge_session_aggregate_deletion = bridge_to_loop(aprepare_knowledge_session_aggregate_deletion)

    async def _prepare_session_aggregate_deletion(
        self,
        session_id: str,
        *,
        session_kind: str,
        tenant_id: str,
        requester_user_id: uuid.UUID | None,
        workspace_id: str | None,
        run_ids: tuple[str, ...],
    ) -> None:
        remaining = await self._prepare_session_aggregate_deletion_db(
            session_id,
            session_kind=session_kind,
            tenant_id=tenant_id,
            requester_user_id=requester_user_id,
            workspace_id=workspace_id,
            run_ids=run_ids,
        )
        with self._lock:
            for run_id in run_ids:
                local = self._local.get(run_id)
                if local is not None:
                    local.cancel_event.set()
        if remaining:
            raise RuntimeError(
                f"{session_kind} session runs are still stopping; "
                "retry deletion after they finish"
            )

    async def _prepare_session_aggregate_deletion_db(
        self,
        session_id: str,
        *,
        session_kind: str,
        tenant_id: str,
        requester_user_id: uuid.UUID | None,
        workspace_id: str | None,
        run_ids: tuple[str, ...],
    ) -> tuple[str, ...]:
        expected = tuple(dict.fromkeys(run_ids))
        if not expected:
            return ()
        async with self._session(tenant_id) as session:
            rows = (
                (
                    await session.execute(
                        select(
                            runs.c.run_id,
                            runs.c.session_id,
                            runs.c.root_run_id,
                            runs.c.mode,
                            runs.c.kind,
                            runs.c.created_by_tenant_id,
                            runs.c.created_by_user_id,
                            runs.c.workspace_id,
                            runs.c.status,
                            runs.c.waiting_since,
                        )
                        .where(
                            runs.c.tenant_id == tenant_id,
                            runs.c.run_id.in_(expected),
                        )
                        .order_by(runs.c.created_at, runs.c.run_id)
                        .with_for_update()
                    )
                )
                .mappings()
                .all()
            )
            session_roots = {
                str(row["run_id"]) for row in rows if row["session_id"] == session_id
            }
            for row in rows:
                if (
                    row["created_by_tenant_id"] not in (None, tenant_id)
                    or row["created_by_user_id"] != requester_user_id
                    or row["workspace_id"] != workspace_id
                ):
                    raise RuntimeError(
                        f"{session_kind} session contains a run outside its owner scope"
                    )
                if session_kind == "agent":
                    if (
                        row["session_id"] != session_id
                        and row["root_run_id"] not in session_roots
                    ):
                        raise RuntimeError(
                            "agent session contains an unrelated run lineage"
                        )
                elif (
                    row["session_id"] != session_id
                    or row["mode"] != "knowledge"
                    or row["kind"] != "standard"
                ):
                    raise RuntimeError(
                        "knowledge session contains an unrelated run"
                    )
                if row["status"] not in _TERMINAL_VALUES:
                    await self._cancel_row_db(
                        session,
                        str(row["run_id"]),
                        tenant_id,
                        str(row["status"]), row["waiting_since"],
                        cascade_reason="session_deleting",
                    )
            remaining = tuple(
                (
                    await session.execute(
                        select(runs.c.run_id).where(
                            runs.c.tenant_id == tenant_id,
                            runs.c.run_id.in_(expected),
                            runs.c.status.not_in(_TERMINAL_VALUES),
                        )
                    )
                ).scalars()
            )
            return remaining

    async def _delete_session_aggregate_db(
        self,
        session_id: str,
        *,
        session_kind: str,
        tenant_id: str,
        requester_user_id: uuid.UUID | None,
        workspace_id: str | None,
        run_ids: tuple[str, ...],
    ) -> None:
        expected = tuple(dict.fromkeys(run_ids))
        async with self._session(tenant_id) as session:
            current_session_ids = set(
                (
                    await session.execute(
                        select(runs.c.run_id).where(
                            runs.c.tenant_id == tenant_id,
                            runs.c.session_id == session_id,
                        )
                    )
                ).scalars()
            )
            if not current_session_ids.issubset(set(expected)):
                raise RuntimeError(
                    f"{session_kind} session gained a run after its deletion fence"
                )
            rows = (
                (
                    await session.execute(
                        select(
                            runs.c.run_id,
                            runs.c.session_id,
                            runs.c.root_run_id,
                            runs.c.mode,
                            runs.c.kind,
                            runs.c.created_by_tenant_id,
                            runs.c.created_by_user_id,
                            runs.c.workspace_id,
                            runs.c.status,
                        ).where(runs.c.run_id.in_(expected))
                    )
                )
                .mappings()
                .all()
                if expected
                else []
            )
            for row in rows:
                if (
                    row["created_by_tenant_id"] not in (None, tenant_id)
                    or row["created_by_user_id"] != requester_user_id
                    or row["workspace_id"] != workspace_id
                ):
                    raise RuntimeError(
                        f"{session_kind} session contains a run outside its owner scope"
                    )
                if session_kind == "agent":
                    if (
                        row["session_id"] != session_id
                        and row["root_run_id"] not in current_session_ids
                    ):
                        raise RuntimeError(
                            "agent session contains an unrelated run lineage"
                        )
                elif (
                    row["session_id"] != session_id
                    or row["mode"] != "knowledge"
                    or row["kind"] != "standard"
                ):
                    raise RuntimeError(
                        "knowledge session contains an unrelated run"
                    )
                if row["status"] not in _TERMINAL_VALUES:
                    raise RuntimeError(
                        f"{session_kind} session run is still active "
                        "after its deletion fence"
                    )
            present_ids = tuple(row["run_id"] for row in rows)
            if not present_ids:
                return
            await session.execute(
                delete(agent_memory_candidates).where(
                    agent_memory_candidates.c.tenant_id == tenant_id,
                    agent_memory_candidates.c.user_id == requester_user_id,
                    agent_memory_candidates.c.source_run_id.in_(present_ids),
                )
            )
            await session.execute(
                delete(agent_feedback).where(
                    agent_feedback.c.tenant_id == tenant_id,
                    agent_feedback.c.user_id == requester_user_id,
                    agent_feedback.c.run_id.in_(present_ids),
                )
            )
            for row in rows:
                run_id = str(row["run_id"])
                recipients = await revoke_resource_shares(
                    session,
                    tenant_id=tenant_id,
                    resource_type="run",
                    resource_id=run_id,
                    revoked_by_user_id=requester_user_id,
                )
                await append_resource_effects(
                    session,
                    tenant_id=tenant_id,
                    actor_user_id=requester_user_id,
                    owner_user_id=row["created_by_user_id"],
                    action="run.deleted",
                    resource_type="run",
                    resource_id=run_id,
                    scope="runs",
                    additional_targets=recipients,
                )
            await session.execute(
                delete(runs).where(
                    runs.c.tenant_id == tenant_id,
                    runs.c.run_id.in_(present_ids),
                )
            )

    async def aagent_session_residuals(
        self,
        session_id: str,
        *,
        tenant_id: str,
        requester_user_id: uuid.UUID | None,
        workspace_id: str | None,
        run_ids: tuple[str, ...],
    ) -> dict[str, int]:
        return await self._session_aggregate_residuals(
            session_id,
            tenant_id=tenant_id,
            requester_user_id=requester_user_id,
            workspace_id=workspace_id,
            run_ids=run_ids,
        )

    agent_session_residuals = bridge_to_loop(aagent_session_residuals)

    async def aknowledge_session_residuals(
        self,
        session_id: str,
        *,
        tenant_id: str,
        requester_user_id: uuid.UUID | None,
        workspace_id: str | None,
        run_ids: tuple[str, ...],
    ) -> dict[str, int]:
        return await self._session_aggregate_residuals(
            session_id,
            tenant_id=tenant_id,
            requester_user_id=requester_user_id,
            workspace_id=workspace_id,
            run_ids=run_ids,
        )

    knowledge_session_residuals = bridge_to_loop(aknowledge_session_residuals)

    async def _session_aggregate_residuals(
        self,
        session_id: str,
        *,
        tenant_id: str,
        requester_user_id: uuid.UUID | None,
        workspace_id: str | None,
        run_ids: tuple[str, ...],
    ) -> dict[str, int]:
        del workspace_id
        return await self._session_aggregate_residuals_db(
            session_id,
            tenant_id=tenant_id,
            requester_user_id=requester_user_id,
            run_ids=run_ids,
        )

    async def _session_aggregate_residuals_db(
        self,
        session_id: str,
        *,
        tenant_id: str,
        requester_user_id: uuid.UUID | None,
        run_ids: tuple[str, ...],
    ) -> dict[str, int]:
        ids = tuple(dict.fromkeys(run_ids))
        async with self._session(tenant_id) as session:

            async def count(table, condition) -> int:
                return int(
                    await session.scalar(
                        select(func.count()).select_from(table).where(condition)
                    )
                    or 0
                )

            false_condition = false()
            run_condition = runs.c.run_id.in_(ids) if ids else false_condition
            controls = (
                ("events", run_events, run_events.c.run_id),
                ("plans", run_plans, run_plans.c.run_id),
                ("tasks", run_plan_tasks, run_plan_tasks.c.run_id),
                ("approvals", run_approvals, run_approvals.c.run_id),
                ("clarifications", run_clarifications, run_clarifications.c.run_id),
            )
            residuals = {
                "runs": await count(
                    runs,
                    or_(runs.c.session_id == session_id, run_condition),
                ),
                "artifacts": await count(
                    run_artifacts,
                    or_(
                        run_artifacts.c.session_id == session_id,
                        run_artifacts.c.run_id.in_(ids) if ids else false_condition,
                    ),
                ),
                "memory_candidates": await count(
                    agent_memory_candidates,
                    and_(
                        agent_memory_candidates.c.tenant_id == tenant_id,
                        agent_memory_candidates.c.user_id == requester_user_id,
                        (
                            agent_memory_candidates.c.source_run_id.in_(ids)
                            if ids
                            else false_condition
                        ),
                    ),
                ),
                "feedback": await count(
                    agent_feedback,
                    and_(
                        agent_feedback.c.tenant_id == tenant_id,
                        agent_feedback.c.user_id == requester_user_id,
                        agent_feedback.c.run_id.in_(ids) if ids else false_condition,
                    ),
                ),
                "shares": await count(
                    resource_shares,
                    and_(
                        resource_shares.c.tenant_id == tenant_id,
                        resource_shares.c.resource_type == "run",
                        (
                            resource_shares.c.resource_id.in_(ids)
                            if ids
                            else false_condition
                        ),
                        # Deletion ends a share by revoking it and keeps the
                        # row, so only a share still in force is residue.
                        resource_shares.c.revoked_at.is_(None),
                    ),
                ),
            }
            for name, table, column in controls:
                residuals[name] = await count(
                    table, column.in_(ids) if ids else false_condition
                )
            return residuals

    async def _session_owners_db(
        self, session_id: str
    ) -> set[tuple[str | None, str | None]]:
        async with self._session(DEFAULT_TENANT) as session:
            rows = (
                await session.execute(
                    select(
                        runs.c.created_by_tenant_id,
                        runs.c.created_by_user_id,
                    )
                    .where(runs.c.session_id == session_id)
                    .distinct()
                )
            ).all()
            return {(row[0], row[1]) for row in rows}

    async def _list_session_runs_db(
        self,
        session_id: str,
        visible_to: "UserContext | None",
    ) -> list[dict[str, Any]]:
        # Owner-only by the port contract: an agent session is a per-owner
        # surface, so an accepted share never adds a foreign run to it.
        async with self._session(DEFAULT_TENANT) as session:
            query = (
                _summary_select()
                .where(runs.c.session_id == session_id)
                .where(
                    and_(
                        runs.c.created_by_user_id == visible_to.principal.user_id,
                        runs.c.created_by_tenant_id
                        == visible_to.principal.tenant_id,
                    )
                    if visible_to is not None
                    else runs.c.created_by_user_id.is_(None)
                )
                .order_by(runs.c.created_at.asc(), runs.c.run_id.asc())
            )
            rows = (await session.execute(query)).mappings().all()
            return [
                build_run_summary(
                    _summary_view(row),
                    queue_position=None,
                    access=_access_annotation(
                        None, owner_user_id=row["created_by_user_id"]
                    ),
                )
                for row in rows
            ]

    async def alist_page(
        self,
        *,
        limit: int,
        after: tuple[float, str] | None = None,
        workspace_id: str | None = None,
        visible_to: "UserContext | None" = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """One keyset page of visible summaries + the next cursor.

        Bounded read for the HTTP list endpoint (2.2): the durable table
        is 90-day-retained, so an active user's history is otherwise
        materialised whole on every poll. Keyed on the existing
        ``ix_runs_tenant_created_id`` (created_at, run_id) index.
        """
        return await self._list_page_db(workspace_id, visible_to, limit, after)

    list_page = bridge_to_loop(alist_page)

    async def ametrics_snapshot(self) -> RunStoreMetrics:
        """Current QUEUED/RUNNING counts for the ``/metrics`` collector.

        ``capacity`` is ``None``: in the durable topology the worker
        fleet owns the execution slots, not this API process, so there is
        no single in-process ceiling to report.
        """
        return await self._metrics_snapshot_db()

    metrics_snapshot = bridge_to_loop(ametrics_snapshot)

    async def _metrics_snapshot_db(self) -> RunStoreMetrics:
        from inqtrix.storage.budget_orm import run_budget_accounts as accounts

        continuing = or_(runs.c.started_at.isnot(None), runs.c.parent_run_id.isnot(None))
        tier = func.coalesce(accounts.c.tier, runs.c.mode)
        async with self._session(DEFAULT_TENANT) as session:
            rows = await session.execute(
                select(runs.c.status, tier, continuing, func.count()).select_from(runs)
                .outerjoin(accounts, and_(accounts.c.tenant_id == runs.c.tenant_id, accounts.c.run_id == runs.c.run_id,
                                           runs.c.status == RunStatus.QUEUED.value))
                .where(runs.c.status.in_(_CLAIM_STATUSES))
                .group_by(runs.c.status, tier, continuing)
            )
        active = 0
        waiting = Counter()
        for status, profile, priority, count in rows:
            if status == RunStatus.RUNNING.value:
                active += count
            else:
                waiting[lane_for(profile, continuing=priority)] += count
        return RunStoreMetrics(by_lane=dict(waiting), active=active, capacity=None)

    async def aowner_user_id(self, run_id: str) -> uuid.UUID | None:
        """The run's creator regardless of visibility (share layer)."""
        return await self._owner_user_id_db(run_id)

    owner_user_id = bridge_to_loop(aowner_user_id)

    async def ashare_facts(self, run_ids: Sequence[str]) -> dict[str, ShareFacts]:
        """Creator and question of each listed run regardless of visibility
        (share layer), in one read; unknown runs are absent."""
        return await self._share_facts_db(sorted(set(run_ids)))

    share_facts = bridge_to_loop(ashare_facts)

    async def aevents_snapshot(
        self, run_id: str, *, after: int = 0
    ) -> list[dict[str, Any]]:
        """Durable event rows for the admin run drawer (visibility-free).

        Authorization happens at the instance-admin boundary before this
        lookup (``owner_user_id`` precedent). Row shape matches the
        owner SSE replay: ``{type, run_id, sequence, created_at, data}``.
        """
        return await self._read_events_after(DEFAULT_TENANT, run_id, int(after), None)

    events_snapshot = bridge_to_loop(aevents_snapshot)

    async def atrace_id(self, run_id: str) -> str | None:
        """Latest ``inqtrix.run.trace`` event's trace id (admin surface).

        Not visibility-gated — authorization happens at the instance-
        admin boundary before this lookup (``owner_user_id`` precedent).
        Targeted query: long runs carry thousands of event rows and this
        needs exactly one of them.
        """
        return await self._trace_id_db(run_id)

    trace_id = bridge_to_loop(atrace_id)

    async def aattempt_markers(self, run_id: str) -> list[dict[str, Any]]:
        """The attempt markers of the run's calls that are not idempotent, oldest first.

        One targeted read where the run's events are written: every run row stands under the
        store's default tenant (:meth:`asubmit`), whatever tenant the actor of a segment has, and
        an event takes the tenant of its row. A resumed segment counts the markers to name the
        attempt of each call; read under the actor's tenant they would be hidden, and a call that
        is not idempotent would run again.
        """
        async with self._session(DEFAULT_TENANT) as session:
            rows = await session.execute(
                select(run_events.c.data)
                .where(run_events.c.run_id == run_id, run_events.c.type == TOOL_ATTEMPT_EVENT)
                .order_by(run_events.c.sequence)
            )
            return [dict(row[0] or {}) for row in rows]

    attempt_markers = bridge_to_loop(aattempt_markers)

    async def _trace_id_db(self, run_id: str) -> str | None:
        async with self._session(DEFAULT_TENANT) as session:
            rows = await session.execute(
                select(run_events.c.data)
                .where(
                    run_events.c.run_id == run_id,
                    run_events.c.type == RUN_TRACE_EVENT,
                )
                .order_by(run_events.c.sequence.desc())
                .limit(1)
            )
            row = rows.first()
        if row is None:
            return None
        value = str((row[0] or {}).get("trace_id") or "")
        return value or None

    async def aexecution_request_body(self, run_id: str) -> dict[str, Any]:
        """Return the run's persisted execution body without exposing it."""
        return await self._execution_request_body_db(run_id)

    execution_request_body = bridge_to_loop(aexecution_request_body)

    async def _execution_request_body_db(self, run_id: str) -> dict[str, Any]:
        async with self._session(DEFAULT_TENANT) as session:
            row = (
                await session.execute(
                    select(runs.c.request_payload).where(runs.c.run_id == run_id)
                )
            ).first()
        if row is None:
            raise RunNotFound(run_id)
        payload = row[0] or {}
        if not isinstance(payload, dict):
            raise RuntimeError("Persisted run request payload is invalid.")
        body = payload.get("body")
        if body is None:
            return {}
        if not isinstance(body, dict):
            raise RuntimeError("Persisted run request body is invalid.")
        return dict(body)

    async def asource_request_body(self, run_id: str, *, visible_to, workspace_id=None) -> dict[str, Any]:
        """Read source provenance using an owner-authorized storage statement."""
        return await self._source_request_body_db(run_id, visible_to, workspace_id)

    source_request_body = bridge_to_loop(asource_request_body)

    async def _source_request_body_db(self, run_id, visible_to, workspace_id):
        async with self._denials_audited(visible_to), self._session(DEFAULT_TENANT) as session:
            row, shared = await self._visible_row_db(session, run_id, workspace_id, visible_to)
            if shared is not None:
                raise RunNotFound(run_id)
            body = (row["request_payload"] or {}).get("body") or {}
            if not isinstance(body, dict):
                raise RuntimeError("Persisted run request body is invalid.")
            return dict(body)

    async def asource_run_catalogue(self, session_id: str, *, visible_to, workspace_id=None) -> list[dict[str, Any]]:
        """Discover originals without loading results or complete requests."""
        return await self._source_run_catalogue_db(session_id, visible_to, workspace_id)

    source_run_catalogue = bridge_to_loop(asource_run_catalogue)

    async def _source_run_catalogue_db(self, session_id, visible_to, workspace_id):
        async with self._session(DEFAULT_TENANT) as session:
            query = select(runs.c.run_id, runs.c.question, runs.c.kind, runs.c.mode,
                           runs.c.status, runs.c.created_at).where(runs.c.session_id == session_id)
            # An internal role run is no conversation source.
            query = query.where(func.coalesce(func.json_extract_path_text(
                runs.c.request_payload, "body", "work_profile"), "") == "")
            query = query.where(
                and_(runs.c.created_by_user_id == visible_to.principal.user_id,
                     runs.c.created_by_tenant_id == visible_to.principal.tenant_id)
                if visible_to is not None else runs.c.created_by_user_id.is_(None)
            )
            if workspace_id is not None:
                query = query.where(runs.c.workspace_id == workspace_id)
            rows = (await session.execute(query.order_by(runs.c.created_at, runs.c.run_id))).mappings().all()
            return [dict(row) for row in rows]

    async def asource_origins_visible(self, run_ids: list[str], *, visible_to, owner_only: bool = False) -> bool:
        """Check current source grants in bounded metadata-only batches."""
        return await self._source_origins_visible_db(run_ids, visible_to, owner_only)

    source_origins_visible = bridge_to_loop(asource_origins_visible)

    async def _source_origins_visible_db(self, run_ids, visible_to, owner_only):
        ids = sorted(set(run_ids))
        if not ids:
            return True
        async with self._session(DEFAULT_TENANT) as session:
            for start in range(0, len(ids), 500):
                batch = ids[start:start + 500]
                query = self._apply_run_visibility(
                    select(runs.c.run_id).where(runs.c.run_id.in_(batch)), None, visible_to,
                )
                if owner_only:
                    query = query.where(
                        and_(runs.c.created_by_user_id == visible_to.principal.user_id,
                             runs.c.created_by_tenant_id == visible_to.principal.tenant_id)
                        if visible_to is not None else runs.c.created_by_user_id.is_(None)
                    )
                found = set((await session.execute(query)).scalars().all())
                if found != set(batch):
                    return False
        return True

    async def aexecution_principal(
        self,
        run_id: str,
        *,
        fallback: Principal | None = None,
    ) -> Principal | None:
        """Reconstruct the persisted actor for an in-process segment."""
        row = await self._execution_authority_db(run_id)
        actor_user_id, tenant_id, scopes = row
        if actor_user_id is None:
            return fallback
        return Principal(
            user_id=uuid.UUID(str(actor_user_id)),
            kind="oidc_session",
            tenant_id=tenant_id or DEFAULT_TENANT,
            role="member",
            scopes=frozenset(scopes or ()),
        )

    execution_principal = bridge_to_loop(aexecution_principal)

    async def atotal_elapsed_seconds(self, run_id: str) -> float:
        """Return worker-visible wall time from the internal run row."""

        return await self._total_elapsed_seconds_db(run_id)

    total_elapsed_seconds = bridge_to_loop(atotal_elapsed_seconds)

    async def acheck_execution_authority(self, run_id: str) -> None:
        """Assert the persisted actor still has live edit access."""
        try:
            await self._check_execution_authority_db(run_id)
        except RunNotFound as exc:
            raise AuthorizationRevoked(
                "run execution authority is missing or revoked"
            ) from exc

    check_execution_authority = bridge_to_loop(acheck_execution_authority)

    async def _execution_authority_db(
        self, run_id: str
    ) -> tuple[uuid.UUID | None, str | None, tuple[str, ...]]:
        async with self._session(DEFAULT_TENANT) as session:
            pointer = (
                await session.execute(
                    select(
                        runs.c.root_run_id,
                        runs.c.execution_actor_user_id,
                        runs.c.created_by_tenant_id,
                        runs.c.execution_scopes,
                    ).where(runs.c.run_id == run_id)
                )
            ).first()
            if pointer is None:
                raise RunNotFound(run_id)
            authority_run_id = str(pointer[0] or run_id)
            if authority_run_id == run_id:
                row = pointer[1:]
            else:
                row = (
                    await session.execute(
                        select(
                            runs.c.execution_actor_user_id,
                            runs.c.created_by_tenant_id,
                            runs.c.execution_scopes,
                        ).where(runs.c.run_id == authority_run_id)
                    )
                ).first()
                if row is None:
                    raise RunNotFound(run_id)
        return row[0], row[1], tuple(row[2] or ())

    async def _probe_run_path_db(
        self,
        session: "AsyncSession",
        run_id: str,
    ) -> list[dict[str, Any]]:
        """Read one immutable target-to-root lineage without taking locks."""
        chain: list[dict[str, Any]] = []
        current_id = run_id
        seen: set[str] = set()
        canonical_root_id: str | None = None
        while True:
            if current_id in seen or len(seen) >= 64:
                raise RunNotFound(run_id)
            seen.add(current_id)
            row = (
                (await session.execute(select(runs).where(runs.c.run_id == current_id)))
                .mappings()
                .first()
            )
            if row is None:
                raise RunNotFound(run_id)
            snapshot = dict(row)
            chain.append(snapshot)
            row_root_id = str(snapshot["root_run_id"] or snapshot["run_id"])
            if canonical_root_id is None:
                canonical_root_id = row_root_id
            if row_root_id != canonical_root_id:
                raise RunNotFound(run_id)
            if str(snapshot["run_id"]) == canonical_root_id:
                break
            parent_run_id = snapshot["parent_run_id"]
            if not parent_run_id:
                raise RunNotFound(run_id)
            current_id = str(parent_run_id)
        return chain

    async def _lock_probed_run_path_db(
        self,
        session: "AsyncSession",
        *,
        run_id: str,
        chain: list[dict[str, Any]],
        skip_locked: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
        """Lock a previously probed lineage in canonical root-to-leaf order.

        With *skip_locked* a root another transaction holds is not waited
        for: the lineage counts as not found.
        """
        locked_path: list[dict[str, Any]] = []
        for expected in reversed(chain):
            locked = (
                (
                    await session.execute(
                        select(runs)
                        .where(runs.c.run_id == expected["run_id"])
                        .with_for_update(skip_locked=skip_locked and not locked_path)
                    )
                )
                .mappings()
                .first()
            )
            if locked is None:
                raise RunNotFound(run_id)
            locked_row = dict(locked)
            if (
                locked_row["root_run_id"] != expected["root_run_id"]
                or locked_row["parent_run_id"] != expected["parent_run_id"]
            ):
                raise RunNotFound(run_id)
            locked_path.append(locked_row)
        return locked_path[-1], locked_path[0], locked_path

    async def _lock_execution_path_db(
        self,
        session: "AsyncSession",
        run_id: str,
        *,
        actor_user_id: uuid.UUID | None = None,
        use_execution_actor: bool = True,
    ) -> LockedRunPath:
        """Lock one run lineage root-to-leaf and resolve root authority.

        Every execution mutation uses this order. A share revoke locks the
        same canonical root/share pair, so either the mutation commits before
        the revoke or it observes the revoke and cannot persist output.
        """
        path, _ancestors = await self._lock_execution_lineage_db(
            session, run_id, actor_user_id=actor_user_id, use_execution_actor=use_execution_actor
        )
        return path

    async def _lock_execution_lineage_db(
        self,
        session: "AsyncSession",
        run_id: str,
        *,
        actor_user_id: uuid.UUID | None = None,
        use_execution_actor: bool = True,
    ) -> tuple[LockedRunPath, tuple[str, ...]]:
        """:meth:`_lock_execution_path_db`, and the run's ancestors on the locked path, the parent first."""
        chain = await self._probe_run_path_db(session, run_id)

        root_probe = chain[-1]
        resolved_actor_user_id = (
            root_probe["execution_actor_user_id"]
            if use_execution_actor
            else actor_user_id
        )
        access = await lock_resource_access(
            session,
            tenant_id=str(root_probe["tenant_id"]),
            actor_user_id=resolved_actor_user_id,
            resource_type="run",
            resource_table=runs,
            id_column=runs.c.run_id,
            resource_id=str(root_probe["run_id"]),
            owner_column=runs.c.created_by_user_id,
            minimum=SharePermission.EDIT,
            restrict_to_workspace_members=self._restrict_to_workspace_members,
            sharing_enabled=self._sharing_enabled,
        )

        target, root, locked_path = await self._lock_probed_run_path_db(
            session, run_id=run_id, chain=chain
        )
        authority_consistent = all(
            item["execution_actor_user_id"] == root["execution_actor_user_id"]
            and item["created_by_user_id"] == root["created_by_user_id"]
            and item["created_by_tenant_id"] == root["created_by_tenant_id"]
            for item in locked_path
        )
        authority_consistent = (
            authority_consistent
            and root["execution_actor_user_id"] == root_probe["execution_actor_user_id"]
        )
        if not authority_consistent:
            access = None
        ancestors = tuple(str(item["run_id"]) for item in reversed(locked_path[:-1]))
        return LockedRunPath(target, root, access), ancestors

    async def _lock_system_run_path_db(
        self,
        session: "AsyncSession",
        run_id: str,
        *,
        skip_locked: bool = False,
    ) -> LockedRunPath:
        """Lock lineage for retention/recovery without user authorization (``access`` stays ``None``).

        Raises:
            RunNotFound: The lineage is gone or, with *skip_locked*, its root
                is held by another transaction (a second sweep): a later pass
                takes it.
        """
        chain = await self._probe_run_path_db(session, run_id)
        target, root, _locked_path = await self._lock_probed_run_path_db(
            session, run_id=run_id, chain=chain, skip_locked=skip_locked
        )
        return LockedRunPath(target, root, None)

    async def _lock_run_subtree_db(
        self,
        session: "AsyncSession",
        run_id: str,
        *,
        for_update: bool = True,
    ) -> list[dict[str, Any]]:
        """Lock one already lineage-locked subtree in root-to-leaf order; without *for_update*, only read it."""
        descendants = (
            select(
                runs.c.run_id,
                literal(0).label("depth"),
            )
            .where(runs.c.run_id == run_id)
            .cte("locked_run_subtree", recursive=True)
        )
        descendants = descendants.union_all(
            select(
                runs.c.run_id,
                (descendants.c.depth + 1).label("depth"),
            ).join(
                descendants,
                runs.c.parent_run_id == descendants.c.run_id,
            )
        )
        query = (
            select(runs)
            .join(
                descendants,
                descendants.c.run_id == runs.c.run_id,
            )
            .order_by(descendants.c.depth, runs.c.run_id)
        )
        if for_update:
            query = query.with_for_update(of=runs)
        return [dict(row) for row in (await session.execute(query)).mappings()]

    async def _check_execution_authority_db(self, run_id: str) -> None:
        async with self._session(DEFAULT_TENANT) as session:
            _target, _root, access = await self._lock_execution_path_db(session, run_id)
            if access is None:
                raise RunNotFound(run_id)

    async def _owner_user_id_db(self, run_id: str) -> uuid.UUID | None:
        async with self._session("default") as session:
            row = (
                await session.execute(
                    select(runs.c.created_by_user_id).where(runs.c.run_id == run_id)
                )
            ).first()
        return row[0] if row is not None else None

    async def atitle(self, run_id: str) -> str | None:
        """The run's question as a share-surface title, regardless of
        visibility — a pending-share recipient must see it to decide. ``None``
        when the run no longer exists, so the inbox skips it."""
        return await self._title_db(run_id)

    title = bridge_to_loop(atitle)

    async def _share_facts_db(self, run_ids: list[str]) -> dict[str, ShareFacts]:
        if not run_ids:
            return {}
        async with self._session("default") as session:
            rows = (
                await session.execute(
                    select(
                        runs.c.run_id, runs.c.created_by_user_id, runs.c.question
                    ).where(
                        runs.c.run_id
                        == any_(bindparam("run_ids", run_ids, type_=ARRAY(Text)))
                    )
                )
            ).all()
        return {
            row.run_id: ShareFacts(
                owner_user_id=row.created_by_user_id, title=row.question
            )
            for row in rows
        }

    async def _title_db(self, run_id: str) -> str | None:
        async with self._session("default") as session:
            row = (
                await session.execute(
                    select(runs.c.question).where(runs.c.run_id == run_id)
                )
            ).first()
        return row[0] if row is not None else None

    async def _delete_db(
        self,
        run_id: str,
        workspace_id: str | None,
        requester_user_id: uuid.UUID | None,
    ) -> None:
        """Delete one terminal run tree; its checkpoint threads go first, outside every lock and transaction.

        The gate runs twice: once to learn the tree, its transaction ended
        before the checkpoint store is called, and once more under its locks
        in the transaction that deletes the rows. A failed cleanup keeps the
        rows for a retry; a terminal tree admits no new run, so both passes
        see the same tree.
        """
        subtree = await self._deletable_tree_db(run_id, workspace_id, requester_user_id, remove=False)
        await self._cleanup_checkpoints(subtree)
        await self._deletable_tree_db(run_id, workspace_id, requester_user_id, remove=True)

    async def _cleanup_checkpoints(self, subtree: Sequence[Mapping[str, Any]]) -> None:
        """Delete the checkpoint threads of *subtree*'s runs; the caller holds no lock and no transaction.

        Raises:
            RunCleanupFailed: A thread could not be deleted; its rows stay for a retry.
        """
        if self._checkpoint_cleanup is None:
            return
        for child in subtree:
            await self._checkpoint_cleanup(
                child["run_id"], child["mode"], never_claimed=_never_claimed(child)
            )

    async def _deletable_tree_db(
        self,
        run_id: str,
        workspace_id: str | None,
        requester_user_id: uuid.UUID | None,
        *,
        remove: bool,
    ) -> list[dict[str, Any]]:
        """The gate of a user's delete (owner, workspace, a terminal tree) and the tree; with *remove*, the delete."""
        async with self._session(DEFAULT_TENANT) as session:
            access = await lock_resource_access(
                session,
                tenant_id=DEFAULT_TENANT,
                actor_user_id=requester_user_id,
                resource_type="run",
                resource_table=runs,
                id_column=runs.c.run_id,
                resource_id=run_id,
                owner_column=runs.c.created_by_user_id,
                minimum=SharePermission.EDIT,
                restrict_to_workspace_members=self._restrict_to_workspace_members,
                sharing_enabled=self._sharing_enabled,
                owner_only=True,
            )
            if access is None:
                log_authorization_denial(
                    log,
                    action="delete",
                    principal_kind=None,
                    actor_user_id=requester_user_id,
                    tenant_id=DEFAULT_TENANT,
                    resource_type="run",
                    resource_id=run_id,
                )
                raise RunNotFound(run_id)
            row = (
                (await session.execute(select(runs).where(runs.c.run_id == run_id)))
                .mappings()
                .first()
            )
            if row is None:
                raise RunNotFound(run_id)
            if not _workspace_matches_row(row, workspace_id):
                raise RunNotFound(run_id)
            if row["status"] not in {status.value for status in TERMINAL_RUN_STATUSES}:
                raise RunActive(run_id)
            # Parent/root foreign keys cascade through descendants: the whole
            # tree is terminal, or nothing of it is deleted.
            subtree = await self._lock_run_subtree_db(session, run_id)
            if any(child["status"] not in _TERMINAL_VALUES for child in subtree):
                raise RunActive(run_id)
            if not remove:
                return subtree
            recipients = await revoke_resource_shares(
                session,
                tenant_id=row["tenant_id"],
                resource_type="run",
                resource_id=run_id,
                revoked_by_user_id=requester_user_id,
            )
            await append_resource_effects(
                session,
                tenant_id=row["tenant_id"],
                actor_user_id=requester_user_id,
                owner_user_id=access.owner_user_id,
                action="run.deleted",
                resource_type="run",
                resource_id=run_id,
                scope="runs",
                additional_targets=recipients,
            )
            if row["kind"] == "agent" and row["session_id"]:
                # Losing the most recent predecessor also ends siblings addressed to
                # older roots. A later manual success must never revive this chain.
                sid = row["session_id"]
                previous = await session.scalar(select(agent_sessions.c.followup_after_run_id).where(
                    agent_sessions.c.tenant_id == row["tenant_id"], agent_sessions.c.id == sid,
                ).with_for_update())
                affected = await session.execute(update(agent_inputs).where(
                    agent_inputs.c.tenant_id == row["tenant_id"], agent_inputs.c.session_id == sid,
                    agent_inputs.c.state == "pending", agent_inputs.c.hold_reason.is_(None),
                    or_(agent_inputs.c.target_run_id == run_id,
                        and_(previous == run_id, agent_inputs.c.delivery == "next_turn")),
                ).values(hold_reason="no_confirmed_predecessor"))
                if affected.rowcount and access.owner_user_id is not None:
                    await append_user_invalidation(
                        session, tenant_id=row["tenant_id"], target_user_id=access.owner_user_id,
                        scope="agent_inputs", resource_type="agent_session", resource_id=sid,
                    )
            await session.execute(delete(runs).where(runs.c.run_id == run_id))
            return subtree

    async def aresult(
        self,
        run_id: str,
        *,
        workspace_id: str | None = None,
        visible_to: "UserContext | None" = None,
    ) -> dict[str, Any]:
        """Return the stored result payload for a completed run."""
        return await self._result_db(run_id, workspace_id, visible_to)

    result = bridge_to_loop(aresult)

    async def acancel(
        self,
        run_id: str,
        *,
        workspace_id: str | None = None,
        visible_to: "UserContext | None" = None,
    ) -> dict[str, Any]:
        """Request cancellation for a queued or running run.

        Queued runs transition to ``cancelled`` immediately (guarded —
        a concurrent worker claim wins or loses atomically); running
        runs get ``cancel_requested`` set, observed by the executing
        process at the next graph node boundary.
        """
        summary, _affected = await self.acancel_tree(
            run_id,
            workspace_id=workspace_id,
            visible_to=visible_to,
        )
        return summary

    cancel = bridge_to_loop(acancel)

    async def acancel_tree(
        self,
        run_id: str,
        *,
        workspace_id: str | None = None,
        visible_to: "UserContext | None" = None,
    ) -> tuple[dict[str, Any], tuple[str, ...]]:
        """Cancel one durable run tree and expose the committed affected ids."""
        summary, cascaded_children = await self._cancel_db(run_id, workspace_id, visible_to)
        await self._release_swept_locals()
        self._apply_cancelled_locals(
            run_id,
            str(summary["status"]),
            (run_id, *cascaded_children),
        )
        return summary, (run_id, *cascaded_children)

    cancel_tree = bridge_to_loop(acancel_tree)

    async def aauthorized_control_write(
        self,
        run_id: str,
        *,
        workspace_id: str | None = None,
        visible_to: "UserContext | None" = None,
        control_write: Any,
    ) -> Any:
        """Apply one control-table write under live root authorization."""
        result = await self._authorized_control_write_db(
            run_id,
            workspace_id,
            visible_to,
            control_write,
        )
        await self._release_swept_locals()
        return result

    authorized_control_write = bridge_to_loop(aauthorized_control_write)

    def _drain_cascades(self) -> None:
        """Project committed child cascades into local handles.

        Second half of the ``_cascades`` handoff: a transaction publishes a
        cascade only once it committed (``_register_post_commit_handoffs``);
        every operation that can end a run drains here.
        """
        while True:
            try:
                run_id, status, subtree = self._cascades.get_nowait()
            except Empty:
                return
            self._apply_cancelled_locals(run_id, status, subtree)

    def _apply_cancelled_locals(
        self,
        root_run_id: str,
        root_status: str,
        affected_ids: tuple[str, ...],
    ) -> None:
        """Project committed durable cancellation into local work handles."""
        with self._lock:
            for cancelled_id in affected_ids:
                local = self._local.get(cancelled_id)
                if local is None:
                    continue
                local.cancel_event.set()
                if (
                    cancelled_id == root_run_id
                    and root_status != RunStatus.CANCELLED.value
                ):
                    # Root is running: the executing worker observes
                    # the cancel event and its finally cleans up.
                    continue
                was_pending = True
                try:
                    self._pending.remove(cancelled_id)
                except ValueError:
                    was_pending = False
                local.work = None
                if was_pending or local.parked:
                    # Nothing executes this run (queued locally or
                    # parked waiting) — no worker finally will release
                    # the retained closure, so do it here.
                    self._local.pop(cancelled_id, None)

    def bind_checkpoint_cleanup(self, cleanup: CheckpointCleanup) -> None:
        """The bound cleanup owns the external cache, never run authorization."""
        self._checkpoint_cleanup = cleanup

    async def asweep(self) -> None:
        """One pass of the store's maintenance; the API process runs it on a clock, no read runs any of it.

        In one transaction what expired (the waiting and queued TTL, the
        stuck-run failsafe) with its post-commit handoffs, then what retention
        lets go, batch by batch (:meth:`_sweep_retained_runs`): the ordinary
        window, then the short incognito one. The recovery step is not part
        of it: it keeps a clock of its own (:meth:`arecover`), so its failure
        never costs a pass its retention.
        """
        async with self._session(DEFAULT_TENANT) as session:
            await self._expire_db(session)
        await self._release_swept_locals()
        now = time.time()
        await self._sweep_retained_runs(
            runs.c.status.in_(_TERMINAL_VALUES),
            runs.c.finished_at.isnot(None),
            runs.c.finished_at < now - self._completed_ttl_seconds,
        )
        await self._sweep_retained_runs(self._incognito_expired(now))

    sweep = bridge_to_loop(asweep)

    async def arecover(self) -> None:
        """The recovery step, on a clock of its own and once at the start: a restart sweep still due, then lost executions.

        Without a reader or an open stream a run no process executes ends
        here within the interval, and its terminal event wakes an attached
        stream.
        """
        await self._recover()

    def _incognito_expired(self, now: float) -> Any:
        """An incognito run whose window after it finished has passed.

        The one predicate of the incognito window: the sweep deletes these
        rows, and every read leaves them out until it has, so the window
        holds between two sweeps as well.
        """
        return and_(
            runs.c.incognito.is_(True),
            runs.c.status.in_(_TERMINAL_VALUES),
            runs.c.finished_at.isnot(None),
            runs.c.finished_at < now - self._incognito_ttl_seconds,
        )

    async def adelete(
        self,
        run_id: str,
        *,
        workspace_id: str | None = None,
        requester_user_id: uuid.UUID | None = None,
    ) -> None:
        """Permanently remove one terminal run (owner-only).

        Mirrors the in-memory store: creator identity gates the delete (not
        share visibility), terminal-only; the ``run_events`` rows cascade
        with the parent (FK ``ondelete=CASCADE``). ``RunNotFound`` for
        unknown / non-owner / cross-namespace ids; ``RunActive`` for a
        still-active run.
        """
        await self._delete_db(run_id, workspace_id, requester_user_id)
        with self._lock:
            self._local.pop(run_id, None)
            try:
                self._pending.remove(run_id)
            except ValueError:
                pass

    delete = bridge_to_loop(adelete)

    async def asubscribe(
        self,
        run_id: str,
        *,
        workspace_id: str | None = None,
        visible_to: "UserContext | None" = None,
        stream: bool = True,
        after: int = 0,
        limit: int = EVENT_PAGE_LIMIT,
    ) -> TailSubscription:
        """Subscribe to a run's event stream with its stored replay after *after*.

        A stream of a running run joins the store's tail on the running loop once its visibility is
        checked, under the tenant of the row that passed the check, and before it reads its replay, page
        by page; its live frames come from the tail. ``stream=False`` serves a one-shot replay read (the
        JSON polling fallback): same visibility check, one page of at most *limit* events, no viewer.
        """
        joined: list[Any] = []

        def join(row: Mapping[str, Any]) -> None:
            if stream and row["status"] not in _TERMINAL_VALUES:
                joined.append(self._tail.join(TailKey(row["tenant_id"], run_id), head=int(row["event_seq"])))

        try:
            page = await self._replay_db(
                run_id, workspace_id, visible_to, after=after, limit=limit, every_page=stream, on_visible=join
            )
        except BaseException:
            for viewer in joined:
                viewer.leave()
            raise
        if page.terminal:
            for viewer in joined:
                viewer.leave()
            joined.clear()
        return TailSubscription(
            run_id,
            after=after,
            replay=page.events,
            terminal=page.terminal,
            has_more=page.has_more,
            viewer=joined[0] if joined else None,
        )

    subscribe = bridge_to_loop(asubscribe)

    async def aemit(
        self,
        run_id: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        fence_attempt: int | None = None,
    ) -> bool:
        """Append one event to the run; a snapshot it carries becomes the run's.

        With *fence_attempt* set (worker handles), events from a
        superseded attempt are dropped with a visible log instead of
        interleaving with the superseding attempt's stream. ``False``
        where the event was dropped, for that reason or because the run
        is terminal.
        """
        outcomes = await self.aflush_events(
            run_id, [PendingEvent(event_type, payload or {})], fence_attempt
        )
        return outcomes[0] is EventOutcome.LANDED

    def emit(
        self,
        run_id: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        fence_attempt: int | None = None,
    ) -> bool:
        """:meth:`aemit` for code on a thread of the transition lane."""
        outcomes = self.flush_events(
            run_id, [PendingEvent(event_type, payload or {})], fence_attempt
        )
        return outcomes[0] is EventOutcome.LANDED

    async def aflush_events(
        self,
        run_id: str,
        events: Sequence[PendingEvent],
        fence_attempt: int | None = None,
        *,
        landed: Callable[[int], None] | None = None,
    ) -> list[EventOutcome]:
        """Write *events* to the run's log in one transaction; one outcome per event.

        *landed* learns the run's newest sequence once the transaction that stored the events committed; a flush
        that stored nothing does not call it.

        Raises:
            AuthorizationRevoked: The execution authority changed; nothing is written.
        """
        if not events:
            return []
        types = ", ".join(event.event_type for event in events)
        async with self._session(DEFAULT_TENANT) as session:
            locking = time.monotonic()
            path = await self._lock_execution_path_db(session, run_id)
            lock_wait = time.monotonic() - locking
            if path.access is None:
                raise AuthorizationRevoked(
                    "run event discarded after execution authority changed"
                )
            if fence_attempt is not None:
                # Atomic fence: the sequence allocation itself carries
                # the ownership condition, so a takeover between a
                # check and the write cannot interleave zombie events.
                fenced_seq = (
                    await session.execute(
                        update(runs)
                        .where(
                            runs.c.run_id == run_id,
                            runs.c.claimed_by == self._worker_id,
                            runs.c.attempt == fence_attempt,
                        )
                        .values(event_seq=runs.c.event_seq + 0)
                        .returning(runs.c.event_seq)
                    )
                ).scalar_one_or_none()
                if fenced_seq is None:
                    log.warning(
                        "Events %s for run %s discarded; the run now belongs to another "
                        "worker attempt.",
                        types,
                        run_id,
                    )
                    return [EventOutcome.SUPERSEDED] * len(events)
            status = str(path.target["status"])
            if status in _TERMINAL_VALUES:
                # The log's ends-terminal invariant is what stops SSE
                # streams; post-terminal signals are dropped LOUDLY
                # (memory parity) — finished-run clients reconcile via
                # the REST reads.
                log.warning(
                    "Events %s for run %s discarded: the run is already terminal (%s), "
                    "and the event log ends with the terminal event.",
                    types,
                    run_id,
                    status,
                )
                return [EventOutcome.DROPPED_TERMINAL] * len(events)
            written = await append_events(session, path, events, status=status, project=True)
        if landed is not None and run_id in written:
            landed(written[run_id])
        metrics = active_metrics()
        if metrics is not None:
            metrics.observe_event_flush(events=len(events), lock_wait_seconds=lock_wait)
        return [EventOutcome.LANDED] * len(events)

    flush_events = bridge_to_loop(aflush_events)

    async def acomplete(
        self,
        run_id: str,
        result: dict[str, Any],
        *,
        snapshot: dict[str, Any] | None = None,
        fence_attempt: int | None = None,
        full_answer: bool = False,
    ) -> bool:
        """Store the final result and mark the run completed.

        Returns:
            ``True`` when the terminal transition landed; ``False``
            when it was absorbed (already terminal or fenced out by a
            superseding claim) — the caller must NOT ack the dispatch
            message in that case.
        """
        landed = await self._terminal_db(
            run_id,
            RunStatus.COMPLETED,
            fence_attempt=fence_attempt,
            full_answer=full_answer,
            result=dict(result),
            snapshot=dict(snapshot) if snapshot else None,
            event_builder=lambda row_snapshot: (
                RUN_COMPLETED_EVENT,
                {
                    "status": "completed",
                    "metrics": (
                        result.get("metrics")
                        if isinstance(result.get("metrics"), dict)
                        else {}
                    ),
                    "result_url": f"/v1/runs/{run_id}/result",
                    "snapshot": row_snapshot,
                },
            ),
        )
        await self._dispatch_woken_parents()
        return landed

    complete = bridge_to_loop(acomplete)

    async def afail(
        self,
        run_id: str,
        message: str,
        *,
        error_type: str = "server_error",
        meter: str | None = None,
        detail_code: str = "",
        fence_attempt: int | None = None,
    ) -> bool:
        """Mark a run failed with a sanitized error payload.

        Returns:
            ``True`` when the transition landed (see :meth:`complete`).
        """
        error = {"message": sanitize_error(message), "type": error_type}
        if meter:
            error["meter"] = meter
        if detail_code:
            error["code"] = detail_code
        landed = await self._terminal_db(
            run_id,
            RunStatus.FAILED,
            fence_attempt=fence_attempt,
            error=error,
            event_builder=lambda row_snapshot: (
                RUN_FAILED_EVENT,
                {
                    "status": "failed",
                    "error": error,
                    "snapshot": row_snapshot,
                },
            ),
        )
        await self._dispatch_woken_parents()
        return landed

    fail = bridge_to_loop(afail)

    async def amark_cancelled(
        self,
        run_id: str,
        *,
        reason: str,
        fence_attempt: int | None = None,
    ) -> bool:
        """Mark a running run cancelled after its worker observed it.

        Returns:
            ``True`` when the transition landed (see :meth:`complete`).
        """
        landed = await self._terminal_db(
            run_id,
            RunStatus.CANCELLED,
            fence_attempt=fence_attempt,
            event_builder=lambda row_snapshot: (
                RUN_CANCELLED_EVENT,
                {
                    "status": "cancelled",
                    "reason": reason,
                    "snapshot": row_snapshot,
                },
            ),
        )
        await self._dispatch_woken_parents()
        return landed

    mark_cancelled = bridge_to_loop(amark_cancelled)

    async def amark_waiting(
        self,
        run_id: str,
        *,
        status: RunStatus | str,
        fence_attempt: int | None = None,
    ) -> bool:
        """Park a RUNNING run in a waiting status (agent interrupt).

        The executing closure returns right after; the local job
        (no-queue mode) is retained by the dispatch worker so
        :meth:`resume_run` can re-dispatch the same closure. Only the
        waiting statuses are accepted, and only from RUNNING. A pending
        stop returns False so the caller can settle the segment before
        it completes the cancellation.
        """
        waiting = RunStatus(status)
        if waiting not in WAITING_RUN_STATUSES:
            raise ValueError(f"not a waiting status: {status!r}")
        with self._lock:
            local = self._local.get(run_id)
            if local is not None:
                # Pre-arm BEFORE the row becomes waiting-visible: a
                # resume racing the commit must already see the
                # in-flight flag, or it would dispatch a second worker
                # while this one is still unwinding.
                local.parked = True
                local.park_in_flight = True
        try:
            parked = await self._mark_waiting_db(run_id, waiting, fence_attempt)
        except BaseException:
            with self._lock:
                local = self._local.get(run_id)
                if local is not None:
                    local.parked = False
                    local.park_in_flight = False
            raise
        # Park-time self-heal handoff: when every child was already
        # terminal, _mark_waiting_db flipped the row straight back to
        # queued — dispatch it now (park_in_flight defers the local
        # re-dispatch to this worker's unwind, exactly like resume_run).
        await self._dispatch_woken_parents()
        if not parked:
            # A pending stop prevented the park. No resume will be scheduled.
            with self._lock:
                local = self._local.get(run_id)
                if local is not None:
                    local.parked = False
                    local.park_in_flight = False
        return parked

    mark_waiting = bridge_to_loop(amark_waiting)

    async def aresume_run(
        self,
        run_id: str,
        *,
        actor_user_id: uuid.UUID | None = None,
        execution_scopes: frozenset[str] = frozenset(),
        control_write: Any = None,
        budget_extension: BudgetExtension | None = None,
    ) -> dict[str, Any]:
        """Move a waiting run back to QUEUED and dispatch it.

        Queue mode re-enqueues (any worker resumes from the persisted
        payload/checkpoint); no-queue mode re-appends the retained local
        closure — a waiting row without one (process restarted, until
        the restart sweep ended it) fails loudly instead of hanging.

        *control_write* is the atomic control-write seam: an optional
        coroutine function ``await control_write(session)`` executed INSIDE the
        ``waiting -> queued`` transaction, right after the status CAS
        lands — the agent control store records approval/clarification
        decisions through it so a crash can never separate the decision
        from the resume. When it raises, the whole transaction (including
        the status flip) rolls back.

        Raises:
            RunNotFound: Unknown id.
            RunActive: The run is not in a waiting status, or no-queue
                mode retained no closure to re-dispatch.
            Whatever *control_write* raises (transaction rolled back).
        """
        if self._dispatch_queue is None:
            # Check the retained closure BEFORE flipping the row: a
            # queued row nothing can execute would hang until the
            # stuck-row failsafe.
            with self._lock:
                local = self._local.get(run_id)
            if local is None or local.work is None:
                # Distinguish the failure loudly, with memory-parity
                # error types: unknown id -> RunNotFound (raised by the
                # row probe), not waiting -> RunActive with the status,
                # waiting without a closure (process restarted) ->
                # RunActive naming the restart.
                current_status = await self._status_db(run_id)
                if current_status not in _WAITING_VALUES:
                    raise RunActive(
                        f"run {run_id} is not waiting " f"(status {current_status})"
                    )
                raise RunActive(
                    f"run {run_id} has no retained work to resume "
                    "(no-queue mode after a restart)"
                )
        summary = await self._resume_db(
            run_id,
            actor_user_id,
            execution_scopes,
            control_write,
            budget_extension,
        )
        await self._release_swept_locals()
        if self._dispatch_queue is not None:
            try:
                await self._dispatch_queue.enqueue(run_id=run_id, tenant_id=DEFAULT_TENANT, lane=TierLane.CONTINUATION)
            except Exception:  # noqa: BLE001 — row committed; reconciler heals
                log.warning(
                    "Resume dispatch for run %s could not be sent; the reconciler will "
                    "retry.",
                    run_id,
                    exc_info=True,
                )
            return summary
        with self._lock:
            local = self._local.get(run_id)
            if local is None or local.work is None:
                # Cancelled/TTL-swept in the window between the check
                # and the row flip — _resume_db would have raised, so
                # this is unreachable in practice; guard it anyway.
                raise RunActive(f"run {run_id} lost its work while resuming")
            if local.park_in_flight:
                # The parking worker has not unwound yet: dispatching
                # now would run the same closure on two threads. The
                # unwind performs the deferred re-dispatch.
                local.resume_requested = True
            else:
                local.parked = False
                self._pending.append(run_id)
        await self._dispatch_now()
        return summary

    resume_run = bridge_to_loop(aresume_run)

    async def achildren(self, run_id: str) -> list[dict[str, Any]]:
        """Summaries of this run's direct children, newest first.

        Authorization happens on the PARENT (the route resolves it via
        :meth:`get` first); children inherit that access.
        """
        return await self._children_db(run_id)

    children = bridge_to_loop(achildren)

    # -- worker surface --------------------------------------------------- #

    async def aclaim_for_execution(
        self,
        run_id: str,
        tenant_id: str,
        *,
        allow_takeover: bool,
        workflow_contracts: Mapping[str, int],
        restart_inputs: Mapping[str, type[BaseModel]] | None = None,
    ) -> ClaimedRun | None:
        """Atomically claim one run for execution.

        A ``running`` run is taken over only once its lease ran out, by the
        database clock: a living lease belongs to a holder that still renews
        it, whatever message arrives. The claim writes this store's lease
        (:attr:`lease_seconds`), or none.

        Args:
            run_id: Run to claim.
            tenant_id: Tenant carried in the dispatch message.
            allow_takeover: The message is a redelivery (the previous
                holder's stream entry fell silent): it also takes a
                ``running`` run that holds no lease, as a claim of the API
                process leaves it.
            restart_inputs: Input schemas for workflows without checkpoint state.
            workflow_contracts: The contract this worker carries per
                registered mode. A run is executed only under the contract
                it is bound to; a run that never ran takes the worker's.

        Returns:
            The claim with its fencing ``attempt``, or ``None`` when
            the run is terminal, missing, or running under a living lease or
            elsewhere, or when its binding ended it (an older contract with
            stored state, or a retired mode).

        Raises:
            ClaimDeferred: The personal limit blocks this queued root.
            RunBindingNewer: The run is bound to a newer contract; the
                claim rolled back.
            WorkflowUnavailable: The run's mode is not registered here;
                the claim rolled back.
        """
        claimed = await self._claim_db(
            run_id,
            tenant_id,
            allow_takeover=allow_takeover,
            workflow_contracts=workflow_contracts,
            restart_inputs=restart_inputs,
        )
        # A run the claim ended may have been a parent's last open child: the
        # woken parent goes out now, not with this process's next write.
        await self._dispatch_woken_parents()
        return claimed

    claim_for_execution = bridge_to_loop(aclaim_for_execution)

    async def arenew_leases(self, tenant_id: str, attempts: Mapping[str, int]) -> set[str]:
        """Renew the leases of the runs this worker holds, each at the attempt named in *attempts*.

        Returns:
            The runs whose lease was renewed; a run held elsewhere, at another
            attempt, no longer running, or locked by another transaction is
            left out.
        """
        return await self._renew_leases_db(
            tenant_id, attempts, key=runs.c.run_id, running=(RunStatus.RUNNING.value,)
        )

    async def astale_running(self, *, grace_seconds: float) -> list[tuple[str, str, int]]:
        """Running ``(run_id, tenant_id, attempt)`` whose lease ran out longer than *grace_seconds* ago.

        Feed of the worker's reconcile for runs whose holder died after the
        broker lost their messages: a fresh delivery takes such a run over.
        A run without a lease never appears.
        """
        return await self._expired_leases_db(
            key=runs.c.run_id, running=(RunStatus.RUNNING.value,), grace_seconds=grace_seconds
        )

    async def aend_outdated_waits(self, workflow_contracts: Mapping[str, int]) -> int:
        """End parked runs this worker could no longer resume, at once.

        A run waiting for an approval, an answer or its children, bound to an
        older contract than *workflow_contracts* names for its mode or to a
        retired mode, would only end at its next claim, after a person decided
        for nothing. It ends now as at the claim, its children with it, and its
        checkpoint goes after the commit. A newer binding or a mode missing
        from *workflow_contracts* stays parked.

        Returns:
            How many runs ended.
        """
        ended = await self._end_outdated_waits_db(workflow_contracts)
        for run_id, mode, never_claimed in ended:
            await self._delete_checkpoint_of_ended_run(
                run_id, mode, never_claimed=never_claimed
            )
        await self._release_swept_locals()
        return len(ended)

    end_outdated_waits = bridge_to_loop(aend_outdated_waits)

    async def abinding_overview(
        self,
        *,
        mode: str | None,
        below: int | None,
        above: int | None,
        limit: int,
    ) -> dict[str, Any]:
        """Open runs by binding, for the operator list (see the port)."""
        scope = [runs.c.status.notin_(_TERMINAL_VALUES)]
        if mode is not None:
            scope.append(runs.c.mode == mode)
        bounds = []
        if below is not None:
            bounds.append(runs.c.workflow_contract < below)
        if above is not None:
            bounds.append(runs.c.workflow_contract > above)
        # A running run already asked to stop counts apart: an admin cancel
        # neither offers nor asks nor audits it again.
        shown_status = case(
            (
                and_(
                    runs.c.status == RunStatus.RUNNING.value,
                    runs.c.cancel_requested.is_(True),
                ),
                literal(BINDING_ASKED_STATUS),
            ),
            else_=runs.c.status,
        )
        async with self._session(DEFAULT_TENANT) as session:
            grouped = (
                await session.execute(
                    select(
                        runs.c.mode,
                        shown_status,
                        runs.c.workflow_contract,
                        func.count(),
                    )
                    .where(*scope)
                    .group_by(runs.c.mode, shown_status, runs.c.workflow_contract)
                )
            ).all()
            listed: list[tuple[str, str, str, int]] = []
            total = 0
            if bounds:
                outside = [*scope, or_(*bounds)]
                total = int(
                    await session.scalar(
                        select(func.count()).select_from(runs).where(*outside)
                    )
                    or 0
                )
                listed = [
                    (str(row[0]), str(row[1]), str(row[2]), int(row[3]))
                    for row in (
                        await session.execute(
                            select(
                                runs.c.run_id,
                                runs.c.mode,
                                shown_status,
                                runs.c.workflow_contract,
                            )
                            .where(*outside)
                            .order_by(runs.c.created_at, runs.c.run_id)
                            .limit(limit)
                        )
                    ).all()
                ]
        return binding_overview_payload(
            {(str(row[0]), str(row[1]), int(row[2])): int(row[3]) for row in grouped},
            listed,
            total=total,
        )

    binding_overview = bridge_to_loop(abinding_overview)

    async def acancel_outside_binding(
        self,
        *,
        mode: str,
        workflow_contracts: Mapping[str, int],
        actor_user_id: uuid.UUID | None,
    ) -> dict[str, int]:
        """Cancel the open runs of *mode* this server cannot run (see the port)."""
        outcome, trees = await self._cancel_outside_binding_db(
            mode=mode,
            workflow_contracts=workflow_contracts,
            actor_user_id=actor_user_id,
        )
        await self._release_swept_locals()
        for run_id, status, affected in trees:
            self._apply_cancelled_locals(run_id, status, affected)
        return outcome

    cancel_outside_binding = bridge_to_loop(acancel_outside_binding)

    async def acancel_requested_runs(self, run_ids: dict[str, str]) -> set[str]:
        """Subset of ``run_ids`` (id -> tenant) with a pending cancel."""
        return await self._cancel_requested_db(run_ids)

    cancel_requested_runs = bridge_to_loop(acancel_requested_runs)

    async def adispatch_status(self, run_id: str, tenant_id: str) -> str | None:
        """Authoritative row status for worker duplicate classification.

        This intentionally skips cleanup and caller visibility: it is a
        worker-only read under the dispatch message's tenant. ``None`` means
        the row disappeared; storage errors propagate so uncertainty never
        turns a legitimate successor into an ACK.
        """
        return await self._dispatch_status_db(run_id, tenant_id)

    dispatch_status = bridge_to_loop(adispatch_status)

    async def aqueued_dispatches(
        self, *, older_than_seconds: float = 0, run_ids: Sequence[str] | None = None,
    ) -> list[tuple[str, str, TierLane | None]]:
        """Read a single dispatch snapshot for deferred jobs or queue recovery.

        For an explicit batch, a missing row no longer waits and a missing
        lane means the actor is still at capacity. Recovery skips those
        blocked rows, except on broker rebuild when every row needs delivery.
        """
        condition = (
            runs.c.run_id.in_(run_ids) if run_ids is not None
            else func.coalesce(runs.c.queued_since, runs.c.created_at) < time.time() - older_than_seconds
        )
        async with self._session(DEFAULT_TENANT) as session:
            rows = await self._queued_capacity(session, condition)
        if run_ids is not None:
            return [(rid, tenant, lane if ready else None) for rid, tenant, ready, lane in rows]
        return [(rid, tenant, lane) for rid, tenant, ready, lane in rows if ready or older_than_seconds == 0]

    queued_dispatches = bridge_to_loop(aqueued_dispatches)

    # -- in-process execution hooks (no-queue mode) ---------------------- #

    def _make_claimed_handle(self, run_id: str, cancel_event, claimed: ClaimedRun) -> RunHandle:
        """The in-process handle names the segment, the attempt and the progress route of its claim."""
        return RunHandle(
            self,
            run_id,
            cancel_event,
            segment_id=claimed.segment_id,
            segment_attempt=claimed.attempt,
            previous_budget=claimed.previous_budget,
            progress_route=claimed.progress_route,
        )

    def _enter_execution_telemetry(
        self, stack, entity_id: str, claimed
    ) -> None:
        """Root span + log context for durable NO-QUEUE executions.

        Parity with the worker loop and the in-memory store: this is the
        third execution boundary — without it, postgres-without-workers
        runs would trace headless and their failures could never mark a
        run span (terminate_native_run marks the CURRENT span).
        """
        from inqtrix.observability.context import bind_log_context
        from inqtrix.observability.otel import run_execute_span

        stack.enter_context(
            run_execute_span(
                run_id=entity_id,
                tenant_id=str(
                    getattr(claimed, "tenant_id", "") or DEFAULT_TENANT
                ),
                attempt=int(getattr(claimed, "attempt", 1) or 1),
                payload=getattr(claimed, "request_payload", None),
            )
        )
        bind_log_context(
            run_id=entity_id,
            tenant=str(getattr(claimed, "tenant_id", "") or DEFAULT_TENANT),
        )

    async def _run_body(
        self, entity_id: str, work: RunWork, cancel_event, claimed: ClaimedRun
    ) -> bool:
        """The run body on the process loop, its terminal write retried; whether it crashed."""
        handle = self._make_claimed_handle(entity_id, cancel_event, claimed)
        crashed = False
        telemetry_stack = ExitStack()
        try:
            try:
                self._enter_execution_telemetry(telemetry_stack, entity_id, claimed)
            except Exception:  # noqa: BLE001 — telemetry never blocks a run
                log.warning("Telemetry setup for run %s failed.", entity_id, exc_info=True)
            await work(handle)
            # Auto-complete safety net, as on the transition lane: a body that
            # parked its run never auto-completes.
            if not handle.parked:
                await self._apersist_terminal_outcome(
                    entity_id, lambda: self._auto_complete_db(entity_id)
                )
        except Exception as exc:  # noqa: BLE001 — workers terminate cleanly
            crashed = True
            log.exception("run %s failed", entity_id)
            # Typed run failures, as the queue worker writes them.
            failure = exc
            await self._apersist_terminal_outcome(
                entity_id, lambda: terminate_native_run(handle, failure)
            )
        finally:
            try:
                telemetry_stack.close()
            except Exception:  # noqa: BLE001 — the handoff still runs
                log.warning("Telemetry teardown for run %s failed.", entity_id, exc_info=True)
        return crashed

    async def _auto_complete_db(self, run_id: str) -> None:
        # exclude_waiting: a work closure that parked its run (agent
        # interrupt) returns normally — the safety net must not
        # terminal-write over the parked row (memory-store parity).
        await self._terminal_db(
            run_id,
            RunStatus.COMPLETED,
            fence_attempt=None,
            warn_on_noop=False,
            exclude_waiting=True,
            event_builder=lambda row_snapshot: (
                RUN_COMPLETED_EVENT,
                {"status": "completed", "snapshot": row_snapshot},
            ),
        )
        await self._dispatch_woken_parents()

    # -- the tail's read ---------------------------------------------------- #

    async def _read_events_after(
        self, tenant_id: str, run_id: str, after: int, limit: int | None
    ) -> list[dict[str, Any]]:
        """The stored events of a run after *after*, at most *limit*: the read of the store's tail and of the admin drawer.

        A lost run reaches an attached stream through the recovery step
        (:meth:`arecover`): its terminal event wakes the tail.
        """
        async with self._session(tenant_id) as session:
            return await self._fetch_events(session, run_id, after, limit)

    # -- lost-execution fence (no-queue mode) ----------------------------- #

    async def _expire_lost_executions(self) -> bool:
        expired = await super()._expire_lost_executions()
        if expired:
            # Post-commit handoffs (woken parents of fenced children)
            # must dispatch immediately.
            await self._release_swept_locals()
        return expired

    async def _lost_execution_candidates_db(
        self, grace_seconds: float
    ) -> list[str]:
        async with self._session(DEFAULT_TENANT) as session:
            return list(
                (
                    await session.execute(
                        select(runs.c.run_id).where(
                            runs.c.status.in_(
                                (
                                    RunStatus.QUEUED.value,
                                    RunStatus.RUNNING.value,
                                )
                            ),
                            func.coalesce(
                                runs.c.active_started_at,
                                runs.c.queued_since,
                                runs.c.created_at,
                            )
                            < time.time() - grace_seconds,
                        )
                    )
                )
                .scalars()
                .all()
            )

    async def _expire_lost_executions_db(self, entity_ids: list[str]) -> bool:
        async with self._session(DEFAULT_TENANT) as session:
            woken = await self._recover_orphans_db(
                session,
                candidate_ids=entity_ids,
                error=_EXECUTION_LOST_ERROR,
            )
            self._register_post_commit_handoffs(
                session,
                swept_run_ids=[],
                woken_parent_ids=woken,
            )
            return True

    async def _restart_sweep_db(self) -> None:
        async with self._session(DEFAULT_TENANT) as session:
            # The flag clears once THIS transaction committed: a sweep that
            # rolls back stays due for a later pass.
            self._retire_restart_sweep_after_commit(session)
            woken = await self._recover_orphans_db(session)
            self._register_post_commit_handoffs(session, woken_parent_ids=woken)
        await self._release_swept_locals()

    # -- async database operations ----------------------------------------- #

    async def _admit_agent_child_db(
        self,
        session: "AsyncSession",
        fields: dict[str, Any],
        expected_parent_attempt: int | None = None,
    ) -> dict[str, Any] | None:
        """Canonicalize one child and serialize it against tree cancellation.

        The canonical owner, effective actor, scopes, lineage, and idempotency
        identity all come from durable parent/root state. The common
        root-to-parent lock path matches every execution mutation and cancel.
        """
        if fields.get("kind") != "agent_child":
            return None
        parent_run_id = str(fields.get("parent_run_id") or "")
        if not parent_run_id:
            raise RunParentInactive("agent child has no parent run")
        try:
            parent, root, access = await self._lock_execution_path_db(
                session, parent_run_id
            )
        except RunNotFound as exc:
            raise RunParentInactive("agent child parent or root is missing") from exc
        requested_actor_user_id = fields.get("execution_actor_user_id")
        if access is None or requested_actor_user_id != root["execution_actor_user_id"]:
            raise AuthorizationRevoked(
                "agent child admission lost root execution authority"
            )
        canonical_root_id = str(root["run_id"])

        request_body = (fields.get("request_payload") or {}).get("body") or {}
        origin_key = (
            str(request_body.get("origin_key") or "")
            if isinstance(request_body, dict)
            else ""
        )
        if origin_key:
            existing_id = (
                await session.execute(
                    select(runs.c.run_id)
                    .where(
                        runs.c.kind == "agent_child",
                        runs.c.parent_run_id == parent_run_id,
                        func.json_extract_path_text(
                            runs.c.request_payload,
                            "body",
                            "origin_key",
                        )
                        == origin_key,
                    )
                    .order_by(runs.c.created_at, runs.c.run_id)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if existing_id is not None:
                existing = await self._row_db(session, existing_id)
                position = (
                    await self._queue_position_db(session, existing.created_at)
                    if existing.status == RunStatus.QUEUED.value
                    else None
                )
                return build_run_summary(existing, queue_position=position)

        if (
            str(parent["status"]) in _TERMINAL_VALUES
            or bool(parent["cancel_requested"])
            or str(root["status"]) in _TERMINAL_VALUES
            or bool(root["cancel_requested"])
        ):
            raise RunParentInactive("agent child parent or root is no longer active")
        if expected_parent_attempt is not None:
            ensure_run_attempt(
                status=str(parent["status"]),
                attempt=int(parent["attempt"]),
                cancel_requested=bool(parent["cancel_requested"]),
                expected_attempt=expected_parent_attempt,
            )
        fields["root_run_id"] = canonical_root_id
        fields["created_by_user_id"] = root["created_by_user_id"]
        fields["created_by_tenant_id"] = root["created_by_tenant_id"]
        fields["execution_actor_user_id"] = root["execution_actor_user_id"]
        fields["execution_scopes"] = list(root["execution_scopes"] or ())
        fields["workspace_id"] = root["workspace_id"]
        fields["session_id"] = root["session_id"]
        return None

    async def _submit_db(
        self,
        *,
        tenant_id: str,
        expected_parent_attempt: int | None = None,
        child_batch_size: int = 1,
        root_budget: RootBudget | None = None,
        run_quota: RunQuota | None = None,
        followup: Followup | None = None,
        **fields: Any,
    ) -> tuple[dict[str, Any], bool]:
        async with self._session(tenant_id) as session:
            # Admission counts what expiry ends: a parked run whose wait ran
            # out still holds its agent session, a queued or stuck run a slot.
            await self._expire_db(session)
            existing = await self._admit_agent_child_db(
                session, fields, expected_parent_attempt
            )
            if existing is not None:
                return existing, False
            effective_actor_user_id = fields.get("execution_actor_user_id")
            if effective_actor_user_id is not None and not await lock_active_users(
                session,
                tenant_id=tenant_id,
                user_ids=(effective_actor_user_id,),
                exclude_erasing=followup is not None,
            ):
                raise RunNotFound("inactive submitting user")
            session_id = fields.get("session_id")
            if followup is not None:
                # The completed root precedes the session lock, as it does on input admission.
                if not followup.matches(
                    fields["kind"], fields["mode"], fields.get("parent_run_id"), session_id,
                    tenant_id, effective_actor_user_id, fields.get("workspace_id"),
                ):
                    raise RunSessionActive(str(session_id))
                previous = await session.scalar(select(runs.c.run_id).where(
                    runs.c.tenant_id == tenant_id, runs.c.run_id == followup.predecessor,
                    runs.c.session_id == session_id, runs.c.kind == "agent", runs.c.parent_run_id.is_(None),
                    runs.c.created_by_user_id.is_not_distinct_from(followup.author),
                    runs.c.workspace_id.is_not_distinct_from(followup.workspace_id),
                    runs.c.status == RunStatus.COMPLETED.value, runs.c.cancel_requested.is_(False),
                ).with_for_update())
                if previous is None:
                    raise RunSessionActive(str(session_id))
            session_table = None
            if session_id and fields.get("kind") in {"agent", "agent_child"}:
                session_table = agent_sessions
            elif (
                session_id
                and fields.get("mode") == "knowledge"
                and fields.get("kind") == "standard"
            ):
                session_table = knowledge_sessions
            if session_table is not None:
                root = fields.get("kind") == "agent" and not fields.get("parent_run_id")
                columns = [session_table.c.id]
                if root:
                    columns.append(agent_sessions.c.followup_after_run_id)
                active_session = (await session.execute(
                    select(*columns)
                    .where(
                        session_table.c.tenant_id == tenant_id,
                        session_table.c.id == session_id,
                        session_table.c.created_by_user_id.is_not_distinct_from(
                            fields.get("created_by_user_id")
                        ),
                        session_table.c.workspace_id.is_not_distinct_from(
                            fields.get("workspace_id")
                        ),
                        session_table.c.lifecycle_status == "active",
                    )
                    .with_for_update()
                )).first()
                if active_session is None:
                    raise RunSessionActive(str(session_id))
                if followup is not None and active_session.followup_after_run_id != followup.predecessor:
                    raise RunSessionActive(str(session_id))
                if root and active_session.followup_after_run_id is not None:
                    first = first_turn_id(tenant_id, session_id)
                    cleared = await session.scalar(update(agent_sessions).where(
                        agent_sessions.c.tenant_id == tenant_id, agent_sessions.c.id == session_id,
                        first == followup.row.input_id if followup else first.is_(None),
                    ).values(followup_after_run_id=None).returning(agent_sessions.c.id))
                    if cleared is None:
                        raise RunSessionActive(str(session_id))
            queued = await session.scalar(
                select(func.count())
                .select_from(runs)
                .where(runs.c.status == RunStatus.QUEUED.value)
            )
            running = await session.scalar(
                select(func.count())
                .select_from(runs)
                .where(runs.c.status == RunStatus.RUNNING.value)
            )
            if (queued or 0) >= self._max_queue_size and (
                running or 0
            ) >= self._max_concurrent:
                raise RunQueueFull("native run queue is full")
            if (
                self._max_concurrent_per_user is not None
                and fields.get("parent_run_id") is None
                and effective_actor_user_id is not None
            ):
                # Concurrent admissions may see the same count under READ COMMITTED.
                in_flight = await session.scalar(
                    select(func.count()).select_from(runs).where(
                        runs.c.execution_actor_user_id == effective_actor_user_id,
                        runs.c.parent_run_id.is_(None),
                        runs.c.status.in_(_CLAIM_STATUSES),
                    )
                )
                if (in_flight or 0) >= self._max_concurrent_per_user:
                    raise RunPerUserLimit("per-user in-flight run cap reached")

            if run_quota is not None:
                from inqtrix.storage.quota_postgres import admit_run_in

                if (run_quota.subject.tenant_id, run_quota.subject.user_id) != (tenant_id, effective_actor_user_id):
                    raise RunNotFound("invalid submitting account")
                await admit_run_in(session, run_quota, followup.charge_id if followup else None)

            # Never before this store's construction: the restart sweep
            # spares every row this process created by that bound.
            created_at = max(time.time(), self._own_rows_since)
            try:
                run_id = await self._insert_with_unique_id(
                    session,
                    tenant_id=tenant_id,
                    created_at=created_at,
                    **fields,
                )
            except IntegrityError as exc:
                if _ACTIVE_AGENT_SESSION_CONSTRAINT in str(exc.orig):
                    raise RunSessionActive(fields.get("session_id")) from exc
                raise
            if root_budget is not None:
                await insert_root(session, tenant_id, run_id, root_budget)
            elif fields.get("kind") == "agent_child" and self.budget_transitions is not None:
                await insert_child(
                    session, tenant_id, self.budget_transitions,
                    fields["root_run_id"], fields["parent_run_id"], run_id, child_batch_size,
                )
            if followup is not None:
                bound = await session.scalar(update(agent_inputs).where(
                    agent_inputs.c.input_id == followup.row.input_id,
                    agent_inputs.c.author_user_id.is_not_distinct_from(effective_actor_user_id),
                    agent_inputs.c.state == "pending",
                ).values(state="claimed", followup_run_id=run_id).returning(agent_inputs.c.input_id))
                if not bound:
                    raise RunSessionActive(str(session_id))
                if effective_actor_user_id is not None:
                    await append_user_invalidation(
                        session, tenant_id=tenant_id, target_user_id=effective_actor_user_id, scope="agent_inputs",
                        resource_type="agent_session", resource_id=session_id,
                    )
            position = await self._queue_position_db(session, created_at)
            await append_events(
                session,
                LockedRunPath.of_written_run(run_id),
                [
                    PendingEvent(
                        RUN_QUEUED_EVENT,
                        {"status": "queued", "queue_position": position},
                    )
                ],
                status=RunStatus.QUEUED.value,
                project=True,
            )
            await append_resource_effects(
                session,
                tenant_id=tenant_id,
                actor_user_id=effective_actor_user_id,
                owner_user_id=fields.get("created_by_user_id"),
                action="run.created",
                resource_type="run",
                resource_id=run_id,
                scope="runs",
            )
            row = await self._row_db(session, run_id)
            return (
                build_run_summary(
                    row,
                    queue_position=position,
                    access=_access_annotation(
                        None,
                        owner_user_id=fields.get("created_by_user_id"),
                    ),
                ),
                True,
            )

    async def _import_completed_run_db(
        self,
        *,
        tenant_id: str,
        source_run_id: str,
        question: str,
        stack_name: str,
        result: dict[str, Any],
        status: str,
        mode: str,
        agent_overrides: dict[str, Any],
        snapshot: dict[str, Any],
        error: dict[str, Any] | None,
        created_at: float | None,
        workspace_id: str | None,
        created_by_user_id: uuid.UUID | None,
        created_by_tenant_id: str | None,
    ) -> dict[str, Any]:
        now = time.time()
        values: dict[str, Any] = {
            "tenant_id": tenant_id,
            "status": status,
            "question": question,
            "stack_name": stack_name,
            "workspace_id": workspace_id,
            "mode": mode,
            "workflow_contract": IMPORTED_RUN_CONTRACT,
            "agent_overrides": agent_overrides,
            "created_by_user_id": created_by_user_id,
            "created_by_tenant_id": created_by_tenant_id,
            "source_run_id": source_run_id,
            # created_at keeps the report's original date (display/ordering);
            # started_at/finished_at = now so the durable-retention clock starts
            # at import -- an old report is not pruned on the next cleanup.
            "created_at": created_at if created_at is not None else now,
            "started_at": now,
            "finished_at": now,
            "snapshot": snapshot,
            # Only a completed run carries a result payload; failed/cancelled
            # imports keep the error, matching the live terminal transitions.
            "result": result if status == RunStatus.COMPLETED.value else None,
            "error": error,
        }
        async with self._session(tenant_id) as session:
            if created_by_user_id is not None and not await lock_active_users(
                session,
                tenant_id=tenant_id,
                user_ids=(created_by_user_id,),
            ):
                raise RunNotFound("inactive importing user")
            run_id, created = await self._insert_import_with_unique_id(
                session,
                values=values,
                tenant_id=tenant_id,
                source_run_id=source_run_id,
                created_by_user_id=created_by_user_id,
            )
            if created:
                await append_resource_effects(
                    session,
                    tenant_id=tenant_id,
                    actor_user_id=created_by_user_id,
                    owner_user_id=created_by_user_id,
                    action="run.imported",
                    resource_type="run",
                    resource_id=run_id,
                    scope="runs",
                )
            row = await self._row_db(session, run_id)
            return build_run_summary(
                row,
                queue_position=None,
                access=_access_annotation(
                    None,
                    owner_user_id=created_by_user_id,
                ),
            )

    async def _insert_import_with_unique_id(
        self,
        session: "AsyncSession",
        *,
        values: dict[str, Any],
        tenant_id: str,
        source_run_id: str,
        created_by_user_id: uuid.UUID | None,
    ) -> tuple[str, bool]:
        """Return ``(run_id, created)`` for one idempotent import."""
        user_predicate = (
            runs.c.created_by_user_id == created_by_user_id
            if created_by_user_id is not None
            else runs.c.created_by_user_id.is_(None)
        )
        for _ in range(8):
            run_id = new_run_id()
            landed = (
                await session.execute(
                    pg_insert(runs)
                    .values(run_id=run_id, **values)
                    .on_conflict_do_nothing()
                    .returning(runs.c.run_id)
                )
            ).scalar_one_or_none()
            if landed is not None:
                return run_id, True
            existing = (
                await session.execute(
                    select(runs.c.run_id)
                    .where(
                        runs.c.tenant_id == tenant_id,
                        runs.c.source_run_id == source_run_id,
                        user_predicate,
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if existing is not None:
                return str(existing), False
            log.warning("Native run id collision detected; retrying allocation.")
        raise RuntimeError("could not allocate a unique native run id")

    async def _insert_with_unique_id(
        self,
        session: "AsyncSession",
        *,
        tenant_id: str,
        created_at: float,
        **fields: Any,
    ) -> str:
        for _ in range(8):
            run_id = new_run_id()
            result = await session.execute(
                pg_insert(runs)
                .values(
                    run_id=run_id,
                    tenant_id=tenant_id,
                    status=RunStatus.QUEUED.value,
                    question=fields["question"],
                    stack_name=fields["stack_name"],
                    workspace_id=fields["workspace_id"],
                    mode=fields["mode"],
                    workflow_contract=fields["workflow_contract"],
                    agent_overrides=fields["agent_overrides"],
                    request_payload=fields["request_payload"],
                    created_by_user_id=fields["created_by_user_id"],
                    created_by_tenant_id=fields["created_by_tenant_id"],
                    execution_actor_user_id=fields["execution_actor_user_id"],
                    execution_scopes=fields["execution_scopes"],
                    kind=fields["kind"],
                    parent_run_id=fields["parent_run_id"],
                    root_run_id=fields["root_run_id"],
                    session_id=fields["session_id"],
                    incognito=fields["incognito"],
                    created_at=created_at,
                )
                .on_conflict_do_nothing(index_elements=["run_id"])
                .returning(runs.c.run_id)
            )
            if result.scalar_one_or_none() is not None:
                return run_id
            log.warning("Native run id collision detected; retrying allocation.")
        raise RuntimeError("could not allocate a unique native run id")

    async def _queue_position_db(
        self, session: "AsyncSession", created_at: float
    ) -> int:
        earlier = await session.scalar(
            select(func.count())
            .select_from(runs)
            .where(
                runs.c.status == RunStatus.QUEUED.value,
                runs.c.created_at < created_at,
            )
        )
        return int(earlier or 0) + 1

    async def _status_db(self, run_id: str) -> str:
        """Just the status string; raises ``RunNotFound`` when missing."""
        async with self._session(DEFAULT_TENANT) as session:
            status = (
                await session.execute(
                    select(runs.c.status).where(runs.c.run_id == run_id)
                )
            ).scalar_one_or_none()
            if status is None:
                raise RunNotFound(run_id)
            return status

    async def _total_elapsed_seconds_db(self, run_id: str) -> float:
        """Read timing without applying the public owner/share predicate."""

        async with self._session(DEFAULT_TENANT) as session:
            row = await self._row_db(session, run_id)
            return float(run_elapsed_seconds(row) or 0.0)

    async def _row_db(self, session: "AsyncSession", run_id: str) -> _RowView:
        row = (
            (await session.execute(select(runs).where(runs.c.run_id == run_id)))
            .mappings()
            .first()
        )
        if row is None:
            raise RunNotFound(run_id)
        return _row_view(row)

    async def _visible_row_db(
        self,
        session: "AsyncSession",
        run_id: str,
        workspace_id: str | None,
        visible_to: "UserContext | None",
        *,
        for_update: bool = False,
    ) -> tuple[Any, "SharePermission | None"]:
        """The row plus the share grant that admitted it (if any).

        Shared-in runs bypass the workspace namespace filter — they
        carry the grantor's workspace id. An incognito run past its window
        is not found, swept or not.
        """
        query = select(runs).where(
            runs.c.run_id == run_id, ~self._incognito_expired(time.time())
        )
        if for_update:
            query = query.with_for_update()
        row = (await session.execute(query)).mappings().first()
        if row is None:
            raise RunNotFound(run_id)
        if _visible_row(row, visible_to):
            if not _workspace_matches_row(row, workspace_id):
                raise RunNotFound(run_id)
            return row, None
        shared = await self._share_permission_db(
            session, row, visible_to, for_update=for_update
        )
        if shared is not None:
            return row, shared
        principal = visible_to.principal if visible_to is not None else None
        log_authorization_denial(
            log,
            action="read",
            principal_kind=principal.kind if principal is not None else None,
            actor_user_id=principal.user_id if principal is not None else None,
            tenant_id=principal.tenant_id if principal is not None else None,
            resource_type="run",
            resource_id=run_id,
        )
        raise RunAccessDenied(run_id)

    @asynccontextmanager
    async def _denials_audited(self, visible_to: "UserContext | None"):
        """Write a denied read to the audit sink once its session has closed.

        The read's session holds its pool connection while it checks
        visibility, and the audit sink opens a session of its own: recorded
        inside the read, every denial would hold two connections, and with
        the one shared pool full, concurrent denials would wait for each
        other until the pool's timeout failed them. Enter this before the
        read's session, so the session closes first.
        """
        try:
            yield
        except RunAccessDenied as denied:
            if self._audit is not None and visible_to is not None:
                await self._audit.record(
                    build_audit_entry(
                        tenant_id=visible_to.principal.tenant_id,
                        actor_user_id=visible_to.principal.user_id,
                        action="authz.denied",
                        resource_type="run",
                        resource_id=str(denied.args[0]),
                        detail={"surface": "runs"},
                        outcome="denied",
                    )
                )
            raise

    def _common_workspace_exists(
        self,
        owner_user_id: uuid.UUID,
        recipient_user_id: uuid.UUID,
    ):
        """Correlated SQL predicate for the continuous workspace boundary."""
        owner_members = workspace_members.alias("run_share_owner_members")
        recipient_members = workspace_members.alias("run_share_recipient_members")
        return exists(
            select(1)
            .select_from(
                owner_members.join(
                    recipient_members,
                    and_(
                        owner_members.c.tenant_id == recipient_members.c.tenant_id,
                        owner_members.c.workspace_id
                        == recipient_members.c.workspace_id,
                    ),
                )
            )
            .where(
                owner_members.c.tenant_id == DEFAULT_TENANT,
                owner_members.c.user_id == owner_user_id,
                recipient_members.c.user_id == recipient_user_id,
            ).correlate(runs)
        )

    def _share_permission_expr(self, tenant_id, actor):
        """Correlated accepted-share permission for list and dispatch queries."""
        if not self._sharing_enabled:
            return literal(None, type_=resource_shares.c.permission.type)
        criteria = [
            resource_shares.c.tenant_id == tenant_id,
            resource_shares.c.resource_type == "run",
            resource_shares.c.resource_id == runs.c.run_id,
            resource_shares.c.recipient_user_id == actor,
            resource_shares.c.accepted_at.isnot(None),
            resource_shares.c.revoked_at.is_(None),
        ]
        if self._restrict_to_workspace_members:
            criteria.append(
                self._common_workspace_exists(
                    runs.c.created_by_user_id, actor
                )
            )
        return (
            select(resource_shares.c.permission)
            .where(*criteria)
            .correlate(runs)
            .scalar_subquery()
        )

    async def _share_permission_db(
        self,
        session: "AsyncSession",
        row: Any,
        visible_to: "UserContext | None",
        *,
        for_update: bool,
    ) -> SharePermission | None:
        """Resolve and optionally lock the live direct share for one run."""
        if (
            not self._sharing_enabled
            or visible_to is None
            or visible_to.principal.user_id is None
            or row["created_by_user_id"] is None
        ):
            return None
        principal = visible_to.principal
        query = select(resource_shares.c.permission).where(
            resource_shares.c.tenant_id == principal.tenant_id,
            resource_shares.c.resource_type == "run",
            resource_shares.c.resource_id == row["run_id"],
            resource_shares.c.recipient_user_id == principal.user_id,
            resource_shares.c.accepted_at.isnot(None),
            resource_shares.c.revoked_at.is_(None),
        )
        if self._restrict_to_workspace_members:
            query = query.where(
                self._common_workspace_exists(
                    row["created_by_user_id"], principal.user_id
                )
            )
        if for_update:
            query = query.with_for_update()
        value = (await session.execute(query)).scalar_one_or_none()
        return SharePermission(value) if value is not None else None

    async def _summary_db(
        self,
        run_id: str,
        workspace_id: str | None,
        visible_to: "UserContext | None",
    ) -> dict[str, Any]:
        async with self._denials_audited(visible_to), self._session(DEFAULT_TENANT) as session:
            row, shared = await self._visible_row_db(
                session, run_id, workspace_id, visible_to
            )
            position = (
                await self._queue_position_db(session, row["created_at"])
                if row["status"] == RunStatus.QUEUED.value
                else None
            )
            view = _row_view(row)
            summary = build_run_summary(
                view,
                queue_position=position,
                access=_access_annotation(
                    shared, owner_user_id=row["created_by_user_id"]
                ),
            )
            # The single-run read is where the clipped question becomes
            # reachable again. Lists deliberately carry only the flag —
            # keeping them small is the reason the column is clipped at
            # all — so this key exists on THIS path and nowhere else.
            if question_was_clipped(view):
                summary["question_full"] = view.question_full
            return summary

    def _apply_run_visibility(
        self,
        query,
        workspace_id: str | None,
        visible_to: "UserContext | None",
    ):
        """Apply the owner/workspace/shared-in visibility WHERE (shared).

        The single definition of who may see a run, used by both the
        unbounded ``_list_db`` and the paginated ``_list_page_db`` so the
        two can never drift. An incognito run past its window is left out,
        swept or not.
        """
        query = query.where(~self._incognito_expired(time.time()))
        if visible_to is not None:
            shared_permission = self._share_permission_expr(visible_to.principal.tenant_id, visible_to.principal.user_id)
            owned = and_(
                runs.c.created_by_user_id == visible_to.principal.user_id,
                runs.c.created_by_tenant_id == visible_to.principal.tenant_id,
            )
            if workspace_id is not None:
                owned = and_(owned, runs.c.workspace_id == workspace_id)
            return query.add_columns(
                shared_permission.label("_share_permission")
            ).where(or_(owned, shared_permission.isnot(None)))
        query = query.add_columns(
            literal(None, type_=resource_shares.c.permission.type).label(
                "_share_permission"
            )
        ).where(runs.c.created_by_user_id.is_(None))
        if workspace_id is not None:
            return query.where(runs.c.workspace_id == workspace_id)
        return query

    async def _queue_positions_for(
        self, session: "AsyncSession", run_ids: list[str]
    ) -> dict[str, int]:
        """Global queue positions for the QUEUED rows in *run_ids*.

        ONE window-function scan over the (small, capacity-bounded) set
        of QUEUED rows, replacing the old per-row COUNT(*) N+1. Positions
        are GLOBAL (1-based over every queued run), so a queued run on a
        later page still reports its true position.
        """
        if not run_ids:
            return {}
        ranked = (
            select(
                runs.c.run_id,
                func.row_number()
                .over(order_by=(runs.c.created_at, runs.c.run_id))
                .label("position"),
            )
            .where(runs.c.status == RunStatus.QUEUED.value)
            .subquery()
        )
        rows = (
            await session.execute(
                select(ranked.c.run_id, ranked.c.position).where(
                    ranked.c.run_id.in_(run_ids)
                )
            )
        ).all()
        return {run_id: int(position) for run_id, position in rows}

    async def _list_db(
        self,
        workspace_id: str | None,
        visible_to: "UserContext | None",
    ) -> list[dict[str, Any]]:
        async with self._session(DEFAULT_TENANT) as session:
            query = self._apply_run_visibility(
                # run_id tiebreaker matches list_page's keyset order, so the
                # unbounded internal read and the paginated HTTP endpoint agree
                # on the relative order of runs sharing a created_at epoch.
                _summary_select().order_by(runs.c.created_at.desc(), runs.c.run_id.desc()),
                workspace_id,
                visible_to,
            )
            rows = (await session.execute(query)).mappings().all()
            positions = await self._queue_positions_for(
                session,
                [
                    row["run_id"]
                    for row in rows
                    if row["status"] == RunStatus.QUEUED.value
                ],
            )
            summaries = []
            for row in rows:
                shared = (
                    SharePermission(row["_share_permission"])
                    if row.get("_share_permission") is not None
                    and not _visible_row(row, visible_to)
                    else None
                )
                summaries.append(
                    build_run_summary(
                        _summary_view(row),
                        queue_position=positions.get(row["run_id"]),
                        access=_access_annotation(
                            shared,
                            owner_user_id=row["created_by_user_id"],
                        ),
                    )
                )
            return summaries

    async def _list_page_db(
        self,
        workspace_id: str | None,
        visible_to: "UserContext | None",
        limit: int,
        after: tuple[float, str] | None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        async with self._session(DEFAULT_TENANT) as session:
            query = self._apply_run_visibility(
                _summary_select(),
                workspace_id,
                visible_to,
            )
            if after is not None:
                # Keyset over the (created_at, run_id) index — the run_id
                # tiebreaker is mandatory (created_at is a float epoch and
                # collides on bulk inserts, so a created_at-only cursor
                # would skip or repeat rows).
                query = query.where(
                    tuple_(runs.c.created_at, runs.c.run_id)
                    < tuple_(after[0], after[1])
                )
            query = query.order_by(
                runs.c.created_at.desc(), runs.c.run_id.desc()
            ).limit(limit + 1)
            rows = (await session.execute(query)).mappings().all()
            window = list(rows[: limit + 1])
            page_rows = window[:limit]
            next_cursor = (
                encode_cursor(page_rows[-1]["created_at"], page_rows[-1]["run_id"])
                if len(window) > limit and page_rows
                else None
            )
            positions = await self._queue_positions_for(
                session,
                [
                    row["run_id"]
                    for row in page_rows
                    if row["status"] == RunStatus.QUEUED.value
                ],
            )
            summaries = []
            for row in page_rows:
                shared = (
                    SharePermission(row["_share_permission"])
                    if row.get("_share_permission") is not None
                    and not _visible_row(row, visible_to)
                    else None
                )
                summaries.append(
                    run_list_summary(
                        build_run_summary(
                            _summary_view(row),
                            queue_position=positions.get(row["run_id"]),
                            access=_access_annotation(
                                shared,
                                owner_user_id=row["created_by_user_id"],
                            ),
                        )
                    )
                )
            return summaries, next_cursor

    async def _result_db(
        self,
        run_id: str,
        workspace_id: str | None,
        visible_to: "UserContext | None",
    ) -> dict[str, Any]:
        async with self._denials_audited(visible_to), self._session(DEFAULT_TENANT) as session:
            row, _shared = await self._visible_row_db(
                session, run_id, workspace_id, visible_to
            )
            if row["result"] is None:
                raise RunNotFound(run_id)
            return {
                "run_id": run_id,
                "status": row["status"],
                **row["result"],
            }

    async def _authorized_control_write_db(
        self,
        run_id: str,
        workspace_id: str | None,
        visible_to: "UserContext | None",
        control_write: Any,
    ) -> Any:
        """Run a control callback in the transaction that locks the run root."""
        async with self._session(DEFAULT_TENANT) as session:
            actor_user_id = (
                visible_to.principal.user_id if visible_to is not None else None
            )
            row, _root, access = await self._lock_execution_path_db(
                session,
                run_id,
                actor_user_id=actor_user_id,
                use_execution_actor=False,
            )
            if access is None or not _workspace_matches_row(row, workspace_id):
                raise RunNotFound(run_id)
            return await control_write(session)

    async def _cancel_db(
        self,
        run_id: str,
        workspace_id: str | None,
        visible_to: "UserContext | None",
    ) -> tuple[dict[str, Any], list[str]]:
        """Cancel one run tree and return every descendant id.

        Active descendants receive the cancellation transition. Terminal
        descendants are still returned so control-row reconciliation sees
        the same complete tree as the in-memory store.
        """
        async with self._session(DEFAULT_TENANT) as session:
            actor_user_id = (
                visible_to.principal.user_id if visible_to is not None else None
            )
            row, _root, access = await self._lock_execution_path_db(
                session,
                run_id,
                actor_user_id=actor_user_id,
                use_execution_actor=False,
            )
            if access is None:
                raise RunNotFound(run_id)
            if not _workspace_matches_row(row, workspace_id):
                raise RunNotFound(run_id)
            shared = (
                SharePermission.EDIT
                if actor_user_id is not None and actor_user_id != access.owner_user_id
                else None
            )
            # Cascade: an agent run cancels its whole tree — children are
            # real runs a client may not even know about, so the parent
            # cancel is responsible for them (authorization was the
            # parent's; children inherit it). The per-child
            # wake probe no-ops here: the parent went terminal first.
            woken = await self._cancel_row_db(
                session, run_id, row["tenant_id"], row["status"], row["waiting_since"]
            )
            subtree = await self._cancel_live_subtree_db(session, run_id, reason=None)
            cascaded = list(subtree.run_ids[1:])
            await append_resource_effects(
                session,
                tenant_id=row["tenant_id"],
                actor_user_id=actor_user_id,
                owner_user_id=access.owner_user_id,
                action="run.cancel_requested",
                resource_type="run",
                resource_id=run_id,
                scope="runs",
            )
            fresh = await self._row_db(session, run_id)
            position = (
                await self._queue_position_db(session, fresh.created_at)
                if fresh.status == RunStatus.QUEUED.value
                else None
            )
            summary = build_run_summary(
                fresh,
                queue_position=position,
                access=_access_annotation(
                    shared,
                    owner_user_id=row["created_by_user_id"],
                ),
            )
        if woken:
            self._parents_to_wake.put(woken)
        return summary, cascaded

    async def _cancel_live_subtree_db(
        self,
        session: "AsyncSession",
        run_id: str,
        *,
        reason: str | None,
        ended: str | None = None,
    ) -> _SubtreeCancel:
        """Cancel every live run below one run whose lineage is locked.

        The one walk behind every operation that asks a run to end, or ends
        it other than by completing it: queued and waiting descendants end at
        once, running ones receive a cancel request. A run that ends because
        it was asked needs no second walk (the request took its subtree
        along, and no child is admitted below a run asked to stop); a run
        that fails, times out or stops on its own does. ``reason`` names the
        run's outcome on each descendant's event (``parent_failed``,
        ``parent_cancelled``); ``None`` keeps the per-state reasons of an
        explicit cancel. A running descendant whose cancel was already
        requested is left alone: it ends with the reason of its own request,
        which no cascade overwrites.

        The caller runs this after the run's own transition, with its lineage
        locked root to leaf; the walk locks the subtree below in the same
        order, so a descendant's wake probe never flips the run itself.
        ``ended`` completes the operator line logged when the walk cancelled
        anything (``Run <id> <ended>; ...``); explicit cancels pass none.
        """
        subtree = await self._lock_run_subtree_db(session, run_id)
        cancelled: list[str] = []
        woken: list[str] = []
        for descendant in subtree[1:]:
            status = str(descendant["status"])
            if status in _TERMINAL_VALUES or (
                status == RunStatus.RUNNING.value and bool(descendant["cancel_requested"])
            ):
                continue
            descendant_id = str(descendant["run_id"])
            cancelled.append(descendant_id)
            woken_parent = await self._cancel_row_db(
                session,
                descendant_id,
                str(descendant["tenant_id"]),
                status, descendant["waiting_since"],
                cascade_reason=reason,
            )
            if woken_parent is not None:
                woken.append(woken_parent)
        if cancelled and ended is not None:
            log.warning(
                "Run %s %s; %d active child runs cancelled (%s).",
                run_id,
                ended,
                len(cancelled),
                reason,
            )
        return _SubtreeCancel(
            run_ids=tuple(str(item["run_id"]) for item in subtree),
            cancelled=tuple(cancelled),
            woken_parents=tuple(woken),
        )

    async def _end_subtree_db(
        self,
        session: "AsyncSession",
        run_id: str,
        status: str,
        *,
        ended: str,
    ) -> None:
        """Cascade from one run that ended on its own path, signalled after commit.

        A failed run's descendants are cancelled with ``parent_failed``, a
        cancelled run's with ``parent_cancelled``; the local work handles of
        the subtree learn of it once the transaction committed.
        """
        subtree = await self._cancel_live_subtree_db(
            session,
            run_id,
            reason=(
                "parent_failed"
                if status == RunStatus.FAILED.value
                else "parent_cancelled"
            ),
            ended=ended,
        )
        self._register_post_commit_handoffs(
            session,
            woken_parent_ids=subtree.woken_parents,
            cascades=(
                [(run_id, status, (run_id, *subtree.cancelled))]
                if subtree.cancelled
                else []
            ),
        )

    async def _requested_cancel_reason_db(
        self, session: "AsyncSession", run_id: str
    ) -> str | None:
        """The reason of the run's latest cancel request, ``None`` without one.

        A run asked to stop ends with the reason of that request: its engine
        only sees that the cancel event was set and reports the generic
        ``client_requested_cancel``, while the request knows whether a client,
        an admin, a cascade or a session deletion asked.
        """
        data = (
            await session.execute(
                select(run_events.c.data)
                .where(
                    run_events.c.run_id == run_id,
                    run_events.c.type == RUN_CANCEL_REQUESTED_EVENT,
                )
                .order_by(run_events.c.sequence.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return str((data or {}).get("reason") or "") or None

    async def _cancel_row_db(
        self,
        session: "AsyncSession",
        run_id: str,
        tenant_id: str,
        status: str,
        since: float | None,
        *,
        cascade_reason: str | None = None,
    ) -> str | None:
        """Apply the status-appropriate cancel transition to one row.

        Every CAS can lose to a concurrent transition (claim, park,
        resume); each miss re-reads and degrades to the branch for the
        FRESH status instead of a silent no-op, so no run slips
        through a cancel because it changed state underneath it.

        ``cascade_reason`` overrides the per-state cancel reason on the
        emitted event (the parent-failure cascade passes ``parent_failed``
        so an orphan's cancel says WHY); ``None`` keeps the state default.

        Returns:
            The parent run id when this cancel terminally ended an
            agent child whose last sibling was already terminal (the
            wake probe fired — the caller hands the id to the
            post-commit dispatch); ``None`` otherwise. Immediate QUEUED
            and WAITING cancellations terminate here; a RUNNING child
            terminates later via ``_terminal_db``, which carries its
            own probe.
        """
        if status in _WAITING_VALUES:
            landed, woken_parent = await self._cancel_waiting_row_db(
                session, run_id, tenant_id, status, since, cascade_reason=cascade_reason
            )
            if landed:
                return woken_parent
            # Lost the CAS to a concurrent resume (or the run went
            # terminal, which is absorbing): degrade to the fresh
            # status — a resumed run must still receive the cancel.
            fresh = (
                await session.execute(
                    select(runs.c.status).where(runs.c.run_id == run_id)
                )
            ).scalar_one_or_none()
            if fresh not in (
                RunStatus.QUEUED.value,
                RunStatus.RUNNING.value,
            ):
                return None
            status = fresh
        if status == RunStatus.QUEUED.value:
            now = time.time()
            cancelled = (
                await session.execute(
                    update(runs)
                    .where(
                        runs.c.run_id == run_id,
                        runs.c.status == RunStatus.QUEUED.value,
                    )
                    .values(
                        status=RunStatus.CANCELLED.value,
                        cancel_requested=True,
                        finished_at=now,
                        **_terminal_timing_values(now),
                    )
                    .returning(
                        runs.c.kind,
                        runs.c.parent_run_id,
                        runs.c.request_payload,
                        runs.c.snapshot,
                        runs.c.attempt,
                    )
                )
            ).first()
            if cancelled is not None:
                return await self._record_terminal_run_db(
                    session,
                    run_id=run_id,
                    tenant_id=tenant_id,
                    kind=str(cancelled[0] or "standard"),
                    parent_run_id=cancelled[1],
                    request_payload=dict(cancelled[2] or {}),
                    status=RunStatus.CANCELLED.value,
                    event_type=RUN_CANCELLED_EVENT,
                    payload={
                        "status": "cancelled",
                        "reason": cascade_reason or "cancelled_before_start",
                    },
                    snapshot=dict(cancelled[3] or {}),
                    attempt=int(cancelled[4] or 0) or None,
                )
            else:
                # Lost the CAS to a concurrent claim: the run is
                # running now — degrade to the two-phase cancel
                # request instead of a stale no-op.
                status = RunStatus.RUNNING.value
        if status == RunStatus.RUNNING.value:
            # Guarded like the terminal writes: the row may have
            # gone terminal between the read and this statement —
            # a cancel_requested event AFTER the terminal event
            # would corrupt the log's ends-terminal invariant.
            requested = (
                await session.execute(
                    update(runs)
                    .where(
                        runs.c.run_id == run_id,
                        runs.c.status == RunStatus.RUNNING.value,
                    )
                    .values(cancel_requested=True)
                    .returning(runs.c.run_id)
                )
            ).scalar_one_or_none()
            if requested is not None:
                # The request reaches the parent's log too: a stopped child's
                # row reads "requested" there until its terminal event arrives.
                await append_events(
                    session,
                    LockedRunPath.of_written_run(run_id),
                    [
                        PendingEvent(
                            RUN_CANCEL_REQUESTED_EVENT,
                            {
                                "status": "running",
                                "reason": (cascade_reason or "client_requested_cancel"),
                            },
                        )
                    ],
                    status=RunStatus.RUNNING.value,
                    project=True,
                )
                return None
            # Lost the CAS: the run went terminal (absorbing, nothing
            # to do) OR it just PARKED itself — a parked run must not
            # slip through a cancel silently, so re-read and resolve
            # the wait immediately.
            fresh = (
                await session.execute(
                    select(runs.c.status, runs.c.waiting_since).where(runs.c.run_id == run_id)
                )
            ).first()
            if fresh is not None and fresh.status in _WAITING_VALUES:
                # The degrade path keeps the cascade attribution: a
                # parent-failure cancel that lost the RUNNING CAS to a
                # concurrent park must not flip to the generic
                # cancelled_while_waiting reason.
                _landed, woken_parent = await self._cancel_waiting_row_db(
                    session,
                    run_id,
                    tenant_id,
                    fresh.status, fresh.waiting_since,
                    cascade_reason=cascade_reason,
                )
                return woken_parent
        return None

    async def _cancel_waiting_row_db(
        self,
        session: "AsyncSession",
        run_id: str,
        tenant_id: str,
        status: str,
        since: float | None,
        *,
        cascade_reason: str | None = None,
    ) -> tuple[bool, str | None]:
        """Cancel one waiting row immediately (nothing is executing).

        ``cascade_reason`` overrides the emitted cancel reason (the
        parent-failure cascade passes ``parent_failed``); ``None`` keeps
        the ``cancelled_while_waiting`` default.

        Attribution channel: the reason lives ON THE EVENTS —
        ``inqtrix.run.cancel_requested`` and ``inqtrix.run.cancelled``
        both carry it in their payload, on every path including the
        RUNNING->parked degrade. Run snapshots deliberately carry no
        cancel-reason field; consumers read the event stream.

        Returns:
            ``(landed, woken_parent)``. ``landed=False`` means the row left
            the waiting statuses concurrently and the caller must degrade to
            the fresh status. A non-null parent id means this was its last
            active child and the post-commit dispatcher must wake it.
        """
        now = time.time()
        waited = (
            await session.execute(
                update(runs)
                .where(
                    runs.c.run_id == run_id,
                    runs.c.status.in_(_WAITING_VALUES),
                )
                .values(
                    status=RunStatus.CANCELLED.value,
                    cancel_requested=True,
                    finished_at=now,
                    **_terminal_timing_values(now),
                )
                .returning(
                    runs.c.run_id,
                    runs.c.kind,
                    runs.c.parent_run_id,
                    runs.c.request_payload,
                    runs.c.snapshot,
                    runs.c.attempt,
                )
            )
        ).first()
        if waited is None:
            return False, None
        await self._end_wait_db(session, tenant_id, run_id, status, now, since, waited[3])
        woken_parent = await self._record_terminal_run_db(
            session,
            run_id=run_id,
            tenant_id=tenant_id,
            kind=str(waited[1] or "standard"),
            parent_run_id=waited[2],
            request_payload=dict(waited[3] or {}),
            status=RunStatus.CANCELLED.value,
            event_type=RUN_CANCELLED_EVENT,
            payload={
                "status": "cancelled",
                "reason": cascade_reason or "cancelled_while_waiting",
            },
            snapshot=dict(waited[4] or {}),
            attempt=int(waited[5] or 0) or None,
        )
        return True, woken_parent

    async def _end_wait_db(
        self, session: "AsyncSession", tenant_id: str, run_id: str, status: str, now: float,
        since: float | None, payload: Mapping[str, Any] | None, *,
        budget_extension: BudgetExtension | None = None,
    ) -> None:
        if status not in _WAITING_VALUES:
            return
        if self.budget_transitions is not None and status in HUMAN_WAIT_STATUSES:
            await change_human_wait(
                session, tenant_id, self.budget_transitions, run_id, now, entering=False, budget_extension=budget_extension,
            )
        if since is not None and isinstance(payload, Mapping) and (carrier := payload.get(TELEMETRY_FIELD)):
            self._register_post_commit_handoffs(session, wait=(run_id, status, since, now, carrier))

    async def _mark_waiting_db(
        self,
        run_id: str,
        waiting: RunStatus,
        fence_attempt: int | None = None,
    ) -> bool:
        """Park one RUNNING row; returns whether it parked.

        A pending stop leaves the running attempt in charge of closing.
        """
        woken_parent: str | None = None
        async with self._session(DEFAULT_TENANT) as session:
            path = await self._lock_execution_path_db(session, run_id)
            if path.access is None:
                raise AuthorizationRevoked(
                    "run wait discarded after execution authority changed"
                )
            now = time.time()
            query = (
                update(runs)
                .where(
                    runs.c.run_id == run_id,
                    runs.c.status == RunStatus.RUNNING.value,
                    runs.c.cancel_requested.is_(False),
                )
                .values(
                    status=waiting.value,
                    waiting_since=now,
                    active_seconds=(
                        runs.c.active_seconds
                        + _elapsed_sql(runs.c.active_started_at, now)
                    ),
                    active_started_at=None,
                )
                .returning(runs.c.snapshot)
            )
            if fence_attempt is not None:
                # Queue-worker park: a reclaimed zombie must not park a
                # run the live attempt owns (same fence as the terminal
                # writes).
                query = query.where(
                    runs.c.claimed_by == self._worker_id,
                    runs.c.attempt == fence_attempt,
                )
            row = (await session.execute(query)).first()
            if row is None:
                # The path is locked through the update. A stale claim cannot
                # turn another worker's stop into its own successful close.
                current = path.target
                if current["status"] != RunStatus.RUNNING.value:
                    raise RunActive(f"run {run_id} cannot wait from status {current['status']}")
                if fence_attempt is not None and (
                    current["claimed_by"] != self._worker_id or current["attempt"] != fence_attempt
                ):
                    raise RunActive(f"run {run_id} is owned by another worker attempt")
                return False
            if self.budget_transitions is not None and waiting in HUMAN_WAIT_STATUSES:
                await change_human_wait(session, path.target["tenant_id"], self.budget_transitions, run_id, now, entering=True, budget_extension=None)
            waiting_payload = {
                "status": waiting.value,
                "snapshot": dict(row[0] or {}),
            }
            # A CHILD's park is the parent's gate signal: the
            # waiting event is on the projection whitelist, so it
            # projects or a parked child stays invisible on every
            # parent surface.
            await append_events(
                session,
                path,
                [PendingEvent(RUN_WAITING_EVENT, waiting_payload)],
                status=waiting.value,
                project=True,
            )
            if waiting is RunStatus.WAITING_FOR_CHILDREN:
                # Lost-wakeup self-heal, in the SAME transaction as
                # the park: the last child may have gone terminal
                # while this run was still unwinding towards the
                # park — its wake probe then found the parent
                # RUNNING and no-oped. Re-probing here closes the
                # window: either the terminal write commits first
                # (this probe sees zero outstanding and flips
                # straight back to queued) or the park commits
                # first (the terminal probe sees the waiting row).
                woken_parent = await self._maybe_wake_parent_db(
                    session, parent_run_id=run_id
                )
        if woken_parent:
            self._parents_to_wake.put(woken_parent)
        return True

    async def _resume_db(
        self,
        run_id: str,
        actor_user_id: uuid.UUID | None,
        execution_scopes: frozenset[str],
        control_write: Any = None,
        budget_extension: BudgetExtension | None = None,
    ) -> dict[str, Any]:
        async with self._session(DEFAULT_TENANT) as session:
            # A decision is admitted only while the wait has not run out.
            await self._expire_db(session)
            access = await lock_resource_access(
                session,
                tenant_id=DEFAULT_TENANT,
                actor_user_id=actor_user_id,
                resource_type="run",
                resource_table=runs,
                id_column=runs.c.run_id,
                resource_id=run_id,
                owner_column=runs.c.created_by_user_id,
                minimum=SharePermission.EDIT,
                restrict_to_workspace_members=self._restrict_to_workspace_members,
                sharing_enabled=self._sharing_enabled,
            )
            if access is None:
                raise RunNotFound(run_id)
            current = (
                (await session.execute(select(runs).where(runs.c.run_id == run_id)))
                .mappings()
                .first()
            )
            if current is None:
                raise RunNotFound(run_id)
            if current["status"] not in _WAITING_VALUES:
                raise RunActive(
                    f"run {run_id} is not waiting (status {current['status']})"
                )
            now = time.time()
            segment_ordinal = int(current["segment_count"] or 0) + 1
            segment_id = run_segment_id(run_id, segment_ordinal)
            values: dict[str, Any] = {
                "status": RunStatus.QUEUED.value,
                "waiting_since": None,
                "waiting_seconds": (
                    runs.c.waiting_seconds + _elapsed_sql(runs.c.waiting_since, now)
                ),
                "queued_since": now,
                "segment_count": segment_ordinal,
                "current_segment_id": segment_id,
                "current_segment_reason": _resume_reason_value(str(current["status"])),
            }
            if actor_user_id is not None:
                values.update(
                    execution_actor_user_id=actor_user_id,
                    execution_scopes=sorted(execution_scopes),
                )
            row = (
                await session.execute(
                    update(runs)
                    .where(
                        runs.c.run_id == run_id,
                        runs.c.status.in_(_WAITING_VALUES),
                    )
                    .values(**values)
                    .returning(runs.c.tenant_id, runs.c.created_at)
                )
            ).first()
            if row is None:
                raise RunActive(
                    f"run {run_id} is not waiting (status {current['status']})"
                )
            await self._end_wait_db(
                session, row[0], run_id, current["status"], now, current["waiting_since"],
                current["request_payload"], budget_extension=budget_extension,
            )
            if control_write is not None:
                # The control-store decision commits or rolls back
                # together with the status flip above.
                await control_write(session)
            position = await self._queue_position_db(session, row[1])
            await append_events(
                session,
                LockedRunPath.of_written_run(run_id),
                [
                    PendingEvent(
                        RUN_QUEUED_EVENT,
                        {
                            "status": "queued",
                            "queue_position": position,
                            "resumed": True,
                            "segment_id": segment_id,
                            "segment_ordinal": segment_ordinal,
                        },
                    )
                ],
                status=RunStatus.QUEUED.value,
            )
            await append_resource_effects(
                session,
                tenant_id=current["tenant_id"],
                actor_user_id=actor_user_id,
                owner_user_id=access.owner_user_id,
                action="run.resumed",
                resource_type="run",
                resource_id=run_id,
                scope="runs",
            )
            fresh = await self._row_db(session, run_id)
            return build_run_summary(fresh, queue_position=position)

    async def _children_db(self, run_id: str) -> list[dict[str, Any]]:
        async with self._session(DEFAULT_TENANT) as session:
            rows = (
                (
                    await session.execute(
                        _summary_select()
                        .where(
                            runs.c.parent_run_id == run_id,
                            ~self._incognito_expired(time.time()),
                        )
                        .order_by(runs.c.created_at.desc())
                    )
                )
                .mappings()
                .all()
            )
            # ONE window-function scan for the queued children's positions,
            # not a COUNT per child — the /children endpoint is polled by the
            # Agent Desk, so a wide fan-out must not issue N queue COUNTs
            # (mirrors _list_db / _list_page_db).
            positions = await self._queue_positions_for(
                session,
                [
                    row["run_id"]
                    for row in rows
                    if row["status"] == RunStatus.QUEUED.value
                ],
            )
            return [
                build_run_summary(
                    _summary_view(row),
                    queue_position=positions.get(row["run_id"]),
                )
                for row in rows
            ]

    async def _replay_db(
        self,
        run_id: str,
        workspace_id: str | None,
        visible_to: "UserContext | None",
        *,
        after: int,
        limit: int,
        every_page: bool,
        on_visible: Callable[[Mapping[str, Any]], None] | None = None,
    ) -> _ReplayPage:
        """The stored events after *after*: one page of *limit*, or with *every_page* all of them, page by page.

        The run's row is read before its events, in the same transaction. A
        terminal status there was committed together with the terminal
        event, so the reads after it see that event; a terminal event that
        commits between the two reads ends the replay just as well. Rows are
        appended in sequence order under the run row's lock, so a read after
        the last sequence seen never skips one. *on_visible* gets the row once
        it passed the visibility check, before the first event is read.
        """
        async with self._denials_audited(visible_to), self._session(DEFAULT_TENANT) as session:
            row, _shared = await self._visible_row_db(
                session, run_id, workspace_id, visible_to
            )
            if on_visible is not None:
                on_visible(row)
            events: list[dict[str, Any]] = []
            while True:
                cursor = events[-1]["sequence"] if events else after
                page = await self._fetch_events(session, run_id, cursor, limit + 1)
                has_more = len(page) > limit
                events.extend(page[:limit])
                if not (has_more and every_page):
                    break
            ended = row["status"] in _TERMINAL_VALUES or bool(
                events and events[-1]["type"] in _TERMINAL_EVENT_TYPES
            )
            return _ReplayPage(events, has_more, ended and not has_more)

    async def _fetch_events(
        self,
        session: "AsyncSession",
        run_id: str,
        after_sequence: int,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """The run's stored events after *after_sequence* in order; at most *limit* of them when given."""
        query = (
            select(run_events)
            .where(
                run_events.c.run_id == run_id,
                run_events.c.sequence > after_sequence,
            )
            .order_by(run_events.c.sequence)
        )
        if limit is not None:
            query = query.limit(limit)
        rows = (await session.execute(query)).mappings().all()
        return [
            stored_event(
                event_type=row["type"],
                run_id=run_id,
                sequence=row["sequence"],
                created_at=row["created_at"],
                schema_version=row["schema_version"],
                segment_id=row["segment_id"],
                attempt=row["attempt"],
                invocation_id=row["invocation_id"],
                data=row["data"],
            )
            for row in rows
        ]

    @staticmethod
    async def _hold_unfinished_inputs_db(
        session: "AsyncSession", tenant_id: str, run_id: str, authority: Any, status: str, *, eligible: bool,
    ) -> None:
        """End pending delivery with the root. A failed link also holds every unscheduled sibling."""
        hint = agent_inputs.c.delivery == "next_step"
        claimed = agent_inputs.c.state == "claimed"
        targets = [
            and_(hint, agent_inputs.c.target_run_id == run_id),
            and_(claimed, agent_inputs.c.followup_run_id == run_id),
        ]
        if not eligible:
            targets.append(and_(agent_inputs.c.delivery == "next_turn", agent_inputs.c.state == "pending"))
        changed = await session.execute(
            update(agent_inputs).where(
                agent_inputs.c.tenant_id == tenant_id, agent_inputs.c.session_id == authority.session_id,
                agent_inputs.c.author_user_id.is_not_distinct_from(authority.created_by_user_id),
                agent_inputs.c.state.in_(("pending", "claimed")), agent_inputs.c.hold_reason.is_(None),
                or_(*targets),
            ).values(hold_reason=case(
                (claimed, "unconfirmed"),
                (hint, input_hold_reason(status, authority.cancel_requested, hint=True, eligible=eligible)),
                else_=input_hold_reason(status, authority.cancel_requested, hint=False, eligible=eligible),
            ))
        )
        if changed.rowcount and authority.created_by_user_id is not None:
            await append_user_invalidation(
                session, tenant_id=tenant_id, target_user_id=authority.created_by_user_id, scope="agent_inputs",
                resource_type="agent_session", resource_id=authority.session_id,
            )

    async def _record_terminal_run_db(
        self,
        session: "AsyncSession",
        *,
        run_id: str,
        tenant_id: str,
        kind: str,
        parent_run_id: str | None,
        request_payload: dict[str, Any],
        status: str,
        event_type: str,
        payload: dict[str, Any],
        snapshot: dict[str, Any],
        attempt: int | None,
        audit_detail: dict[str, Any] | None = None,
        eligible: bool = False,
        audit_correlation: dict[str, str] | None = None,
    ) -> str | None:
        """Persist one terminal signal, child projection, and parent wake.

        The terminal audit row (Dienststart-Index) is written HERE, in
        the same transaction, through the ONE pre-existing
        ``run.{status}`` effects write — outcome derives from the
        status, correlation always carries the run id, and the primary
        execution path passes tokens/duration/trace via the two audit
        parameters. One row per terminal, never two.
        """
        await append_events(
            session,
            LockedRunPath.of_written_run(run_id),
            [PendingEvent(event_type, payload)],
            status=status,
            project=True,
        )
        authority = (
            await session.execute(
                select(
                    runs.c.created_by_user_id,
                    runs.c.execution_actor_user_id,
                    runs.c.session_id,
                    runs.c.cancel_requested,
                ).where(runs.c.run_id == run_id)
            )
        ).first()
        if authority is not None:
            if kind == "agent" and not parent_run_id and authority.session_id:
                await self._hold_unfinished_inputs_db(
                    session, tenant_id, run_id, authority, status, eligible=eligible,
                )
            await append_resource_effects(
                session,
                tenant_id=tenant_id,
                actor_user_id=authority.execution_actor_user_id,
                owner_user_id=authority.created_by_user_id,
                action=f"run.{status}",
                resource_type="run",
                resource_id=run_id,
                scope="runs",
                outcome=terminal_audit_outcome(status, payload.get("reason")),
                detail=audit_detail,
                correlation={
                    "run_id": run_id,
                    **(audit_correlation or {}),
                },
            )
        if self.budget_transitions is not None:
            parents = await end_budget(session, tenant_id, self.budget_transitions, run_id)
            for account, parent_status, previous in parents:
                reading = BudgetView.after_child(account, previous, now=time.time())
                await append_events(
                    session, LockedRunPath.of_written_run(account.run_id),
                    [PendingEvent(BUDGET_UPDATED_EVENT, reading.model_dump(mode="json"))],
                    status=parent_status, project=True,
                )
        if kind == "agent_child" and parent_run_id:
            return await self._maybe_wake_parent_db(
                session, parent_run_id=parent_run_id
            )
        return None

    async def _terminal_db(
        self,
        run_id: str,
        status: RunStatus,
        *,
        fence_attempt: int | None,
        event_builder,
        result: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
        snapshot: dict[str, Any] | None = None,
        full_answer: bool = False,
        warn_on_noop: bool = True,
        exclude_waiting: bool = False,
    ) -> bool:
        woken_parent: str | None = None
        async with self._session(DEFAULT_TENANT) as session:
            try:
                _locked, _root, access = await self._lock_execution_path_db(
                    session, run_id
                )
            except RunNotFound:
                if warn_on_noop:
                    log.warning(
                        "Terminal write for missing run %s was discarded.",
                        run_id,
                    )
                return False
            if access is None and status is not RunStatus.CANCELLED:
                revoked_error = {
                    "message": "Execution authority was revoked",
                    "type": AuthorizationRevoked.code,
                }
                status = RunStatus.FAILED
                result = None
                error = revoked_error
                snapshot = None
                event_builder = lambda row_snapshot: (
                    RUN_FAILED_EVENT,
                    {
                        "status": "failed",
                        "error": revoked_error,
                        "snapshot": row_snapshot,
                    },
                )
                log.warning(
                    "Run %s terminalized as authorization_revoked; "
                    "the attempted execution result was discarded.",
                    run_id,
                )
            # A new submit locks the session before inserting its active root.
            # Take that lock before changing the unique index of active roots.
            predecessor_session = None
            if (full_answer and status is RunStatus.COMPLETED and _locked["kind"] == "agent"
                    and _locked["mode"] == "agent_kernel" and not _locked["parent_run_id"]
                    and _locked["session_id"] and not _locked["cancel_requested"]):
                predecessor_session = await session.scalar(
                    select(agent_sessions.c.id).where(
                        agent_sessions.c.id == _locked["session_id"],
                        agent_sessions.c.tenant_id == _locked["tenant_id"],
                        agent_sessions.c.created_by_user_id.is_not_distinct_from(_locked["created_by_user_id"]),
                        agent_sessions.c.workspace_id.is_not_distinct_from(_locked["workspace_id"]),
                        agent_sessions.c.lifecycle_status == "active",
                        or_(
                            agent_sessions.c.created_by_user_id.is_(None),
                            exists(select(users.c.id).where(
                                users.c.tenant_id == agent_sessions.c.tenant_id,
                                users.c.id == agent_sessions.c.created_by_user_id,
                                active_account(),
                            )),
                        ),
                    ).with_for_update()
                )
            now = time.time()
            values: dict[str, Any] = {
                "status": status.value,
                "finished_at": now,
                **_terminal_timing_values(now),
            }
            if result is not None:
                values["result"] = result
            if error is not None:
                values["error"] = error
            if snapshot is not None:
                values["snapshot"] = snapshot_with_budget(_locked["snapshot"] or {}, snapshot)
            query = (
                update(runs)
                .where(
                    runs.c.run_id == run_id,
                    runs.c.status.notin_(_TERMINAL_VALUES),
                )
                .values(**values)
                .returning(
                    runs.c.snapshot,
                    runs.c.tenant_id,
                    runs.c.kind,
                    runs.c.parent_run_id,
                    runs.c.request_payload,
                    runs.c.attempt,
                    runs.c.mode,
                    runs.c.created_by_user_id,
                    runs.c.workspace_id,
                    runs.c.created_at,
                )
            )
            if exclude_waiting:
                # Auto-complete safety net only: a parked (waiting) run
                # is not "still running work that forgot to complete" —
                # completing it would destroy the interrupt.
                query = query.where(runs.c.status.notin_(_WAITING_VALUES))
            if fence_attempt is not None:
                query = query.where(
                    runs.c.claimed_by == self._worker_id,
                    runs.c.attempt == fence_attempt,
                )
            row = (await session.execute(query)).first()
            if row is None:
                # Already terminal, missing, or fenced out (a reclaimed
                # zombie) — absorbing states stay absorbing. The
                # discarded write is operator-visible, EXCEPT for the
                # auto-complete safety net whose no-op is the expected
                # happy path (the work already completed itself).
                if warn_on_noop:
                    log.warning(
                        "Terminal write for run %s discarded because it is already "
                        "terminal or was claimed by another worker.",
                        run_id,
                    )
                return False
            await self._end_wait_db(session, row[1], run_id, _locked["status"], now, _locked["waiting_since"], row[4])
            if predecessor_session is not None:
                await session.execute(update(agent_sessions).where(
                    agent_sessions.c.id == predecessor_session, agent_sessions.c.tenant_id == row.tenant_id,
                ).values(followup_after_run_id=run_id))
            event_type, payload = event_builder(dict(row[0] or {}))
            if status is RunStatus.CANCELLED:
                requested = await self._requested_cancel_reason_db(session, run_id)
                if requested is not None:
                    payload = {**payload, "reason": requested}
            # Dienststart-Index metadata for the terminal audit row
            # (written inside _record_terminal_run_db, same tx): mode,
            # duration, token sums, error type, trace id — never
            # content. Fenced-out/no-op writes never reach this line,
            # so zombie attempts cannot forge index rows.
            audit_detail: dict[str, Any] | None = None
            audit_correlation: dict[str, str] | None = None
            if self._audit_service_starts:
                audit_detail = {"mode": str(row[6] or "") or "standard"}
                if row[9]:
                    audit_detail["duration_s"] = round(
                        max(0.0, now - float(row[9])), 2
                    )
                usage = (result or {}).get("usage") or {}
                prompt_tokens = int(usage.get("prompt_tokens") or 0)
                completion_tokens = int(
                    usage.get("completion_tokens") or 0
                )
                if prompt_tokens or completion_tokens:
                    audit_detail["prompt_tokens"] = prompt_tokens
                    audit_detail["completion_tokens"] = completion_tokens
                if error and error.get("type"):
                    audit_detail["error_type"] = str(error["type"])
                trace_rows = await session.execute(
                    select(run_events.c.data)
                    .where(
                        run_events.c.run_id == run_id,
                        run_events.c.type == RUN_TRACE_EVENT,
                    )
                    .order_by(run_events.c.sequence.desc())
                    .limit(1)
                )
                trace_row = trace_rows.first()
                if trace_row is not None:
                    trace_hex = str(
                        (trace_row[0] or {}).get("trace_id") or ""
                    )
                    if trace_hex:
                        audit_correlation = {"trace_id": trace_hex}
            woken_parent = await self._record_terminal_run_db(
                session,
                run_id=run_id,
                tenant_id=row[1],
                kind=str(row[2] or "standard"),
                parent_run_id=row[3],
                request_payload=dict(row[4] or {}),
                status=status.value,
                event_type=event_type,
                payload=payload,
                snapshot=dict(row[0] or {}),
                attempt=int(row[5] or 0) or None,
                audit_detail=audit_detail,
                eligible=predecessor_session is not None,
                audit_correlation=audit_correlation,
            )
            if status is not RunStatus.COMPLETED:
                # A run that fails or stops takes its live descendants
                # along (orphans burning quota behind a dead parent) —
                # FENCED: this runs only after the terminal CAS above
                # landed, so a reclaimed zombie attempt can never cancel
                # anyone.
                await self._end_subtree_db(
                    session,
                    run_id,
                    status.value,
                    ended="failed" if status is RunStatus.FAILED else "was cancelled",
                )
        if woken_parent:
            # Post-commit handoff: the calling operation dispatches (queue
            # enqueue / local re-append) once this transaction has committed.
            self._parents_to_wake.put(woken_parent)
        return True

    async def _maybe_wake_parent_db(
        self, session: "AsyncSession", *, parent_run_id: str
    ) -> str | None:
        """Flip a children-parked parent to QUEUED once no child is left.

        Runs inside the child's terminal transaction (or the park-time
        self-heal): the sibling probe and the parent CAS commit together
        with the child's transition. The CAS keys on
        ``waiting_for_children`` alone (resume is attempt-agnostic,
        exactly like ``_resume_db``); a parent still RUNNING — the child
        finished before the parent finished parking — makes this a no-op,
        closed by the park-time self-heal in ``_mark_waiting_db``.

        The caller already holds the canonical root-to-child lineage; this
        method re-locks the parent row (``FOR NO KEY UPDATE``) reentrantly.
        This is load-bearing under multi-worker queue mode: two of the
        parent's children terminating in CONCURRENT transactions on
        DIFFERENT workers run under READ COMMITTED, where each cannot see
        the other's uncommitted terminal write. Without the lock, both
        sibling probes would count the other child as still outstanding
        (=1) and BOTH decline to wake — a lost wake-up that strands the
        parent until the waiting TTL. The row lock serialises the two
        wake deciders on the parent: the later one blocks until the
        earlier commits, then re-reads the true committed count (0) and
        wakes. NO KEY UPDATE suffices — no PK/FK column is touched — and
        is lighter than FOR UPDATE. Child terminalization, parking, child
        admission, and cancellation all acquire lineage in the same
        root-to-leaf order; this parent lock is therefore never a child-to-
        parent inversion.

        Returns:
            The parent id when the flip landed (caller hands it to the
            post-commit dispatch), ``None`` otherwise.
        """
        locked = (
            await session.execute(
                select(runs.c.run_id, runs.c.segment_count, runs.c.waiting_since, runs.c.request_payload[TELEMETRY_FIELD])
                .where(runs.c.run_id == parent_run_id)
                .with_for_update(key_share=True)
            )
        ).first()
        if locked is None:
            return None
        outstanding = await session.scalar(
            select(func.count())
            .select_from(runs)
            .where(
                runs.c.parent_run_id == parent_run_id,
                runs.c.status.notin_(_TERMINAL_VALUES),
            )
        )
        if outstanding:
            return None
        now = time.time()
        segment_ordinal = int(locked[1] or 0) + 1
        segment_id = run_segment_id(parent_run_id, segment_ordinal)
        row = (
            await session.execute(
                update(runs)
                .where(
                    runs.c.run_id == parent_run_id,
                    runs.c.status == RunStatus.WAITING_FOR_CHILDREN.value,
                )
                .values(
                    status=RunStatus.QUEUED.value,
                    waiting_since=None,
                    waiting_seconds=(
                        runs.c.waiting_seconds + _elapsed_sql(runs.c.waiting_since, now)
                    ),
                    queued_since=now,
                    segment_count=segment_ordinal,
                    current_segment_id=segment_id,
                    current_segment_reason="children",
                )
                .returning(runs.c.tenant_id, runs.c.created_at)
            )
        ).first()
        if row is None:
            return None
        await self._end_wait_db(
            session, row[0], parent_run_id, RunStatus.WAITING_FOR_CHILDREN.value, now,
            locked[2], {TELEMETRY_FIELD: locked[3]},
        )
        position = await self._queue_position_db(session, row[1])
        await append_events(
            session,
            LockedRunPath.of_written_run(parent_run_id),
            [
                PendingEvent(
                    RUN_QUEUED_EVENT,
                    {
                        "status": "queued",
                        "queue_position": position,
                        "resumed": True,
                        "segment_id": segment_id,
                        "segment_ordinal": segment_ordinal,
                    },
                )
            ],
            status=RunStatus.QUEUED.value,
        )
        return parent_run_id

    async def _terminalize_authorization_revoked_db(
        self,
        session: "AsyncSession",
        *,
        run_id: str,
        status: str,
        since: float | None,
    ) -> str | None:
        """Fail one already lineage-locked run without requiring its share.

        Its live descendants share the lost authority and end with it
        (``parent_failed``).
        """
        error = {
            "message": "Execution authority was revoked",
            "type": AuthorizationRevoked.code,
        }
        now = time.time()
        row = (
            await session.execute(
                update(runs)
                .where(
                    runs.c.run_id == run_id,
                    runs.c.status.notin_(_TERMINAL_VALUES),
                )
                .values(
                    status=RunStatus.FAILED.value,
                    result=None,
                    error=error,
                    finished_at=now,
                    **_terminal_timing_values(now),
                )
                .returning(
                    runs.c.snapshot,
                    runs.c.tenant_id,
                    runs.c.kind,
                    runs.c.parent_run_id,
                    runs.c.request_payload,
                    runs.c.attempt,
                )
            )
        ).first()
        if row is None:
            return None
        await self._end_wait_db(session, row[1], run_id, status, now, since, row[4])
        woken_parent = await self._record_terminal_run_db(
            session,
            run_id=run_id,
            tenant_id=row[1],
            kind=str(row[2] or "standard"),
            parent_run_id=row[3],
            request_payload=dict(row[4] or {}),
            status=RunStatus.FAILED.value,
            event_type=RUN_FAILED_EVENT,
            payload={
                "status": "failed",
                "error": error,
                "snapshot": dict(row[0] or {}),
            },
            snapshot=dict(row[0] or {}),
            attempt=int(row[5] or 0) or None,
        )
        await self._end_subtree_db(
            session,
            run_id,
            RunStatus.FAILED.value,
            ended="lost its execution authority",
        )
        return woken_parent

    def _pop_pending(self, deferred: set[str]) -> str | None:
        return self._schedule.pop(self._pending, lambda rid: None if rid in deferred else self._local[rid].lane)

    async def _claim_local_db(self, run_id: str) -> ClaimedRun | None:
        # In-process execution runs work this process accepted and stamped
        # with its own registry, so its binding holds by construction. Only
        # a claim from the queue can meet a run another process accepted.
        claimed = await self._claim_db(
            run_id, DEFAULT_TENANT, allow_takeover=False, workflow_contracts=None
        )
        # A run the claim ended may have been a parent's last open child: the
        # dispatcher running this claim starts the woken parent next.
        await self._dispatch_woken_parents(kick=False)
        return claimed

    async def _claim_db(
        self,
        run_id: str,
        tenant_id: str,
        *,
        allow_takeover: bool,
        workflow_contracts: Mapping[str, int] | None,
        restart_inputs: Mapping[str, type[BaseModel]] | None = None,
    ) -> ClaimedRun | None:
        """Claim one run; ``workflow_contracts=None`` only for in-process work.

        The locked row's status picks the branch; whether a running row may be
        taken, its lease decides by the database clock, in the statement of
        each branch.
        """
        woken_parent: str | None = None
        claimed: ClaimedRun | None = None
        verdict: BindingVerdict | None = None
        ended_mode: str | None = None
        ended_never_claimed = False
        claimable = claim_condition(
            runs.c.status,
            runs.c.lease_until,
            queued=RunStatus.QUEUED.value,
            running=(RunStatus.RUNNING.value,),
            allow_takeover=allow_takeover,
        )
        async with self._session(tenant_id) as session:
            # Cutover fence, FIRST statement of the claim transaction: a
            # worker whose image predates a completed migration must not
            # take a durable claim -- nor run this transaction's other
            # writes -- against a schema its code no longer matches. Rides
            # in the same transaction, so a mismatch rolls everything back
            # and the queue entry stays unacked for an upgraded worker.
            await assert_schema_head(session)
            try:
                (_locked, _root, access), ancestors = await self._lock_execution_lineage_db(
                    session, run_id
                )
            except RunNotFound:
                return None
            pending = str(_locked["status"]) in _CLAIM_STATUSES
            if access is None:
                woken_parent = await self._terminalize_authorization_revoked_db(
                    session, run_id=run_id, status=_locked["status"], since=_locked["waiting_since"]
                )
                row = None
            elif bool(_locked["cancel_requested"]) and pending:
                # A cancel arrived while no live worker was watching this
                # row (its owner crashed before the poller observed it, or
                # the run re-queued with the request pending). Resolve the
                # cancel here instead of opening a doomed attempt that
                # would re-execute cancelled work. A running row only as
                # its lease lets this claim take it: under a living lease
                # its owner still resolves the cancel.
                now = time.time()
                cancelled = (
                    await session.execute(
                        update(runs)
                        .where(runs.c.run_id == run_id)
                        .where(claimable)
                        .values(
                            status=RunStatus.CANCELLED.value,
                            finished_at=now,
                            **_terminal_timing_values(now),
                        )
                        .returning(
                            runs.c.kind,
                            runs.c.parent_run_id,
                            runs.c.request_payload,
                            runs.c.snapshot,
                            runs.c.attempt,
                        )
                    )
                ).first()
                if cancelled is not None:
                    # The true reason lives on the cancel_requested event
                    # (a cascade may have set the flag, e.g.
                    # parent_failed/session_deleting) — read it back so
                    # the terminal event never relabels a cascade as a
                    # client action.
                    woken_parent = await self._record_terminal_run_db(
                        session,
                        run_id=run_id,
                        tenant_id=tenant_id,
                        kind=str(cancelled[0] or "standard"),
                        parent_run_id=cancelled[1],
                        request_payload=dict(cancelled[2] or {}),
                        status=RunStatus.CANCELLED.value,
                        event_type=RUN_CANCELLED_EVENT,
                        payload={
                            "status": "cancelled",
                            "reason": (
                                await self._requested_cancel_reason_db(session, run_id)
                                or "client_requested_cancel"
                            ),
                        },
                        snapshot=dict(cancelled[3] or {}),
                        attempt=int(cancelled[4] or 0) or None,
                    )
                row = None
            elif (
                workflow_contracts is not None
                and pending
                and (
                    verdict := await self._claim_verdict_db(
                        session, _locked, workflow_contracts, claimable, restart_inputs
                    )
                )
                in _BINDING_END_REASONS
            ):
                # Nothing of the run's mode executes: its stored state belongs
                # to a contract this worker no longer reads, or the mode is
                # retired. The run ends visibly; its checkpoint goes after the
                # commit, without being read.
                ended, woken_parent = await self._end_for_binding_db(
                    session,
                    locked=_locked,
                    tenant_id=tenant_id,
                    verdict=verdict,
                    workflow_contracts=workflow_contracts,
                    condition=claimable,
                )
                if ended:
                    ended_mode = str(_locked["mode"])
                    ended_never_claimed = _never_claimed(_locked)
                row = None
            else:
                previous_status = str(_locked["status"])
                now = time.time()
                initial_start = _locked["started_at"] is None
                resumed_dispatch = (
                    previous_status == RunStatus.QUEUED.value and not initial_start
                )
                segment_ordinal = int(_locked["segment_count"] or 0)
                segment_id = _locked["current_segment_id"]
                segment_reason = _locked["current_segment_reason"]
                if initial_start:
                    segment_ordinal += 1
                    segment_id = run_segment_id(run_id, segment_ordinal)
                    segment_reason = "initial"
                elif resumed_dispatch and (
                    not segment_id or segment_reason == "legacy"
                ):
                    segment_ordinal += 1
                    segment_id = run_segment_id(run_id, segment_ordinal)
                    segment_reason = "resume"
                values: dict[str, Any] = {
                    "status": RunStatus.RUNNING.value,
                    "claimed_by": self._worker_id,
                    "attempt": runs.c.attempt + 1,
                    "started_at": _locked["started_at"] or now,
                    "active_started_at": (
                        _locked["active_started_at"]
                        if previous_status == RunStatus.RUNNING.value
                        and _locked["active_started_at"] is not None
                        else now
                    ),
                    "queued_since": None,
                    "segment_count": segment_ordinal,
                    "current_segment_id": segment_id,
                    "current_segment_reason": segment_reason,
                    "lease_until": self._claimed_lease(),
                }
                if previous_status == RunStatus.QUEUED.value and not initial_start:
                    values["queued_seconds"] = runs.c.queued_seconds + _elapsed_sql(
                        runs.c.queued_since, now
                    )
                actor = _locked["execution_actor_user_id"]
                check_slot = (
                    previous_status == RunStatus.QUEUED.value and actor is not None
                    and _locked["parent_run_id"] is None and self._max_concurrent_per_user is not None
                )
                if check_slot:
                    active = runs.alias("active_roots")
                    full = select(1).select_from(active).where(
                        active.c.execution_actor_user_id == actor,
                        active.c.parent_run_id.is_(None),
                        active.c.status == RunStatus.RUNNING.value,
                    ).offset(self._max_concurrent_per_user - 1).exists()
                    claimable = and_(claimable, ~full)
                if verdict is BindingVerdict.RESTAMP:
                    # There is no checkpoint to migrate, including for a validated restart.
                    values["workflow_contract"] = workflow_contracts[
                        str(_locked["mode"])
                    ]
                row = (
                    (
                        await session.execute(
                            update(runs)
                            .where(runs.c.run_id == run_id, claimable)
                            .values(**values)
                            .returning(
                                runs.c.attempt,
                                runs.c.request_payload,
                                runs.c.snapshot,
                                runs.c.created_by_user_id,
                                runs.c.created_by_tenant_id,
                                runs.c.workspace_id,
                                runs.c.kind,
                                runs.c.parent_run_id,
                                runs.c.execution_actor_user_id,
                                runs.c.execution_scopes,
                                runs.c.current_segment_id,
                                runs.c.segment_count,
                                runs.c.current_segment_reason,
                            )
                        )
                    )
                    .mappings()
                    .first()
                )
                # The locked queued row was otherwise claimable. No attempt has started.
                if row is None and check_slot:
                    raise ClaimDeferred
                if row is not None and verdict is BindingVerdict.RESTAMP:
                    log.info(
                        "Run %s has no checkpoint under %s contract %d and runs under "
                        "contract %d.",
                        run_id,
                        _locked["mode"],
                        _locked["workflow_contract"],
                        values["workflow_contract"],
                    )
            if row is None:
                claimed = None
            else:
                lifecycle_event = (
                    RUN_STARTED_EVENT
                    if initial_start
                    else RUN_RESUMED_EVENT if resumed_dispatch else None
                )
                if lifecycle_event is not None:
                    lifecycle_payload = {
                        "status": "running",
                        "snapshot": dict(row["snapshot"] or {}),
                        "segment_id": row["current_segment_id"],
                        "segment_ordinal": int(row["segment_count"] or 0),
                        "reason": row["current_segment_reason"],
                    }
                    await append_events(
                        session,
                        LockedRunPath.of_written_run(run_id),
                        [PendingEvent(lifecycle_event, lifecycle_payload)],
                        status=RunStatus.RUNNING.value,
                        project=True,
                    )
                claimed = ClaimedRun(
                    run_id=run_id,
                    tenant_id=tenant_id,
                    attempt=int(row["attempt"]),
                    request_payload=dict(row["request_payload"] or {}),
                    kind=str(row["kind"] or "standard"),
                    created_by_user_id=row["created_by_user_id"],
                    created_by_tenant_id=row["created_by_tenant_id"],
                    workspace_id=row["workspace_id"],
                    execution_actor_user_id=row["execution_actor_user_id"],
                    execution_scopes=tuple(row["execution_scopes"] or ()),
                    queued_at=(
                        (_locked["queued_since"] or _locked["created_at"])
                        if previous_status == RunStatus.QUEUED.value else None
                    ),
                    previous_budget=(row["snapshot"] or {}).get("budget"),
                    segment_id=row["current_segment_id"],
                    progress_route=ProgressRoute(
                        tenant_id=tenant_id,
                        ancestor_run_ids=ancestors,
                        incognito=incognito_request(row["request_payload"]),
                    ),
                )
        if ended_mode is not None:
            await self._delete_checkpoint_of_ended_run(
                run_id, ended_mode, never_claimed=ended_never_claimed
            )
        if woken_parent:
            self._parents_to_wake.put(woken_parent)
        return claimed

    @staticmethod
    def _locked_binding(locked: Mapping[str, Any]) -> tuple[RunBinding, bool]:
        """A locked run's binding, and whether it has stored state to resume from.

        A prior attempt may have left a checkpoint. Only a declared restart with
        validated input can disregard it on claim.
        """
        binding = RunBinding(
            mode=str(locked["mode"]),
            workflow_contract=int(locked["workflow_contract"]),
        )
        return binding, int(locked["attempt"] or 0) > 0

    @classmethod
    def _binding_verdict(
        cls, locked: Mapping[str, Any], workflow_contracts: Mapping[str, int]
    ) -> BindingVerdict:
        """Judge a locked run's binding; a run this worker must leave alone raises.

        Raises:
            RunBindingNewer: The run is bound to a newer contract.
            WorkflowUnavailable: The run's mode is not registered here.
        """
        binding, stored = cls._locked_binding(locked)
        verdict = check_run_binding(
            binding, workflow_contracts, has_checkpoint_state=stored
        )
        if verdict is BindingVerdict.DEFER_NEWER:
            raise RunBindingNewer(
                run_id=str(locked["run_id"]),
                mode=binding.mode,
                bound_contract=binding.workflow_contract,
                worker_contract=workflow_contracts[binding.mode],
            )
        if verdict is BindingVerdict.UNAVAILABLE:
            raise WorkflowUnavailable(
                run_id=str(locked["run_id"]),
                mode=binding.mode,
                registered=tuple(workflow_contracts),
            )
        return verdict

    async def _claim_verdict_db(
        self,
        session: "AsyncSession",
        locked: Mapping[str, Any],
        workflow_contracts: Mapping[str, int],
        claimable: Any,
        restart_inputs: Mapping[str, type[BaseModel]] | None,
    ) -> BindingVerdict | None:
        """The binding verdict a claim acts on; ``None`` for a run held elsewhere that this worker could not run.

        A run bound to a newer contract or to a mode this process has not
        registered stops this worker's run claims (:meth:`_binding_verdict`
        raises), but only when this claim could take it: a run under a living
        lease belongs to its holder, and the claim takes nothing. Whether it
        could, *claimable* says by the database clock.

        Raises:
            RunBindingNewer: The run, which this claim could take, is bound to
                a newer contract.
            WorkflowUnavailable: The run, which this claim could take, belongs
                to a mode not registered here.
        """
        binding, stored = self._locked_binding(locked)
        schema = (restart_inputs or {}).get(binding.mode)
        if schema is not None and binding.workflow_contract < workflow_contracts.get(binding.mode, 0):
            body = (locked["request_payload"] or {}).get("body", {})
            try:
                schema.model_validate(body.get("workflow_input", {}))
            except ValidationError:
                return BindingVerdict.RETIRE_OLDER
            stored = False
        verdict = check_run_binding(
            binding, workflow_contracts, has_checkpoint_state=stored
        )
        if verdict in (BindingVerdict.DEFER_NEWER, BindingVerdict.UNAVAILABLE):
            takeable = await session.scalar(
                select(runs.c.run_id).where(
                    runs.c.run_id == str(locked["run_id"]), claimable
                )
            )
            if takeable is None:
                return None
            self._binding_verdict(locked, workflow_contracts)
        return verdict

    async def _end_for_binding_db(
        self,
        session: "AsyncSession",
        *,
        locked: Mapping[str, Any],
        tenant_id: str,
        verdict: BindingVerdict,
        workflow_contracts: Mapping[str, int],
        condition: Any,
    ) -> tuple[bool, str | None]:
        """End a run whose binding this worker cannot execute, with its children.

        Its active children are cancelled with ``parent_cancelled`` in the same
        transaction, through the one subtree walk of every ending run; a
        running child gets the cancel request its worker acts on.

        Returns:
            Whether the run ended (its row still met *condition*) and the
            parent its terminal write woke, if any.
        """
        run_id = str(locked["run_id"])
        now = time.time()
        ended = (
            await session.execute(
                update(runs)
                .where(runs.c.run_id == run_id, condition)
                .values(
                    status=RunStatus.CANCELLED.value,
                    finished_at=now,
                    **_terminal_timing_values(now),
                )
                .returning(
                    runs.c.kind,
                    runs.c.parent_run_id,
                    runs.c.request_payload,
                    runs.c.snapshot,
                    runs.c.attempt,
                )
            )
        ).first()
        if ended is None:
            return False, None
        await self._end_wait_db(session, tenant_id, run_id, locked["status"], now, locked["waiting_since"], ended[2])
        mode = str(locked["mode"])
        payload: dict[str, Any] = {
            "status": "cancelled",
            "reason": _BINDING_END_REASONS[verdict],
            "bound_contract": int(locked["workflow_contract"]),
        }
        if mode in workflow_contracts:
            payload["worker_contract"] = workflow_contracts[mode]
        woken_parent = await self._record_terminal_run_db(
            session,
            run_id=run_id,
            tenant_id=tenant_id,
            kind=str(ended[0] or "standard"),
            parent_run_id=ended[1],
            request_payload=dict(ended[2] or {}),
            status=RunStatus.CANCELLED.value,
            event_type=RUN_CANCELLED_EVENT,
            payload=payload,
            snapshot=dict(ended[3] or {}),
            attempt=int(ended[4] or 0) or None,
        )
        await self._end_subtree_db(
            session,
            run_id,
            RunStatus.CANCELLED.value,
            ended="ended for its workflow binding",
        )
        return True, woken_parent

    async def _end_outdated_waits_db(
        self, workflow_contracts: Mapping[str, int]
    ) -> list[tuple[str, str, bool]]:
        """End the outdated parked runs.

        Returns:
            Each ended run with its mode and whether it was never claimed.
        """
        outdated = [
            and_(runs.c.mode == mode, runs.c.workflow_contract < contract)
            for mode, contract in workflow_contracts.items()
        ]
        if run_binding.RETIRED_WORKFLOWS:
            outdated.append(runs.c.mode.in_(sorted(run_binding.RETIRED_WORKFLOWS)))
        if not outdated:
            return []
        async with self._session(DEFAULT_TENANT) as session:
            candidate_ids = (
                (
                    await session.execute(
                        select(runs.c.run_id)
                        .where(runs.c.status.in_(_WAITING_VALUES), or_(*outdated))
                        .order_by(
                            func.coalesce(runs.c.root_run_id, runs.c.run_id),
                            runs.c.run_id,
                        )
                    )
                )
                .scalars()
                .all()
            )
        ended: list[tuple[str, str, bool]] = []
        for candidate_id in candidate_ids:
            # One lineage per transaction, locked root to leaf and judged again
            # under the lock: no end holds the locks of another, and claims of
            # other workers wait at most for one lineage.
            async with self._session(DEFAULT_TENANT) as session:
                try:
                    locked, _root, _access = await self._lock_system_run_path_db(
                        session, candidate_id
                    )
                except RunNotFound:
                    continue
                if str(locked["status"]) not in _WAITING_VALUES:
                    continue
                binding, stored = self._locked_binding(locked)
                verdict = check_run_binding(
                    binding, workflow_contracts, has_checkpoint_state=stored
                )
                if verdict not in _BINDING_END_REASONS:
                    continue
                landed, woken_parent = await self._end_for_binding_db(
                    session,
                    locked=locked,
                    tenant_id=str(locked["tenant_id"]),
                    verdict=verdict,
                    workflow_contracts=workflow_contracts,
                    condition=runs.c.status.in_(_WAITING_VALUES),
                )
                if landed:
                    ended.append((candidate_id, binding.mode, not stored))
                self._register_post_commit_handoffs(
                    session,
                    swept_run_ids=[candidate_id] if landed else [],
                    woken_parent_ids=[woken_parent] if woken_parent else [],
                )
        return ended

    async def _cancel_outside_binding_db(
        self,
        *,
        mode: str,
        workflow_contracts: Mapping[str, int],
        actor_user_id: uuid.UUID | None,
    ) -> tuple[dict[str, int], list[tuple[str, str, tuple[str, ...]]]]:
        """Cancel the runs an admin ends for their binding, one lineage at a time.

        Returns:
            The counts for the caller and, per cancelled run, its id, its
            status after the cancel and every run of its tree.
        """
        server_contract = workflow_contracts.get(mode)
        outside = [runs.c.mode == mode]
        if server_contract is not None:
            outside.append(runs.c.workflow_contract > server_contract)
        async with self._session(DEFAULT_TENANT) as session:
            candidate_ids = (
                (
                    await session.execute(
                        select(runs.c.run_id)
                        .where(runs.c.status.notin_(_TERMINAL_VALUES), *outside)
                        # A parent is created before its children: its cancel
                        # takes them along instead of waking it for nothing.
                        .order_by(runs.c.created_at, runs.c.run_id)
                    )
                )
                .scalars()
                .all()
            )
        outcome = {"cancelled": 0, "cancel_requested": 0}
        trees: list[tuple[str, str, tuple[str, ...]]] = []
        for candidate_id in candidate_ids:
            # One lineage per transaction, locked root to leaf and judged again
            # under the lock, as the wait sweep does.
            async with self._session(DEFAULT_TENANT) as session:
                try:
                    locked, root, _access = await self._lock_system_run_path_db(
                        session, candidate_id
                    )
                except RunNotFound:
                    continue
                # A run already asked to stop (by an earlier cancel, or by its
                # parent's cancel in this pass) is neither asked nor audited
                # again.
                if (
                    str(locked["status"]) in _TERMINAL_VALUES
                    or str(locked["mode"]) != mode
                    or (
                        str(locked["status"]) == RunStatus.RUNNING.value
                        and bool(locked["cancel_requested"])
                    )
                    or (
                        server_contract is not None
                        and int(locked["workflow_contract"]) <= server_contract
                    )
                ):
                    continue
                woken = await self._cancel_row_db(
                    session,
                    candidate_id,
                    str(locked["tenant_id"]),
                    str(locked["status"]), locked["waiting_since"],
                    cascade_reason=ADMIN_CANCEL_REASON,
                )
                subtree = await self._cancel_live_subtree_db(
                    session, candidate_id, reason="parent_cancelled"
                )
                woken_parents = [*([woken] if woken is not None else []), *subtree.woken_parents]
                await append_resource_effects(
                    session,
                    tenant_id=str(locked["tenant_id"]),
                    actor_user_id=actor_user_id,
                    owner_user_id=root["created_by_user_id"],
                    action="run.cancelled_by_admin",
                    resource_type="run",
                    resource_id=candidate_id,
                    scope="runs",
                    detail={
                        "mode": mode,
                        "bound_contract": int(locked["workflow_contract"]),
                        "server_contract": server_contract,
                    },
                )
                status = str((await self._row_db(session, candidate_id)).status)
                outcome[
                    "cancelled" if status in _TERMINAL_VALUES else "cancel_requested"
                ] += 1
                trees.append((candidate_id, status, subtree.run_ids))
                self._register_post_commit_handoffs(
                    session, woken_parent_ids=woken_parents
                )
        return outcome, trees

    async def _delete_checkpoint_of_ended_run(
        self, run_id: str, mode: str, *, never_claimed: bool
    ) -> None:
        """Delete the checkpoint of a run its binding ended, after the commit.

        A failed deletion leaves the checkpoint until the run is removed,
        whose cleanup is strict; the run itself stays ended.
        """
        if self._checkpoint_cleanup is None:
            return
        try:
            await self._checkpoint_cleanup(run_id, mode, never_claimed=never_claimed)
        except RunCleanupFailed:
            log.warning(
                "Run %s ended for its workflow binding; its checkpoint could not "
                "be deleted and stays until the run is removed.",
                run_id,
            )

    async def _cancel_requested_db(self, run_ids: dict[str, str]) -> set[str]:
        if not run_ids:
            return set()
        async with self._session(DEFAULT_TENANT) as session:
            rows = (
                (
                    await session.execute(
                        select(runs.c.run_id).where(
                            runs.c.run_id.in_(list(run_ids)),
                            runs.c.cancel_requested.is_(True),
                        )
                    )
                )
                .scalars()
                .all()
            )
            return set(rows)

    async def _dispatch_status_db(self, run_id: str, tenant_id: str) -> str | None:
        async with self._session(tenant_id) as session:
            return (
                await session.execute(
                    select(runs.c.status).where(runs.c.run_id == run_id)
                )
            ).scalar_one_or_none()

    async def _queued_capacity(self, session, condition) -> list[tuple[str, str, bool, TierLane]]:
        """Choose at most the free slots per actor without locking or claiming work."""
        from inqtrix.storage.budget_orm import run_budget_accounts as accounts

        actor = runs.c.execution_actor_user_id
        queued = and_(runs.c.status == RunStatus.QUEUED.value, condition)
        active = (
            select(actor.label("actor"), func.count().label("occupied"))
            .where(runs.c.status == RunStatus.RUNNING.value, runs.c.parent_run_id.is_(None),
                   actor.in_(select(actor).where(queued)))
            .group_by(actor).subquery()
        )
        # A stop or a lost grant must reach the locked claim even while all
        # slots are occupied. This read only selects deliveries, never authorizes.
        permissions = [p.value for p in share_permissions_satisfying("run", SharePermission.EDIT)]
        authorized = and_(
            exists(select(1).where(
                users.c.tenant_id == runs.c.tenant_id, users.c.id == actor, users.c.disabled_at.is_(None),
            )),
            or_(actor == runs.c.created_by_user_id,
                self._share_permission_expr(runs.c.tenant_id, actor).in_(permissions)),
        )
        rows = await session.execute(
            select(runs.c.run_id, runs.c.tenant_id, actor, runs.c.parent_run_id, runs.c.cancel_requested, authorized,
                   func.coalesce(active.c.occupied, 0), runs.c.started_at, func.coalesce(accounts.c.tier, runs.c.mode))
            .select_from(runs)
            .outerjoin(active, active.c.actor == actor)
            .outerjoin(accounts, and_(accounts.c.tenant_id == runs.c.tenant_id, accounts.c.run_id == runs.c.run_id))
            .where(queued)
            .order_by(runs.c.started_at.is_(None), func.coalesce(runs.c.queued_since, runs.c.created_at), runs.c.run_id)
        )
        assigned: dict[uuid.UUID, int] = {}
        result = []
        for rid, tenant, user, parent, cancelling, allowed, occupied, started, tier in rows:
            ready = True
            if allowed and user is not None and parent is None and not cancelling and self._max_concurrent_per_user is not None:
                used = assigned.get(user, occupied)
                ready = used < self._max_concurrent_per_user
                if ready:
                    assigned[user] = used + 1
            result.append((rid, tenant, ready, lane_for(tier, continuing=parent is not None or started is not None)))
        return result

    async def _expire_db(self, session: "AsyncSession") -> None:
        """End what expired, in *session*'s transaction: waits past their TTL, queued runs nobody took, stuck rows.

        The sweep runs it, and so do the writes whose admission counts what
        it ends (submit, resume). A lineage whose root another transaction
        holds is skipped, never waited for: the next pass takes it.
        """
        woken_parents: list[str] = []
        # Waiting TTL: a parked run is auto-cancelled with a visible
        # reason naming WHAT was awaited — a human decision
        # (``approval_timeout``) or child runs that never all ended
        # (``children_timeout``) — never silently forever (memory-store
        # parity). Runs BEFORE the stuck-row failsafe so a timed-out
        # wait goes terminal cleanly instead of being deleted as stuck.
        # Probe candidates without locks, then acquire each complete lineage
        # root-to-leaf before the CAS. This is the same order used by cancel
        # and worker terminalization; cleanup never introduces a reverse edge.
        timed_out: list[tuple[Any, str]] = []
        for statuses, reason in (
            (
                (
                    RunStatus.WAITING_FOR_APPROVAL.value,
                    RunStatus.WAITING_FOR_INPUT.value,
                ),
                "approval_timeout",
            ),
            ((RunStatus.WAITING_FOR_CHILDREN.value,), "children_timeout"),
        ):
            candidate_ids = (
                (
                    await session.execute(
                        select(runs.c.run_id)
                        .where(
                            runs.c.status.in_(statuses),
                            runs.c.waiting_since.isnot(None),
                            runs.c.waiting_since
                            < time.time() - self._waiting_ttl_seconds,
                        )
                        .order_by(
                            func.coalesce(runs.c.root_run_id, runs.c.run_id),
                            runs.c.run_id,
                        )
                    )
                )
                .scalars()
                .all()
            )
            for candidate_id in candidate_ids:
                try:
                    path = await self._lock_system_run_path_db(
                        session, candidate_id, skip_locked=True
                    )
                except RunNotFound:
                    continue
                now = time.time()
                swept = (
                    await session.execute(
                        update(runs)
                        .where(
                            runs.c.run_id == candidate_id,
                            runs.c.status.in_(statuses),
                            runs.c.waiting_since.isnot(None),
                            runs.c.waiting_since
                            < time.time() - self._waiting_ttl_seconds,
                        )
                        .values(
                            status=RunStatus.CANCELLED.value,
                            cancel_requested=True,
                            finished_at=now,
                            **_terminal_timing_values(now),
                        )
                        .returning(
                            runs.c.run_id,
                            runs.c.tenant_id,
                            runs.c.kind,
                            runs.c.parent_run_id,
                            runs.c.request_payload,
                            runs.c.snapshot,
                            runs.c.attempt,
                        )
                    )
                ).first()
                if swept is not None:
                    await self._end_wait_db(session, swept[1], candidate_id, path.target["status"], now, path.target["waiting_since"], path.target["request_payload"])
                    timed_out.append((swept, reason))
        for waited, reason in timed_out:
            waited_id = waited[0]
            log.warning(
                "Run %s waited longer than %d seconds and was automatically cancelled "
                "(%s).",
                waited_id,
                int(self._waiting_ttl_seconds),
                reason,
            )
            payload = {
                "status": "cancelled",
                "reason": reason,
                "snapshot": dict(waited[5] or {}),
            }
            woken_parent = await self._record_terminal_run_db(
                session,
                run_id=waited_id,
                tenant_id=waited[1],
                kind=str(waited[2] or "standard"),
                parent_run_id=waited[3],
                request_payload=dict(waited[4] or {}),
                status=RunStatus.CANCELLED.value,
                event_type=RUN_CANCELLED_EVENT,
                payload=payload,
                snapshot=dict(waited[5] or {}),
                attempt=int(waited[6] or 0) or None,
            )
            if woken_parent:
                woken_parents.append(woken_parent)
            # After every candidate ended with its own reason: a timed-out
            # child keeps approval_timeout, its live siblings and
            # descendants go with the parent.
            await self._end_subtree_db(
                session,
                waited_id,
                RunStatus.CANCELLED.value,
                ended="timed out waiting",
            )
        self._register_post_commit_handoffs(
            session,
            swept_run_ids=[row[0] for row, _reason in timed_out],
            woken_parent_ids=woken_parents,
        )
        # Queued-TTL failsafe: a run nobody consumed within the generous
        # window fails with a typed error instead of waiting for the
        # hard age cap. The API process sweeps, so it fires precisely in
        # the deployment shape that has ZERO workers; the window is sized
        # far above any legitimate backlog wait.
        queued_expired = list(
            (
                await session.execute(
                    select(runs.c.run_id).where(
                        runs.c.status == RunStatus.QUEUED.value,
                        # Fresh submits leave queued_since NULL (only a
                        # resume or child-wake sets it), so the age falls
                        # back to created_at — otherwise the sweep would
                        # be blind to exactly its target case. Historical
                        # NULL rows older than the window are swept too,
                        # deliberately: they ARE the stuck shape.
                        func.coalesce(
                            runs.c.queued_since, runs.c.created_at
                        )
                        < time.time() - self._queued_ttl_seconds,
                    )
                )
            )
            .scalars()
            .all()
        )
        if queued_expired:
            log.warning(
                "%d runs waited longer than %d seconds for an execution worker; "
                "attempting to mark them as failed: %s",
                len(queued_expired),
                int(self._queued_ttl_seconds),
                ", ".join(queued_expired[:5]),
            )
            queued_woken = await self._recover_orphans_db(
                session,
                candidate_ids=queued_expired,
                error={
                    "message": (
                        f'The run waited longer than {int(self._queued_ttl_seconds)} seconds for an execution worker and was terminated.'
                    ),
                    "type": "queued_timeout",
                },
                # Re-assert the TTL predicate under the row lock: a run a
                # worker claimed (or re-queued) since the select above
                # must survive this pass.
                candidate_guard=and_(
                    runs.c.status == RunStatus.QUEUED.value,
                    func.coalesce(runs.c.queued_since, runs.c.created_at)
                    < time.time() - self._queued_ttl_seconds,
                ),
            )
            self._register_post_commit_handoffs(
                session,
                swept_run_ids=[],
                woken_parent_ids=queued_woken,
            )
        # Stuck-row failsafe: rows still non-terminal after the hard age
        # cap are force-FAILED, in every queue mode — after this long no
        # worker legitimately owns them, and attempt fencing absorbs any
        # zombie write. The terminal write emits the terminal event an
        # attached stream has been waiting for and starts the ordinary
        # completed-TTL retention clock that deletes the payload later.
        # Waiting rows are NOT stuck: the waiting-TTL sweep above is
        # their visible lifecycle end.
        stuck_ids = list(
            (
                await session.execute(
                    select(runs.c.run_id).where(
                        runs.c.status.notin_(_TERMINAL_VALUES),
                        runs.c.status.notin_(_WAITING_VALUES),
                        func.coalesce(
                            runs.c.active_started_at,
                            runs.c.queued_since,
                            runs.c.created_at,
                        )
                        < time.time() - _STUCK_ROW_MAX_AGE_SECONDS,
                    )
                )
            )
            .scalars()
            .all()
        )
        if stuck_ids:
            # Announcement of the pass, not its outcome: the per-row
            # warnings below report what actually landed (the status CAS
            # may skip rows that turned terminal in the meantime).
            log.warning(
                "%d run rows older than %d days have no terminal state; attempting to "
                "mark them as failed: %s",
                len(stuck_ids),
                int(_STUCK_ROW_MAX_AGE_SECONDS // 86_400),
                ", ".join(stuck_ids[:5]),
            )
            stuck_woken = await self._recover_orphans_db(
                session,
                candidate_ids=stuck_ids,
                error=_EXECUTION_LOST_ERROR,
            )
            self._register_post_commit_handoffs(
                session,
                swept_run_ids=[],
                woken_parent_ids=stuck_woken,
            )

    async def _sweep_retained_runs(self, *criteria: Any) -> None:
        """Delete what one retention rule lets go, batch by batch, each candidate with its subtree.

        A batch reads its candidates without a lock and deletes their
        checkpoint threads outside every lock and transaction; then one
        transaction per batch deletes the rows and takes each lineage root
        with ``FOR UPDATE SKIP LOCKED``: a root another transaction (a second
        sweep) holds is skipped for a later pass, never waited for. A failed
        cleanup keeps its rows as anchors for a later pass.
        """
        # A saved private conversation owns its originals until explicit
        # aggregate deletion. Registry rows in deletion/retry states remain
        # owned by that saga, never by the generic run TTL sweeper.
        retained_session = and_(
            runs.c.kind.in_(("agent", "agent_child")),
            exists(select(agent_sessions.c.id).where(
                agent_sessions.c.id == runs.c.session_id,
                agent_sessions.c.tenant_id == runs.c.tenant_id,
                agent_sessions.c.created_by_user_id.is_not_distinct_from(runs.c.created_by_user_id),
                agent_sessions.c.workspace_id.is_not_distinct_from(runs.c.workspace_id),
            )),
        )
        criteria = (*criteria, ~retained_session)
        after = ""
        while True:
            batch = await self._retention_batch_db(criteria, after)
            if not batch:
                return
            after = batch[-1][0]
            cleaned: list[str] = []
            for run_id, subtree in batch:
                if any(child["status"] not in _TERMINAL_VALUES for child in subtree):
                    continue
                try:
                    await self._cleanup_checkpoints(subtree)
                except RunCleanupFailed:
                    # The callback reported its failure; the rows stay.
                    continue
                cleaned.append(run_id)
            if cleaned:
                await self._delete_retained_batch_db(cleaned, criteria)

    async def _retention_batch_db(
        self, criteria: tuple[Any, ...], after: str
    ) -> list[tuple[str, list[dict[str, Any]]]]:
        """The next retention candidates after *after* in id order, each with its subtree, read without a lock."""
        async with self._session(DEFAULT_TENANT) as session:
            candidate_ids = (
                await session.execute(
                    select(runs.c.run_id)
                    .where(*criteria, runs.c.run_id > after)
                    .order_by(runs.c.run_id)
                    .limit(_RETENTION_BATCH_SIZE)
                )
            ).scalars().all()
            return [
                (run_id, await self._lock_run_subtree_db(session, run_id, for_update=False))
                for run_id in candidate_ids
            ]

    async def _delete_retained_batch_db(
        self, run_ids: list[str], criteria: tuple[Any, ...]
    ) -> None:
        """Delete one batch of retention candidates with their subtrees, shares and effects, in one transaction."""
        async with self._session(DEFAULT_TENANT) as session:
            for run_id in run_ids:
                try:
                    await self._lock_system_run_path_db(session, run_id, skip_locked=True)
                except RunNotFound:
                    continue
                still_due = (
                    await session.execute(
                        select(runs.c.run_id).where(runs.c.run_id == run_id, *criteria)
                    )
                ).first()
                if still_due is None:
                    continue
                subtree = await self._lock_run_subtree_db(session, run_id)
                if any(child["status"] not in _TERMINAL_VALUES for child in subtree):
                    continue
                await self._delete_retained_tree_db(session, run_id, subtree)

    async def _delete_retained_tree_db(
        self, session: "AsyncSession", run_id: str, subtree: list[dict[str, Any]]
    ) -> None:
        """Revoke the shares of a retained tree, record its deletion, delete it; its lineage and subtree are locked."""
        for child in subtree:
            recipients = await revoke_resource_shares(
                session,
                tenant_id=child["tenant_id"],
                resource_type="run",
                resource_id=child["run_id"],
                revoked_by_user_id=None,
            )
            await append_resource_effects(
                session,
                tenant_id=child["tenant_id"],
                actor_user_id=None,
                owner_user_id=child["created_by_user_id"],
                action="run.retention_deleted",
                resource_type="run",
                resource_id=child["run_id"],
                scope="runs",
                additional_targets=recipients,
            )
        await session.execute(delete(runs).where(runs.c.run_id == run_id))

    async def _recover_orphans_db(
        self,
        session: "AsyncSession",
        *,
        candidate_ids: list[str] | None = None,
        error: dict[str, str] | None = None,
        candidate_guard: Any | None = None,
    ) -> list[str]:
        """Fail active rows that no process will ever execute again.

        Two callers share this per-candidate lock → CAS → terminal-event
        path: the once-per-process restart sweep and the pre-filtered id
        lists of the lost-execution fence, the queued TTL and the stuck-row
        failsafe. The restart sweep (``candidate_ids=None``) selects every
        open row created before this store was built, parked ones
        included: without a queue worker their work lived in the earlier
        process, so none of them can go on. A row this process created is
        never a candidate, however late the sweep runs. The explicit
        branch never touches a parked row. The status CAS is the true
        guard: a candidate that finished or got claimed in the meantime is
        skipped silently. All CAS run before any terminal write, so the
        parents and children of an earlier process end in one pass, each
        with its own error, and no parent is woken. Once every candidate
        failed, what is left alive below one is cancelled with
        ``parent_failed``. The explicit branch skips a lineage whose root
        another transaction holds (a later pass takes it); the restart sweep
        waits for it, since its flag clears with its commit.

        The restart selection assumes a SINGLE API process in no-queue
        durable mode (the documented deployment shape): a second process
        sharing the database would lose every open run it created before
        this store was built, running and parked ones alike. Multi replica
        deployments use the queue backend.
        """
        if error is None:
            error = {
                "message": "A server restart interrupted the run.",
                "type": "server_restarted",
            }
        restart = candidate_ids is None
        if restart:
            # Without a queue worker the work of every open run an earlier
            # process created, a parked one's included, lived in that
            # process. A row this process created is never a candidate.
            live = (
                runs.c.status.notin_(_TERMINAL_VALUES),
                runs.c.created_at < self._own_rows_since,
            )
            status_filter = and_(*live)
        else:
            # Explicit candidates were pre-filtered by their caller; the
            # broader non-terminal/non-waiting predicate additionally
            # covers stray states nothing here writes (retention parity
            # with the historical stuck delete). ``candidate_guard`` lets
            # a caller whose selection can be OUTRACED (the queued-TTL: a
            # worker may claim between select and this pass) re-assert
            # its own predicate so a freshly claimed row survives.
            live = (
                runs.c.status.notin_(_TERMINAL_VALUES),
                runs.c.status.notin_(_WAITING_VALUES),
                *([candidate_guard] if candidate_guard is not None else []),
            )
            status_filter = and_(*live, runs.c.run_id.in_(candidate_ids))
        # One canonical, lineage-grouped ordering for BOTH branches: the
        # per-candidate path locks root before descendants, and every
        # concurrent maintenance pass must acquire cross-lineage locks in
        # this same order or two passes deadlock.
        candidate_ids = (
            (
                await session.execute(
                    select(runs.c.run_id)
                    .where(status_filter)
                    .order_by(
                        func.coalesce(runs.c.root_run_id, runs.c.run_id),
                        runs.c.root_run_id.isnot(None),
                        runs.c.run_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        rows = []
        for candidate_id in candidate_ids:
            try:
                path = await self._lock_system_run_path_db(
                    session, candidate_id, skip_locked=not restart
                )
            except RunNotFound:
                continue
            now = time.time()
            row = (
                await session.execute(
                    update(runs)
                    .where(runs.c.run_id == candidate_id, *live)
                    .values(
                        status=RunStatus.FAILED.value,
                        finished_at=now,
                        error=error,
                        **_terminal_timing_values(now),
                    )
                    .returning(
                        runs.c.run_id,
                        runs.c.tenant_id,
                        runs.c.kind,
                        runs.c.parent_run_id,
                        runs.c.request_payload,
                        runs.c.snapshot,
                        runs.c.attempt,
                    )
                )
            ).first()
            if row is not None:
                await self._end_wait_db(session, row[1], candidate_id, path.target["status"], now, path.target["waiting_since"], path.target["request_payload"])
                rows.append(row)
        woken_parents: list[str] = []
        for row in rows:
            run_id = row[0]
            log.warning(
                "Orphaned run %s marked as failed (%s).",
                run_id,
                error["type"],
            )
            payload = {
                "status": "failed",
                "error": error,
                "snapshot": dict(row[5] or {}),
            }
            woken_parent = await self._record_terminal_run_db(
                session,
                run_id=run_id,
                tenant_id=row[1],
                kind=str(row[2] or "standard"),
                parent_run_id=row[3],
                request_payload=dict(row[4] or {}),
                status=RunStatus.FAILED.value,
                event_type=RUN_FAILED_EVENT,
                payload=payload,
                snapshot=dict(row[5] or {}),
                attempt=int(row[6] or 0) or None,
            )
            if woken_parent:
                woken_parents.append(woken_parent)
            # After every candidate failed with its own error: what is left
            # alive below (a parked child) goes with the failed run.
            await self._end_subtree_db(
                session,
                run_id,
                RunStatus.FAILED.value,
                ended=f"failed ({error['type']})",
            )
        return woken_parents


def _row_view(row: Any) -> _RowView:
    """The record view of a full ``runs`` row."""
    payload = row["request_payload"] or {}
    return _record_view(
        row,
        # Persisted inside the replay payload (no column): the child's
        # idempotency key for kernel tool re-execution.
        origin_key=(payload.get("body") or {}).get("origin_key"),
        work_profile=(payload.get("body") or {}).get("work_profile"),
        # TOP LEVEL, not under "body": the submitted question is its own
        # payload key (``origin_key`` is the one that lives in ``body``).
        question_full=payload.get("question"),
    )


def _summary_view(row: Any) -> _RowView:
    """The record view of a :func:`_summary_select` row."""
    body = row["_payload_body"] or {}
    return _record_view(
        row,
        origin_key=body.get("origin_key"),
        work_profile=body.get("work_profile"),
        question_full=row["_question_full"],
    )


def _summary_select():
    """The columns a run summary reads, for every list of summaries.

    A list renders summaries only, so it never loads a run's result (a deep
    report stores about a quarter of a megabyte) or its whole request
    payload: the small ``body`` object and the question are read by path.
    Every path read decompresses a stored payload again, so the summary
    takes two, not one per key.
    """
    payload = runs.c.request_payload
    return select(
        runs.c.run_id,
        runs.c.status,
        runs.c.question,
        runs.c.stack_name,
        runs.c.workspace_id,
        runs.c.mode,
        runs.c.agent_overrides,
        runs.c.created_at,
        runs.c.started_at,
        runs.c.finished_at,
        runs.c.segment_count,
        runs.c.event_seq,
        runs.c.current_segment_id,
        runs.c.queued_since,
        runs.c.active_started_at,
        runs.c.active_seconds,
        runs.c.waiting_seconds,
        runs.c.queued_seconds,
        runs.c.waiting_since,
        runs.c.snapshot,
        runs.c.error,
        runs.c.kind,
        runs.c.parent_run_id,
        runs.c.root_run_id,
        runs.c.session_id,
        runs.c.cancel_requested,
        runs.c.created_by_user_id,
        runs.c.created_by_tenant_id,
        payload["body"].label("_payload_body"),
        payload["question"].as_string().label("_question_full"),
    )


def _record_view(
    row: Any,
    *,
    origin_key: Any,
    work_profile: Any,
    question_full: Any,
) -> _RowView:
    return _RowView(
        run_id=row["run_id"],
        status=row["status"],
        question=row["question"],
        stack_name=row["stack_name"],
        workspace_id=row["workspace_id"],
        mode=row["mode"],
        agent_overrides=dict(row["agent_overrides"] or {}),
        created_at=row["created_at"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        segment_count=int(row["segment_count"] or 0),
        event_seq=int(row["event_seq"] or 0),
        current_segment_id=row["current_segment_id"],
        queued_since=row["queued_since"],
        active_started_at=row["active_started_at"],
        active_seconds=float(row["active_seconds"] or 0.0),
        waiting_seconds=float(row["waiting_seconds"] or 0.0),
        queued_seconds=float(row["queued_seconds"] or 0.0),
        waiting_since=row["waiting_since"],
        snapshot=dict(row["snapshot"] or {}),
        error=dict(row["error"]) if row["error"] else None,
        kind=row["kind"] or "standard",
        parent_run_id=row["parent_run_id"],
        root_run_id=row["root_run_id"],
        session_id=row["session_id"],
        origin_key=origin_key,
        work_profile=work_profile,
        question_full=question_full,
        cancel_requested=bool(row["cancel_requested"]),
    )


def _workspace_matches_row(row: Any, workspace_id: str | None) -> bool:
    return workspace_id is None or row["workspace_id"] == workspace_id


def _visible_row(row: Any, visible_to: "UserContext | None") -> bool:
    """SQL-row twin of the in-memory visibility predicate."""
    if visible_to is None:
        return row["created_by_user_id"] is None
    return (
        row["created_by_user_id"] is not None
        and row["created_by_user_id"] == visible_to.principal.user_id
        and row["created_by_tenant_id"] == visible_to.principal.tenant_id
    )
