"""Shared scaffolding for the durable job stores (runs and reindex).

:class:`~inqtrix.runs.postgres_store.PostgresRunStore` and
:class:`~inqtrix.runs.indexing_postgres.PostgresIndexingJobStore` are
two durable stores over the same shape: one async implementation per operation
on the process loop, and a sync name for job bodies on threads.
The schema-agnostic plumbing is genuinely identical between them, so it
lives here once, the same way
:class:`~inqtrix.runs.stream_queue.StreamJobQueue` and
:class:`~inqtrix.worker.loop.BaseWorkerLoop` share the queue and
worker-loop mechanics:

* ``_call``, the name sync code on a thread uses for an async operation,
  plus ``aclose``/``_session``;
* the no-queue in-process dispatch (``_dispatch_pending`` /
  ``_run_segment``), a template method whose claim, handle, and
  terminal-on-success steps are subclass hooks;
* the lifecycle of the store's tail (``runs/event_tail.py``): a store
  whose jobs have an event stream sets one, and its close stops it first;
* the lease a worker's claim holds in the job's row (``lease_until``): the
  condition a claim takes a row under, what it writes, the renewal, and the
  reconcile's look for leases that ran out, all by the database clock.

What stays per-store is everything schema-bearing: the SQL bodies, the
run store's share/audit/owner_user_id/result surface, and the indexing
store's history-cap / active-collection / progress semantics.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
import time
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Coroutine

from sqlalchemy import Float, and_, event, literal_column, or_, select, true, tuple_, update

from inqtrix import aio
from inqtrix.harness.contracts.capacity import TierLane
from inqtrix.harness.contracts.segments import CancelSignal
from inqtrix.storage.db import build_session_factory, tenant_session
from inqtrix.urls import sanitize_error

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

    from inqtrix.runs.event_tail import TailHub

log = logging.getLogger(__name__)

DEFAULT_TENANT = "default"

# Worker-side terminal writes retry through transient storage outages:
# losing that one write leaves the row non-terminal with nobody executing
# it. 5 attempts with 1→2→4→8 s backoff sleeps; the cap only matters if
# the attempt count is ever raised. Worst case per exhausted loop is
# attempts x statement timeout plus the sleeps, during which the worker
# thread keeps holding its execution slot — bounded by configuration,
# never unbounded.
_TERMINAL_WRITE_ATTEMPTS = 5
_TERMINAL_WRITE_BACKOFF_START_SECONDS = 1.0
_TERMINAL_WRITE_BACKOFF_CAP_SECONDS = 15.0

# Lost-execution fence (no-queue mode): active rows whose id is absent
# from the in-process registry are terminalized by the recovery step, which
# the API process runs on a clock of this interval, without a reader or an
# open stream. The grace period only shields the submit→claim and
# wake→dispatch windows — ownership is decided by registry membership,
# never by age.
_EXECUTION_LOST_GRACE_SECONDS = 60.0
_EXECUTION_LOST_CHECK_INTERVAL_SECONDS = 15.0

# A restart sweep that failed is tried again by the recovery step, at most
# this often, so a row it cannot end costs one wait per interval; the
# lost-execution fence keeps the same interval.
_RESTART_SWEEP_RETRY_SECONDS = _EXECUTION_LOST_CHECK_INTERVAL_SECONDS

DATABASE_NOW = literal_column("date_part('epoch', now())", type_=Float)
"""The database clock in epoch seconds, as every time column of the job tables counts.

A lease is written and judged by this clock alone, so a worker host whose clock is off neither hands a healthy job
to another worker nor keeps a dead one. ``now()`` is the start of the transaction: one instant for every statement of
a claim, so a lease never seems to run out sooner than it does and never reaches past the true now plus its length.
``date_part`` gives ``double precision``, the type of the column (``EXTRACT`` would give ``numeric``)."""


def claim_condition(
    status: Any,
    lease_until: Any,
    *,
    queued: str,
    running: Sequence[str],
    allow_takeover: bool,
    force_takeover: bool = False,
) -> Any:
    """The rows a claim may take, judged by the database clock.

    A queued row every claim takes. A row in one of the *running* statuses a claim takes once its lease ran out; a
    redelivery (*allow_takeover*) also when it holds none, as a claim of a process that renews nothing leaves it; the
    account erasure (*force_takeover*) always. A living lease no other claim takes, so a duplicate message cannot
    take a job from a holder that still renews it.
    """
    if force_takeover:
        takeable: Any = true()
    else:
        takeable = lease_until < DATABASE_NOW
        if allow_takeover:
            takeable = or_(takeable, lease_until.is_(None))
    return or_(status == queued, and_(status.in_(running), takeable))


def lease_renewal(
    key: Any,
    attempts: Mapping[str, int],
    *,
    worker_id: str,
    running: Sequence[str],
    lease_seconds: float,
) -> Any:
    """The one statement that renews the leases a worker holds at exactly the given attempts.

    A row another worker took over, or that this worker's account erasure claimed anew, has another holder or attempt
    and keeps its lease. A row another transaction holds is skipped, never waited for: a claim locks a lineage root
    to leaf, and a renewal of many rows in another order could deadlock with it; the next beat renews the row. The
    statement returns the ids it renewed.
    """
    table = key.table
    held = (
        select(key)
        .where(
            tuple_(key, table.c.attempt).in_(list(attempts.items())),
            table.c.claimed_by == worker_id,
            table.c.status.in_(running),
        )
        .with_for_update(skip_locked=True)
    )
    return (
        update(table)
        .where(key.in_(held))
        .values(lease_until=DATABASE_NOW + lease_seconds)
        .returning(key)
    )


def expired_leases(key: Any, *, running: Sequence[str], grace_seconds: float) -> Any:
    """The running rows whose lease ran out longer than *grace_seconds* ago by the database clock, with tenant and attempt.

    A row without a lease never compares as run out: nothing promised to renew it.
    """
    table = key.table
    return select(key, table.c.tenant_id, table.c.attempt).where(
        table.c.status.in_(running),
        table.c.lease_until < DATABASE_NOW - grace_seconds,
    )


@dataclass
class _LocalJob:
    """In-process execution state for one job (no-queue mode only)."""

    lane: TierLane = TierLane.CONTINUATION
    work: Any = field(repr=False, default=None)
    cancel_event: CancelSignal = field(default_factory=CancelSignal)
    parked: bool = False
    """The job's run sits in a waiting status (agent interrupt): the
    dispatch worker keeps ``work`` so a resume can re-dispatch it."""
    park_in_flight: bool = False
    """Set between ``mark_waiting`` and the parking worker's unwind
    (its ``finally``). A resume landing in that window must defer its
    re-dispatch to the unwind (``resume_requested``) — dispatching
    earlier would run the closure on two threads at once."""
    resume_requested: bool = False
    """A resume arrived while ``park_in_flight``; the parking worker's
    unwind performs the deferred re-dispatch."""


def resolve_orphan_sweep(queue: Any, recover_orphans: bool | None) -> bool:
    """Whether this store instance may run the blanket orphan sweep.

    In the run store the sweep fails every open row a previous process
    created, parked ones included; the stores of indexing, upload and
    deletion apply their own rules to it. It is only correct for the
    documented single-process no-queue deployment.
    ``recover_orphans`` therefore overrides the historical ``queue is
    None`` inference: the queue-backed worker constructs its store with
    ``queue=None`` (claim-mode wiring) but must NOT sweep — Valkey
    stream reclaim is its crash-recovery path. ``None`` keeps the
    inference for existing constructors (API single-process unchanged).
    """
    if recover_orphans is None:
        return queue is None
    return bool(recover_orphans)


class ClaimDeferred(Exception):
    """The queued job remains runnable when a personal slot becomes free."""


class DurableJobStoreBase:
    """The schema-agnostic half of a durable Postgres job store.

    Subclasses set two class attributes (``_dispatch_thread_prefix``,
    ``_job_kind``) and implement the schema-bearing hooks (``_claim_db``,
    ``_make_handle`` or, where the handle needs the claim,
    ``_make_claimed_handle``, ``_auto_complete``, plus the public ``fail``
    the no-queue worker calls). The ``__init__`` here builds the session factory on
    the engine of the process and owns the in-process dispatch bookkeeping;
    subclasses add their own sizing/retention/audit state after calling
    ``super()``.
    """

    _dispatch_thread_prefix: str = "inqtrix-job"
    _job_kind: str = "Durable job"

    # In-process execution slots, set by each store that actually dispatches.
    # DELIBERATELY declared without a value: subclasses also read it as the
    # ceiling of their queue-full admission check, where a silent default
    # would not mean "dispatches nothing" but "already at capacity" -- an
    # inherited zero turns ``running >= max_concurrent`` permanently true and
    # rejects work that should have been admitted. A store that forgets the
    # assignment therefore raises AttributeError at first read instead of
    # quietly refusing jobs. A store that never dispatches (upload, whose work
    # is composed by UploadOperationService) never reads it at all.
    _max_concurrent: int

    def __init__(
        self,
        *,
        engine: "AsyncEngine",
        app_role: str,
        worker_id: str,
        queue: Any,
        recover_orphans: bool | None = None,
        lease_seconds: float | None = None,
    ) -> None:
        if lease_seconds is not None and float(lease_seconds) <= 0:
            raise ValueError(f"lease_seconds must be > 0, got {lease_seconds}")
        self._session_factory = build_session_factory(engine)
        self._app_role = app_role
        self._worker_id = worker_id
        self._queue = queue
        self._lease_seconds = None if lease_seconds is None else float(lease_seconds)
        # Guards the registry below for moments only, so the loop may take it:
        # nothing holds it across a bridge or an await.
        self._lock = threading.RLock()
        self._local: dict[str, _LocalJob] = {}
        self._pending: deque[str] = deque()
        self._dispatch_requested = False
        self._running_count = 0
        self._dispatcher: asyncio.Task[None] | None = None
        self._segments: set[asyncio.Task[None]] = set()
        self._segment_threads: set[threading.Thread] = set()
        # Set by a store whose jobs have an event stream; its close stops it first.
        self._tail: TailHub | None = None
        self._closing = False
        self._closed = False
        self._close_task: asyncio.Task[None] | None = None
        # In-process execution: queued/running rows from a previous
        # process are unrecoverable orphans (their work closures died
        # with it). Swept when the process starts and, after a failure, by
        # the recovery step; queue-mode API processes never sweep — workers
        # own those rows. The sweep
        # is decoupled from the queue-mode inference via
        # ``recover_orphans`` because the inference is WRONG for one
        # constructor: the queue-backed WORKER also builds its store
        # with ``queue=None`` (worker-claim wiring, not in-process
        # ownership) and must pass an explicit ``False`` — its
        # crash-recovery path is stream reclaim, and the blanket sweep
        # would fail every open run of the deployment on worker start.
        #
        # ``_recovers_orphans`` is the standing capability (it also
        # gates the lost-execution fence); ``_sweep_orphans`` is the
        # restart-sweep flag. Both stores clear it once a sweep committed
        # (``_retire_restart_sweep_after_commit``), so a pass that rolls
        # back leaves it to a later one.
        self._recovers_orphans = resolve_orphan_sweep(queue, recover_orphans)
        self._sweep_orphans = self._recovers_orphans
        # The restart sweep ends only rows created before this store existed.
        # Every row this process creates is stamped no earlier than this
        # point (each store clamps the stamp when it creates a row), so no
        # sweep touches one, however late it runs and whatever the wall
        # clock does.
        self._own_rows_since = time.time()
        # Monotonic time of the last restart sweep attempt (None: none yet).
        self._restart_sweep_tried_at: float | None = None
        self._last_execution_lost_check: float | None = None

    # -- async bridge ----------------------------------------------------- #

    @property
    def worker_id(self) -> str:
        """Identity this process stamps into ``claimed_by``."""
        return self._worker_id

    @property
    def lease_seconds(self) -> float | None:
        """How long a claim of this store keeps its row alive without a renewal.

        Only the worker process, whose loops renew, builds its stores with a lease; ``None`` (the API process) means
        its claims hold none.
        """
        return self._lease_seconds

    def _claimed_lease(self, *, force_takeover: bool = False) -> Any:
        """The ``lease_until`` a claim writes: the database clock plus the lease, or ``None``.

        Every claim writes it, so no lease of an earlier holder stays behind. A forced claim (the account erasure)
        writes ``None`` as a store without a lease does: nothing renews its claim.
        """
        if force_takeover or self._lease_seconds is None:
            return None
        return DATABASE_NOW + self._lease_seconds

    async def _renew_leases_db(
        self,
        tenant_id: str,
        attempts: Mapping[str, int],
        *,
        key: Any,
        running: Sequence[str],
    ) -> set[str]:
        """Renew the leases of this worker's rows held at exactly the given attempts (:func:`lease_renewal`).

        Returns:
            The ids whose lease this call renewed.
        """
        if not attempts:
            return set()
        statement = lease_renewal(
            key,
            attempts,
            worker_id=self._worker_id,
            running=running,
            lease_seconds=self._lease_seconds,
        )
        async with self._session(tenant_id) as session:
            return set((await session.execute(statement)).scalars())

    async def _expired_leases_db(
        self,
        *,
        key: Any,
        running: Sequence[str],
        grace_seconds: float,
    ) -> list[tuple[str, str, int]]:
        """The ``(id, tenant_id, attempt)`` of running rows whose lease ran out longer than *grace_seconds* ago.

        Read in the deployment tenant, as the feed of queued rows is (:func:`expired_leases`).
        """
        statement = expired_leases(key, running=running, grace_seconds=grace_seconds)
        async with self._session(DEFAULT_TENANT) as session:
            rows = (await session.execute(statement)).all()
        return [(str(row[0]), str(row[1]), int(row[2])) for row in rows]

    @property
    def tail(self) -> "TailHub | None":
        """The tail that feeds the live viewers of this store's jobs in this process; none without a stream."""
        return self._tail

    def _call(self, coro: Coroutine[Any, Any, Any]) -> Any:
        """Run one operation on the process loop and wait for it, from a thread."""
        if self._closed:
            coro.close()
            raise RuntimeError(f"{self._job_kind} store is closed")
        if self._lock._is_owned():
            coro.close()
            raise RuntimeError(f"{self._job_kind} store lock held across the bridge")
        return aio.call_from_thread(coro)

    async def astart(self) -> None:
        """The work a store does once when its process starts serving."""

    async def _recover(self) -> None:
        """The recovery step of a job store: a restart sweep still due, then the lost-execution fence.

        The run and the indexing store run it once when the process starts
        and then on a clock of its own every
        ``_EXECUTION_LOST_CHECK_INTERVAL_SECONDS``, so a lost execution ends
        without a reader or an open stream. No read runs it, and neither does
        their sweep, so a failing recovery never costs the sweep its
        retention. Only a store that recovers orphans (the no-queue
        deployment) does anything here.
        """
        if self._sweep_orphans and self._restart_sweep_due():
            await self._restart_sweep_db()
        await self._expire_lost_executions()

    async def _restart_sweep_db(self) -> None:
        """End the open rows the previous process left, in one transaction; the flag clears with its commit."""
        raise NotImplementedError

    def _restart_sweep_due(self) -> bool:
        """Whether this recovery step runs the pending restart sweep.

        The first attempt always does; after an attempt, the next one waits
        :data:`_RESTART_SWEEP_RETRY_SECONDS`, so a row the sweep cannot end
        (a lock a lost connection still holds) delays one recovery step per
        interval.
        """
        now = time.monotonic()
        tried = self._restart_sweep_tried_at
        if tried is not None and now - tried < _RESTART_SWEEP_RETRY_SECONDS:
            return False
        self._restart_sweep_tried_at = now
        return True

    def _retire_restart_sweep_after_commit(self, session: "AsyncSession") -> None:
        """Clear the restart-sweep flag once *session*'s transaction committed.

        A pass that rolls back (a failed statement, a failed commit) leaves
        the flag set, so a later recovery step runs the sweep again.
        """

        @event.listens_for(session.sync_session, "after_commit", once=True)
        def _retire(_committed_session: Any) -> None:
            self._sweep_orphans = False

    async def aclose(self) -> None:
        """Drain local segments before the engine they write through goes.

        A no-queue store executes work on threads that reach the process loop
        for every checkpoint and terminal write. Losing the engine while
        such a body is still alive strands its durable write and can leave
        the checked-out transaction blocking unrelated cleanup. Shutdown
        therefore fences new local dispatch, requests cooperative
        cancellation, and waits for every body already running. There is no
        hidden drain timeout: an uncooperative dependency remains an explicit
        shutdown failure instead of being reported as safely closed.
        """
        if self._close_task is None:
            self._close_task = asyncio.get_running_loop().create_task(
                self._close_now(),
                name=f"{self._dispatch_thread_prefix}-close",
            )
        await asyncio.shield(self._close_task)

    def close(self) -> None:
        """Close from a thread; a job body cannot wait for itself to end."""
        if self._closed:
            return
        with self._lock:
            if threading.current_thread() in self._segment_threads:
                raise RuntimeError(
                    f"{self._job_kind} store cannot close from its worker thread"
                )
        self._call(self.aclose())

    async def _close_now(self) -> None:
        with self._lock:
            self._closing = True
            for local in self._local.values():
                local.cancel_event.set()

        # The tail reads through the engine: it stops while the engine is still
        # alive, a read in flight included, so no unclosed stream keeps a
        # transaction open that blocks schema maintenance, and every open
        # stream learns that nothing follows.
        if self._tail is not None:
            await self._tail.aclose()
        # A claim in flight still starts its segment, with the cancel set above.
        if self._dispatcher is not None:
            await asyncio.wait({self._dispatcher})
        while self._segments:
            await asyncio.wait(set(self._segments))
        await self._close_queue_client()
        self._closed = True

    async def _close_queue_client(self) -> None:
        """Close what the queue opened on this loop; it cannot outlive the loop."""
        queue = getattr(self, "_dispatch_queue", self._queue)
        close = getattr(queue, "aclose", None)
        if close is None:
            return
        try:
            await close()
        except Exception as exc:  # noqa: BLE001 - shutdown goes on, visibly
            log.warning(
                "%s store could not close its queue client (error_type=%s).",
                self._job_kind,
                type(exc).__name__,
            )

    def _session(self, tenant_id: str):
        return tenant_session(
            self._session_factory,
            tenant_id=tenant_id,
            app_role=self._app_role,
        )

    # -- in-process execution (no-queue mode) ----------------------------- #

    def _kick_dispatch(self) -> "asyncio.Task[None]":
        """The one task that claims and starts what waits on this store.

        Nothing else drives it, so the cancelled request of one caller never
        leaves another caller's job claimed with nobody executing it.
        """
        self._dispatch_requested = True
        task = self._dispatcher
        if task is None or task.done():
            # Whoever happens to start it lends it no request id and no user.
            task = asyncio.get_running_loop().create_task(
                self._dispatch_pending(),
                name=f"{self._dispatch_thread_prefix}-dispatch",
                context=contextvars.Context(),
            )
            self._dispatcher = task
        return task

    async def _dispatch_now(self) -> None:
        """Return once what waits has started; a cancelled caller leaves it running."""
        await asyncio.shield(self._kick_dispatch())

    def _pop_pending(self, deferred: set[str]) -> str | None:
        """Other job types have one FIFO and no personal admission."""
        return self._pending.popleft()

    async def _dispatch_pending(self) -> None:
        deferred: set[str] = set()
        while True:
            with self._lock:
                # A slot can open while a claim is awaiting the database.
                if self._dispatch_requested:
                    deferred.clear()
                    self._dispatch_requested = False
                if self._closing or self._running_count >= self._max_concurrent or not self._pending:
                    return
                entity_id = self._pop_pending(deferred)
                if entity_id is None:
                    return
                local = self._local.get(entity_id)
                if local is None or local.work is None:
                    continue
                work, cancel_event = local.work, local.cancel_event
                # Reserved across the claim, so the ceiling holds while it waits.
                self._running_count += 1
            try:
                claimed = await self._claim_local_db(entity_id)
            except ClaimDeferred:
                with self._lock:
                    self._running_count -= 1
                    if entity_id in self._local:
                        deferred.add(entity_id)
                        self._pending.append(entity_id)
                continue
            except Exception:  # noqa: BLE001 — keep dispatch draining
                # The claim did not commit (or its outcome is unknown):
                # drop local ownership so the row converges through the
                # lost-execution path instead of staying exempt behind a
                # dead registry entry, and keep draining — stopping here
                # would strand the remaining pending ids with no future
                # dispatch trigger on an idle process.
                self._forget_unclaimed(entity_id)
                log.exception(
                    "%s %s could not be claimed; local execution discarded, and the row"
                    " will be terminated as lost.",
                    self._job_kind,
                    entity_id,
                )
                continue
            if claimed is None:
                self._forget_unclaimed(entity_id)
                continue
            task = asyncio.get_running_loop().create_task(
                self._run_segment(entity_id, work, cancel_event, claimed),
                name=f"{self._dispatch_thread_prefix}-{entity_id}",
            )
            self._segments.add(task)
            task.add_done_callback(self._segments.discard)

    def _forget_unclaimed(self, entity_id: str) -> None:
        with self._lock:
            self._local.pop(entity_id, None)
            self._running_count = max(0, self._running_count - 1)

    async def _run_segment(
        self,
        entity_id: str,
        work: Any,
        cancel_event: threading.Event,
        claimed: Any,
    ) -> None:
        """One job body, then the handoff on the loop."""
        crashed = True
        try:
            crashed = await self._run_body(entity_id, work, cancel_event, claimed)
        finally:
            with self._lock:
                self._release_local(entity_id, crashed=crashed)
            self._kick_dispatch()

    async def _run_body(
        self,
        entity_id: str,
        work: Any,
        cancel_event: threading.Event,
        claimed: Any,
    ) -> bool:
        """The job body on the transition lane; whether it crashed. The run store awaits its own."""
        return await asyncio.wrap_future(
            aio.start_legacy_segment(
                partial(self._run_local, entity_id, work, cancel_event, claimed)
            )
        )

    def _enter_execution_telemetry(
        self, stack: Any, entity_id: str, claimed: Any
    ) -> None:
        """Open root span/log context for one no-queue execution.

        No-op by default; job stores whose executions should appear as
        traces (the run store) override this. Implementations register
        all teardown on ``stack`` — the worker closes it in its finally.
        """

    def _persist_terminal_outcome(self, entity_id: str, write: Any) -> None:
        """Retry one worker-side terminal write through storage outages.

        Only the in-process worker unwind uses this: losing THIS write
        leaves the row non-terminal with nobody executing it, and the
        outage that killed the work is exactly when the write fails. The
        write is CAS-guarded and therefore idempotent. Public
        ``complete()``/``fail()`` never retry — API callers get the
        error immediately. Per-attempt duration is bounded only by the
        engine's statement timeout.
        """
        delay = _TERMINAL_WRITE_BACKOFF_START_SECONDS
        for attempt in range(1, _TERMINAL_WRITE_ATTEMPTS + 1):
            try:
                write()
                return
            except Exception:  # noqa: BLE001 — retry transient outages
                if self._terminal_write_abandoned(entity_id, attempt, delay):
                    raise
            time.sleep(delay)
            delay = min(delay * 2, _TERMINAL_WRITE_BACKOFF_CAP_SECONDS)

    async def _apersist_terminal_outcome(
        self, entity_id: str, write: Callable[[], Awaitable[None]]
    ) -> None:
        """The retry of :meth:`_persist_terminal_outcome` for a body on the loop."""
        delay = _TERMINAL_WRITE_BACKOFF_START_SECONDS
        for attempt in range(1, _TERMINAL_WRITE_ATTEMPTS + 1):
            try:
                await write()
                return
            except Exception:  # noqa: BLE001 — retry transient outages
                if self._terminal_write_abandoned(entity_id, attempt, delay):
                    raise
            await asyncio.sleep(delay)
            delay = min(delay * 2, _TERMINAL_WRITE_BACKOFF_CAP_SECONDS)

    def _terminal_write_abandoned(self, entity_id: str, attempt: int, delay: float) -> bool:
        """Log one failed terminal write; whether the retry gives up on it."""
        if self._closing or self._closed or attempt == _TERMINAL_WRITE_ATTEMPTS:
            log.error(
                "Terminal write for %s %s abandoned after %d attempts; the row "
                "remains active until lost-execution detection terminates it in"
                " the recovery sweep.",
                self._job_kind,
                entity_id,
                attempt,
                exc_info=True,
            )
            return True
        log.warning(
            "Terminal write for %s %s failed (attempt %d/%d); retrying in %.0f s.",
            self._job_kind,
            entity_id,
            attempt,
            _TERMINAL_WRITE_ATTEMPTS,
            delay,
            exc_info=attempt == 1,
        )
        return False

    # -- lost-execution fence (no-queue mode) ----------------------------- #

    async def _expire_lost_executions(self) -> bool:
        """Terminalize active rows this process should execute but does not.

        No-queue mode only (queue mode: workers own the rows and stream
        reclaim recovers them); run by the recovery step and before an
        admission, throttled to one pass per interval. Rows in ``self._local`` are owned
        (running, parked, or pending dispatch) and never touched; the
        per-candidate status CAS in the terminal write makes a lost race
        harmless. A thread that is alive but stuck keeps its registry
        entry and is deliberately out of scope here — the statement
        timeout bounds those hangs into ordinary failures.

        Assumes the documented single-API-process no-queue deployment: a
        second process sharing the database would have its in-flight
        rows terminalized here.
        """
        if not self._recovers_orphans:
            return False
        now = time.monotonic()
        with self._lock:
            if self._closing or self._closed:
                return False
            last = self._last_execution_lost_check
            if (
                last is not None
                and now - last < _EXECUTION_LOST_CHECK_INTERVAL_SECONDS
            ):
                return False
            self._last_execution_lost_check = now
        candidates = await self._lost_execution_candidates_db(
            _EXECUTION_LOST_GRACE_SECONDS
        )
        if not candidates:
            return False
        with self._lock:
            owned = set(self._local)
        lost = [
            candidate for candidate in candidates if candidate not in owned
        ]
        if not lost:
            return False
        return bool(await self._expire_lost_executions_db(lost))

    async def _lost_execution_candidates_db(
        self, grace_seconds: float
    ) -> list[str]:
        """Ids of active rows older than the dispatch grace period."""
        raise NotImplementedError

    async def _expire_lost_executions_db(self, entity_ids: list[str]) -> bool:
        """Terminalize confirmed lost executions through the store's path.

        Returns ``True`` when an expiry pass ran over the candidates —
        the per-row status CAS inside absorbs races, so the return value
        only tells the caller that post-commit handoffs may need
        draining, not that every candidate changed.
        """
        raise NotImplementedError

    def _run_local(
        self,
        entity_id: str,
        work: Any,
        cancel_event: threading.Event,
        claimed: Any,
    ) -> bool:
        """Execute one job body in this thread; whether it crashed."""
        from contextlib import ExitStack

        current = threading.current_thread()
        with self._lock:
            self._segment_threads.add(current)
        handle = self._make_claimed_handle(entity_id, cancel_event, claimed)
        crashed = False
        telemetry_stack = ExitStack()
        try:
            try:
                self._enter_execution_telemetry(
                    telemetry_stack, entity_id, claimed
                )
            except Exception:  # noqa: BLE001 — telemetry never blocks a run
                log.warning(
                    "Telemetry setup for %s %s failed.",
                    self._job_kind,
                    entity_id,
                    exc_info=True,
                )
            work(handle)
            # Auto-complete safety net: the work body normally completes
            # the job itself, so this is usually a no-op (suppressed
            # warning) — the public complete()/fail() path keeps the
            # genuine fenced-out warning. An execution that PARKED its
            # run never auto-completes: between the park and this line a
            # resume may already have re-queued the run, and completing
            # it here would destroy the interrupt.
            if not getattr(handle, "parked", False):
                self._persist_terminal_outcome(
                    entity_id, lambda: self._auto_complete(entity_id)
                )
        except Exception as exc:  # noqa: BLE001 — workers terminate cleanly
            crashed = True
            log.exception("%s %s failed", self._job_kind, entity_id)
            # ``except ... as`` unbinds its name at block exit; the retry
            # closure needs a binding that survives.
            failure = exc
            self._persist_terminal_outcome(
                entity_id,
                lambda: self._terminate_work_exception(
                    handle, entity_id, failure
                ),
            )
        finally:
            # Telemetry teardown FIRST (the span must close inside this
            # thread), then the park handoff: only after this unwind may
            # the retained closure be dispatched again (a resume that
            # arrived earlier parked its request in ``resume_requested``
            # and is honored now).
            try:
                telemetry_stack.close()
            except Exception:  # noqa: BLE001 — never skip the lock block
                log.warning(
                    "Telemetry teardown for %s %s failed.",
                    self._job_kind,
                    entity_id,
                    exc_info=True,
                )
            with self._lock:
                self._segment_threads.discard(current)
        return crashed

    def _release_local(self, entity_id: str, *, crashed: bool) -> None:
        """The park handoff of one finished body; the caller holds the lock."""
        local = self._local.get(entity_id)
        if local is not None and local.parked and not crashed:
            local.lane = TierLane.CONTINUATION
            local.park_in_flight = False
            if local.resume_requested:
                local.resume_requested = False
                local.parked = False
                self._pending.append(entity_id)
        else:
            self._local.pop(entity_id, None)
            if local is not None:
                local.work = None
        self._running_count = max(0, self._running_count - 1)

    # -- schema-bearing hooks (subclasses implement) ---------------------- #

    def _terminate_work_exception(
        self, handle: Any, entity_id: str, exc: BaseException
    ) -> None:
        """Persist one in-process work exception.

        Generic durable jobs retain the historical server-error behavior.
        Run stores override this hook to preserve their typed terminal
        vocabulary without coupling this shared base to run-domain modules.
        """
        del handle
        self.fail(entity_id, sanitize_error(exc))

    def _claim_db(self, entity_id: str, tenant_id: str, *, allow_takeover: bool):
        """Async CAS claim (queued -> running, attempt + 1)."""
        raise NotImplementedError

    async def _claim_local_db(self, entity_id: str) -> Any:
        """Claim work this process registered for in-process execution."""
        return await self._claim_db(entity_id, DEFAULT_TENANT, allow_takeover=False)

    def _make_handle(self, entity_id: str, cancel_event: threading.Event) -> Any:
        """Build the in-process (non-fenced) job handle."""
        raise NotImplementedError

    def _make_claimed_handle(
        self,
        entity_id: str,
        cancel_event: threading.Event,
        claimed: Any,
    ) -> Any:
        """Build an in-process handle with access to the durable claim.

        Most durable domains retain their historical handle. Indexing
        overrides this seam because publication itself must carry the exact
        attempt acquired by ``_claim_db`` even without an external queue.
        """

        del claimed
        return self._make_handle(entity_id, cancel_event)

    def _auto_complete(self, entity_id: str) -> None:
        """Terminal-on-success write with the no-op warning suppressed."""
        raise NotImplementedError

    def fail(self, entity_id: str, message: str, *, error_type: str = "server_error") -> Any:
        """Mark the job failed (public surface; used by the no-queue worker)."""
        raise NotImplementedError
