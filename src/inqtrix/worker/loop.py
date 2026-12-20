"""The worker loop: claim, execute, heartbeat, reclaim, reconcile.

Liveness/correctness model (sized by the 2026-06 research pass):

* At-least-once delivery + guarded job-row transitions = idempotent
  execution. The claim is a compare-and-set (``queued -> running``,
  ``attempt + 1``); terminal writes are fenced by
  ``(claimed_by, attempt)`` so a reclaimed zombie cannot overwrite the
  second attempt's result.
* The OWNING worker heartbeats its in-flight stream entries
  (``XCLAIM JUSTID``) so the reclaim idle threshold detects crashed
  workers within seconds-of-heartbeats, never the job duration.
* Takeover (claiming a ``running`` row) is decided by the row's lease in
  Postgres, by the database clock, never by the message: the owning worker
  renews ``lease_until`` of its active jobs on every heartbeat, and the
  lease is one heartbeat shorter than the reclaim threshold. Any delivery
  takes a row whose lease ran out; no delivery takes a living lease, so a
  duplicate message cannot steal a healthy execution. A redelivery also
  takes a row that holds no lease (a claim of the API process or of the
  account erasure). The stream heartbeat and the lease renewal run side
  by side, so neither waits for the other's store.
* The reconcile resends what lost its message: queued rows past a minimum
  age, and running jobs whose lease ran out longer than a grace ago (their
  holder died after the broker lost their entries). A broker that lost a
  stream's group refuses the next group command; the loop creates the group
  again, and the one loop whose call created it resends every waiting job.
* Ack order is load-bearing: terminal state commits to Postgres
  FIRST, the stream entry is acked SECOND; a crash in the gap causes
  one redelivery that the state machine absorbs.
* Cross-process cancellation polls the job row's ``cancel_requested``
  column (the source of truth) and flips a local ``threading.Event``
  the work observes at node/document boundaries.
* Graceful shutdown stops claiming and drains in-flight jobs without
  cancelling them; on drain timeout the process exits and the
  heartbeat silence hands the jobs to another worker.
* Claim, heartbeat and cancel poll are tasks on the one process loop, so
  ``_active`` needs no lock: only the loop thread touches it, and it
  changes hands only at an ``await``. Job bodies stay synchronous on the
  transition lane until their engines are async.

The claim/heartbeat/reclaim/reconcile/cancel machinery is generic over
the job kind and lives in :class:`BaseWorkerLoop`; the run worker and
the reindex worker (:mod:`inqtrix.worker.indexing_loop`) differ only in
the execution body and a few store/queue method names, supplied via the
subclass hooks. Every lifecycle decision logs a marker (claim, skip,
takeover, dead-letter, cancel observed, fenced write discarded) —
Visibility takes precedence over cleverness.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
import time
import uuid
from collections.abc import Awaitable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, Callable, Generic, TypeVar


from inqtrix import aio
from inqtrix.harness.contracts.binding import RunBindingNewer, WorkflowUnavailable
from inqtrix.harness.contracts.segments import CancelSignal, ProgressRoute
from inqtrix.storage.migration_contract import SchemaHeadMismatch
from inqtrix.auth.log_redaction import stable_pseudonym
from inqtrix.auth.principal import Principal
from inqtrix.harness.contracts.results import RunRequest
from inqtrix.harness.contracts.errors import AuthorizationRevoked
from inqtrix.services.execution_context import SegmentAuthority, segment_binding
from inqtrix.execution_failures import RunExecutionFailure, terminate_native_run
from inqtrix.services.agent_context import StackResolutionError
from inqtrix.observability.context import (
    bind_log_context,
)
from inqtrix.observability.otel import run_execute_span
from inqtrix.quota.models import QuotaSubject
from inqtrix.harness.contracts.capacity import TierLane
from inqtrix.runs.admission import ADMISSION_RETRY_SECONDS
from inqtrix.runs.durable_store import ClaimDeferred
from inqtrix.runs.records import RunHandle
from inqtrix.runs.stream_queue import GroupCommandRefused
from inqtrix.services.run_service import drain_segment_rest, execute_run_request

if TYPE_CHECKING:
    from inqtrix.harness.contracts.workflows import WorkflowDefinition, WorkflowRegistry
    from inqtrix.core.context import RuntimeContext
    from inqtrix.runs.postgres_store import ClaimedRun, PostgresRunStore
    from inqtrix.runs.valkey_queue import QueuedJob, ValkeyRunQueue
    from inqtrix.services.agent_answer_publisher import AgentAnswerPublisher
    from inqtrix.services.agent_context import AgentContextResolver
    from inqtrix.services.execution_dependency_authority import (
        ExecutionDependencyAuthorizer,
    )
    from inqtrix.services.quota_service import QuotaService

log = logging.getLogger(__name__)

_CANCEL_POLL_SECONDS = 0.5
"""How often a loop asks, in one query for all its active jobs, which of them a stop was asked for."""
_RECONCILE_SECONDS = 60.0
_RECONCILE_MIN_AGE_SECONDS = 120.0
"""How long a row waits queued before the reconcile resends it."""
_RUNNING_RECONCILE_GRACE_SECONDS = 120.0
"""How long after its lease ran out the reconcile resends a running job.

While the stream still holds the dead holder's entry, its reclaim comes first and counts the delivery, the budget
against a job that keeps killing its workers; without the grace a fresh message would race it and restart the count.
"""
_RECONCILE_COOLDOWN_SECONDS = 600.0
_CLAIM_BLOCK_MS = ADMISSION_RETRY_SECONDS * 1000
_ERROR_BACKOFF_SECONDS = 5.0
# How often a loop whose run claims stopped looks again whether it should end.
_CLAIMS_STOPPED_IDLE_SECONDS = 5.0
# A run that stopped a loop's claims holds them while it still waits for a
# worker: queued, or running under an owner this process cannot replace.
# Releasing on ``running`` would take an orphaned run over again after every
# idle period and spend its deliveries.
_CLAIMS_BLOCKING_STATUSES = frozenset({"queued", "running"})

TJob = TypeVar("TJob")
TClaimed = TypeVar("TClaimed")
TKey = TypeVar("TKey")


class WorkerClaimGuardError(RuntimeError):
    """Raised when the deployment contract forbids further queue claims."""


class WorkerClaimUnavailableError(RuntimeError):
    """Pause claims while a transient contract probe cannot reach Postgres."""

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: float,
    ) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(0.0, float(retry_after_seconds))


@dataclass
class _ActiveJob:
    """Book-keeping for one in-flight execution."""

    job: Any
    cancel_event: CancelSignal
    segment: asyncio.Task[None] | None = None
    """Keeps the slot until the segment's thread has ended."""
    successor: Any | None = None
    """One queued follow-up dispatch held while a parked segment unwinds."""
    handoff_in_progress: bool = False
    """The successor occupies this slot while its row claim is landing."""
    attempt: int | None = None
    """The attempt the claim took, which fences the renewal of its lease; ``None`` until the claim landed."""


def job_lease_seconds(*, heartbeat_seconds: float, claim_idle_seconds: float) -> float:
    """How long a worker's claim keeps its job row alive: one heartbeat short of the reclaim threshold.

    The loop renews the lease on every heartbeat, so a living holder never lets it run out. A dead one stops
    renewing, and by the time the stream's reclaim hands its entry on, the lease has run out, even when the last
    renewal landed up to one heartbeat after the last stream heartbeat.
    """
    return claim_idle_seconds - heartbeat_seconds


def _cooling(last_sent: float | None, now: float) -> bool:
    """Whether a resend at monotonic *last_sent* still holds the next one back."""
    return last_sent is not None and now - last_sent < _RECONCILE_COOLDOWN_SECONDS


def _within_cooldown(sent: dict[TKey, float], now: float) -> dict[TKey, float]:
    """*sent* without the resends whose cooldown ended, once it holds more than a thousand."""
    if len(sent) <= 1_000:
        return sent
    cutoff = now - _RECONCILE_COOLDOWN_SECONDS
    return {key: at for key, at in sent.items() if at >= cutoff}


class BaseWorkerLoop(Generic[TJob, TClaimed]):
    """Generic claim-and-execute loop over a Valkey job stream.

    Subclasses supply the execution body and the few store/queue calls
    whose names differ by job kind (the dispatch id field, the stale-row
    feed, the cancel-request poll, the re-enqueue). Everything else —
    fencing, ack ordering, heartbeat, reclaim, self-reclaim handling,
    dead-lettering, reconcile, graceful drain — is shared.

    Args:
        store: Durable job store (claims, events, terminal writes). Must
            expose ``worker_id``, ``claim_for_execution`` and ``fail``.
        queue: Valkey queue bound to this worker's consumer name.
        concurrency: Parallel executions in this process.
        max_attempts: Delivery budget before dead-lettering.
        heartbeat_seconds: Idle-reset interval for in-flight entries, and the
            beat of the lease renewal.
        claim_idle_seconds: Reclaim threshold for entries whose owner
            stopped heartbeating.
        answer_publisher: The same durable Agent Desk answer publisher used by
            in-process RunService execution.

    Raises:
        ValueError: The loop renews leases and its store was built without one.
    """

    _renews_leases = False
    """Whether this loop's claims hold a lease in their rows that it renews on every heartbeat.

    Runs, indexing and deletions opt in; uploads keep a lease of their own, their row's update time. Only such a loop
    resends running jobs whose lease ran out.
    """

    _waiting_resend_age_seconds = 0.0
    """How old a waiting row must be for the resend after this loop created its stream's group: any age, all go."""

    def __init__(
        self,
        *,
        store: Any,
        queue: Any,
        concurrency: int,
        max_attempts: int,
        heartbeat_seconds: float,
        claim_idle_seconds: float,
        claim_guard: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        # A store wired without a lease would claim rows that no renewal keeps
        # alive, and a living holder could lose them: refused at the start.
        if self._renews_leases and getattr(store, "lease_seconds", None) is None:
            raise ValueError(
                f"{type(self).__name__} renews the leases of its claims; its store must be built with lease_seconds."
            )
        self._store = store
        self._queue = queue
        self._concurrency = concurrency
        self._max_attempts = max_attempts
        self._heartbeat_seconds = heartbeat_seconds
        self._claim_idle_seconds = claim_idle_seconds
        self._claim_guard = claim_guard
        self._active: dict[str, _ActiveJob] = {}
        self._stop = asyncio.Event()
        self._terminated = asyncio.Event()
        self._watchers: list[asyncio.Task[None]] = []
        # When the reconcile last resent a queued row, by id, and a running job, by id and attempt.
        self._reenqueued: dict[str, float] = {}
        self._running_reenqueued: dict[tuple[str, int], float] = {}
        # A loop is built when its process starts: the reconcile of running jobs rests from there.
        self._running_rest_until = time.monotonic() + claim_idle_seconds
        self._resend_waiting_due = False
        self._last_reclaim = 0.0
        self._last_reconcile = 0.0
        # Runs this process must not execute, by id with their tenant: while
        # one of them still waits for a worker, no further claims (see
        # _stop_claiming_for_binding and _release_ended_blocks); the active
        # entries finish.
        self._claims_blocked_by: dict[str, str] = {}

    # -- subclass hooks --------------------------------------------------- #

    def _entity_id(self, job: TJob) -> str:
        """The durable id carried by *job* (``run_id`` / ``job_id``)."""
        raise NotImplementedError

    def _execute(
        self, job: TJob, claimed: TClaimed, cancel_event: threading.Event
    ) -> bool:
        """Run the claimed job to a terminal state and ack on landing.

        Runs on a thread of the transition lane. Returns whether the stream
        entry was acknowledged, which is what lets a held successor start.
        """
        raise NotImplementedError

    async def _execute_segment(
        self, job: TJob, claimed: TClaimed, cancel_event: threading.Event
    ) -> bool:
        """:meth:`_execute` on the transition lane; the run worker awaits its body on the loop."""
        return await aio.run_legacy_segment(partial(self._execute, job, claimed, cancel_event))

    async def _stale_dispatch(self, *, older_than_seconds: float) -> list[tuple[str, str]]:
        """``(entity_id, tenant_id)`` rows queued longer than *older_than_seconds* (reconcile feed)."""
        raise NotImplementedError

    async def _cancel_requested(self, watched: dict[str, str]) -> set[str]:
        """Subset of watched ``{entity_id: tenant_id}`` with a pending cancel."""
        raise NotImplementedError

    async def _dispatch_status(self, entity_id: str, tenant_id: str) -> str | None:
        """Authoritative row status of *entity_id*; ``None`` when the row is gone."""
        raise NotImplementedError

    async def _enqueue_dispatch(self, entity_id: str, tenant_id: str) -> None:
        """Re-enqueue one dispatch message (reconciler)."""
        raise NotImplementedError

    async def _is_successor_dispatch(self, job: TJob) -> bool:
        """Whether *job* is a real queued successor of an active segment.

        Durable reindex jobs never park and therefore keep the historical
        duplicate-ACK behaviour. The run worker overrides this hook and reads
        the authoritative row status so a resume/wake message is not mistaken
        for a reconciler duplicate while the previous segment is unwinding.
        """
        del job
        return False

    async def _retry_deferred(self, now: float) -> None:
        """A job type with personal admission can revisit its waiting rows here."""

    async def _periodic_maintenance(self) -> None:
        """Run subsystem maintenance on the existing reconcile cadence."""


    # -- lifecycle -------------------------------------------------------- #

    def request_stop(self) -> None:
        """Stop claiming new jobs; in-flight jobs keep executing."""
        # DEBUG: every loop of the process gets this call at once; the
        # signal handler already wrote the one INFO line.
        log.debug(
            "Worker %s: loop stops claiming new jobs.",
            self._store.worker_id,
        )
        self._stop.set()

    async def drain(self, timeout: float) -> bool:
        """Wait up to *timeout* seconds for in-flight jobs to finish.

        Returns:
            ``True`` when everything finished; ``False`` when jobs are
            still executing — the caller exits anyway and heartbeat
            silence hands those jobs to another worker.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self._active:
                rested = await self._drain_segment_rest(deadline)
                self._terminated.set()
                return rested
            await asyncio.sleep(0.5)
        remaining = list(self._active)
        if remaining:
            log.warning(
                "Worker %s: drain timed out; %d jobs will be reclaimed by another "
                "worker after heartbeat silence: %s",
                self._store.worker_id,
                len(remaining),
                ", ".join(remaining),
            )
        self._terminated.set()
        return not remaining

    async def _drain_segment_rest(self, deadline: float) -> bool:
        """Wait for the end of segments that outlived their frame: their threads' closing."""
        try:
            await asyncio.wait_for(drain_segment_rest(), max(0.0, deadline - time.monotonic()))
        except TimeoutError:
            log.warning(
                "Worker %s: drain timed out while the end of a finished segment still ran.",
                self._store.worker_id,
            )
            return False
        return True

    async def run_forever(self) -> None:
        """Main loop; returns after :meth:`request_stop`."""
        # Outside any try, as before. Only the result is kept here: when this
        # start created the group, the first tick after the claim contract
        # resends what waits.
        if await self._queue.ensure_group():
            self._created_group()
        if not await self._wait_for_claim_contract(immediate=True):
            return
        # Own-PEL drain only finds entries when the consumer name is
        # stable across restarts (container hostname without the pid);
        # with the default boot-unique name, crash recovery runs via
        # the idle-based reclaim instead — this call is then a no-op.
        # With a stable name, a restart within the previous process's lease
        # finds that lease still living: the claim takes nothing and the
        # entry is acknowledged, and the row waits for its lease to run out.
        for job in await self._queue.claim_pending():
            while not self._stop.is_set():
                try:
                    await self._start(job, takeover=True)
                except WorkerClaimUnavailableError as exc:
                    await aio.wait_for_event(self._stop, exc.retry_after_seconds)
                    continue
                except SchemaHeadMismatch as exc:
                    raise self._claim_fence_hit(exc) from exc
                except (RunBindingNewer, WorkflowUnavailable) as exc:
                    self._stop_claiming_for_binding(exc, job=job)
                break

        self._watchers = [
            asyncio.create_task(self._heartbeat_loop(), name="inqtrix-heartbeat"),
            asyncio.create_task(self._cancel_loop(), name="inqtrix-cancel-poll"),
        ]
        if self._renews_leases:
            self._watchers.append(
                asyncio.create_task(self._lease_loop(), name="inqtrix-lease-renewal")
            )

        while not self._stop.is_set():
            try:
                await self._tick()
            except WorkerClaimUnavailableError as exc:
                await aio.wait_for_event(self._stop, exc.retry_after_seconds)
            except WorkerClaimGuardError:
                raise
            except SchemaHeadMismatch as exc:
                raise self._claim_fence_hit(exc) from exc
            except GroupCommandRefused as exc:
                await self._recreate_group(exc)
            except Exception:  # noqa: BLE001 — survive transient outages
                log.warning(
                    "Worker %s: transient error in the claim loop; retrying in %.0fs.",
                    self._store.worker_id,
                    _ERROR_BACKOFF_SECONDS,
                    exc_info=True,
                )
                await aio.wait_for_event(self._stop, _ERROR_BACKOFF_SECONDS)

    async def _recreate_group(self, refused: GroupCommandRefused) -> None:
        """Create the stream's group again after the broker refused a group command.

        A broker that restarted without its data, or evicted the stream, lost the group with every message in it.
        Every loop on the stream lands here; the one whose call creates the group resends what waits. Any other
        waits as after a transient error, so a refusal that no new group cures never spins.
        """
        log.warning(
            "Worker %s: %s on %s; creating the consumer group again.",
            self._store.worker_id,
            type(refused).__name__,
            self._queue.stream,
        )
        try:
            created = await self._queue.ensure_group()
        except Exception:  # noqa: BLE001 — the next refusal tries again
            log.warning(
                "Worker %s: the consumer group could not be created.",
                self._store.worker_id,
                exc_info=True,
            )
            created = False
        if created:
            self._created_group()
            return
        await aio.wait_for_event(self._stop, _ERROR_BACKOFF_SECONDS)

    def _created_group(self) -> None:
        """This loop created its stream's group: what it sent before is gone with the old one, so are the cooldowns.

        The resend of every waiting job follows in the next tick, after the claim contract.
        """
        log.warning(
            "Worker %s created the consumer group of %s; it resends every waiting job.",
            self._store.worker_id,
            self._queue.stream,
        )
        self._reenqueued.clear()
        self._running_reenqueued.clear()
        self._resend_waiting_due = True

    async def _resend_waiting(self) -> None:
        """Resend every waiting job at once: the broker lost their messages.

        Running jobs are left to the reconcile of expired leases: after a database restart along with the broker,
        every lease seems to have run out, the healthy ones too. A failure is logged; the reconcile catches up.
        """
        try:
            await self._resend_queued(older_than_seconds=self._waiting_resend_age_seconds)
        except Exception:  # noqa: BLE001 — the reconcile catches up
            log.warning(
                "Worker %s: resending the waiting jobs failed; the reconcile catches up.",
                self._store.worker_id,
                exc_info=True,
            )

    async def _wait_for_claim_contract(self, *, immediate: bool) -> bool:
        """Wait in-process for transient availability; reject fatal drift."""
        while not self._stop.is_set():
            try:
                await self._verify_claim_contract(immediate=immediate)
            except WorkerClaimUnavailableError as exc:
                await aio.wait_for_event(self._stop, exc.retry_after_seconds)
                continue
            return True
        return False

    async def _tick(self) -> None:
        """One claim-loop iteration (reclaim, reconcile, claim new)."""
        await self._verify_claim_contract()
        if self._resend_waiting_due:
            self._resend_waiting_due = False
            await self._resend_waiting()
        if self._claims_blocked_by:
            await self._release_ended_blocks()
        now = time.monotonic()
        free_slots = self._concurrency - len(self._active)
        if (
            not self._claims_blocked_by
            and now - self._last_reclaim >= self._heartbeat_seconds
            and free_slots > 0
        ):
            # Reclaim only what fits: the slot counter is the one limit of a
            # loop, and its lane is shared with the other loops of the process.
            self._last_reclaim = now
            for job in await self._queue.reclaim(
                min_idle_ms=int(self._claim_idle_seconds * 1000),
                count=free_slots,
            ):
                log.warning(
                    "Worker %s is taking over job %s after owner heartbeat silence "
                    "(delivery %d).",
                    self._store.worker_id,
                    self._entity_id(job),
                    job.delivery_count,
                )
                await self._start_claimed(job, takeover=True)
        if now - self._last_reconcile >= _RECONCILE_SECONDS:
            self._last_reconcile = now
            await self._reconcile()
        if self._claims_blocked_by:
            await aio.wait_for_event(self._stop, _CLAIMS_STOPPED_IDLE_SECONDS)
            return
        # A free personal slot can be used by any replica, even when this one is full.
        await self._retry_deferred(time.monotonic())
        free_slots = self._concurrency - len(self._active)
        if free_slots < 1:
            await asyncio.sleep(0.5)
            return
        # Claim as many as this worker can actually run, not one per tick.
        # Every claim costs a queue round trip plus a durable claim write, so
        # filling N free slots one at a time takes N of them in sequence, and
        # a worker sized for many runs would take a long time to reach that
        # number while the work sits queued. The count is bounded by free
        # capacity, so a worker still never holds an entry it cannot start,
        # and other workers keep whatever they have room for.
        for job in await self._queue.claim_new(
            block_ms=_CLAIM_BLOCK_MS, count=free_slots
        ):
            await self._start_claimed(job, takeover=job.delivery_count > 1)

    async def _start_claimed(self, job: TJob, *, takeover: bool) -> None:
        """Start one entry the stream handed out; a run beyond this process stops the claims.

        The other entries of the same batch still start: each one's claim
        checks its own binding.
        """
        try:
            await self._start(job, takeover=takeover)
        except (RunBindingNewer, WorkflowUnavailable) as exc:
            self._stop_claiming_for_binding(exc, job=job)

    def _claim_fence_hit(self, exc: SchemaHeadMismatch) -> WorkerClaimGuardError:
        """Latch the shared guard for a schema fence hit; the caller raises the result.

        The claim rolled back and the queue entry stays unacked for a worker
        that matches it. A schema that changed under the process is a verdict
        about the process, not about the job, so every loop of this process
        stops.
        """
        self._latch_claim_guard(str(exc))
        log.error(
            "Worker %s: schema head changed under this process; no further "
            "claims (installed=%s, expected=%s).",
            self._store.worker_id,
            exc.installed,
            exc.expected,
        )
        return WorkerClaimGuardError(str(exc))

    def _latch_claim_guard(self, message: str) -> None:
        """Stick the shared guard shut after an in-transaction fence hit."""
        guard = self._claim_guard
        latch = getattr(guard, "latch_failure", None)
        if callable(latch):
            latch(message)

    async def _aclaim(
        self, entity_id: str, tenant_id: str, *, allow_takeover: bool
    ) -> TClaimed | None:
        """Claim one entity through the store; a domain adds what its claim checks."""
        return await self._store.aclaim_for_execution(
            entity_id, tenant_id, allow_takeover=allow_takeover
        )

    def _stop_claiming_for_binding(
        self,
        exc: RunBindingNewer | WorkflowUnavailable,
        *,
        job: TJob,
        follow_up: str | None = None,
    ) -> None:
        """Stop this loop's claims while a run this process must not execute waits.

        The verdict is about the run's mode or contract, not about the
        process: only the run claims stop, while indexing, deletions and
        uploads go on and the shared guard stays open. Another worker has to
        take the entry, which stays unacknowledged; the active entries of
        this loop finish. The stop lasts until the run no longer waits for a
        worker (:meth:`_release_ended_blocks`).
        """
        self._claims_blocked_by[self._entity_id(job)] = job.tenant_id
        held = (
            f"; the follow-up dispatch for job {follow_up} remains unacknowledged"
            if follow_up is not None
            else ""
        )
        if isinstance(exc, RunBindingNewer):
            log.error(
                "Worker %s: run %s is bound to %s contract %d, newer than the %d "
                "this process carries; this worker claims no further runs until "
                "that run is cancelled, ends or parks, its other jobs go on%s.",
                self._store.worker_id,
                exc.run_id,
                exc.mode,
                exc.bound_contract,
                exc.worker_contract,
                held,
            )
            return
        log.warning(
            "Worker %s: run %s belongs to mode %s, which this process has not "
            "registered (registered: %s); this worker claims no further runs until "
            "that run is cancelled, ends or parks, its other jobs go on, and the run "
            "and its checkpoint stay%s.",
            self._store.worker_id,
            exc.run_id,
            exc.mode,
            ", ".join(exc.registered) or "none",
            held,
        )

    async def _release_ended_blocks(self) -> None:
        """Give the claims back once no blocking run waits for a worker any more.

        A blocking run with a pending cancel releases them: the next claim
        ends it in its cancel branch, which comes before the binding check. A
        run that is gone, has ended or parks (``waiting_*``, outside the
        stream) releases them as well. A queued run, or one running under an
        owner this process cannot replace, keeps them. A failing read keeps
        them too and surfaces through the claim loop's error handling.
        """
        cancelled = await self._cancel_requested(dict(self._claims_blocked_by))
        for entity_id, tenant_id in list(self._claims_blocked_by.items()):
            if entity_id in cancelled:
                state = "cancel requested"
            else:
                status = await self._dispatch_status(entity_id, tenant_id)
                if status in _CLAIMS_BLOCKING_STATUSES:
                    continue
                state = status or "gone"
            del self._claims_blocked_by[entity_id]
            log.info(
                "Worker %s: run %s no longer holds this worker's claims (%s).",
                self._store.worker_id,
                entity_id,
                state,
            )
        if not self._claims_blocked_by:
            log.info("Worker %s claims runs again.", self._store.worker_id)

    async def _verify_claim_contract(self, *, immediate: bool = False) -> None:
        """Fail closed before pending, reclaim, reconcile, or new claims.

        The coalesced call surfaces an already-latched failure and re-probes
        when the interval is due; the hard per-claim protection is the
        in-transaction schema fence (``assert_schema_head``) inside every
        durable-claim transaction. ``immediate=True`` (an uncoalesced probe
        via ``verify_now``) remains only for the startup waits, where no
        claim transaction exists yet to carry the fence. A guard without
        ``verify_now`` remains supported for tests and embedders.
        """
        guard = self._claim_guard
        if guard is None:
            return
        try:
            if immediate:
                verify_now = getattr(guard, "verify_now", None)
                if callable(verify_now):
                    await verify_now()
                    return
            await guard()
        except WorkerClaimUnavailableError:
            self._rest_running_reconcile()
            raise

    async def _reconcile(self) -> None:
        """Re-enqueue what lost its dispatch message: queued rows, and running jobs whose holder died."""
        await self._resend_queued(older_than_seconds=_RECONCILE_MIN_AGE_SECONDS)
        await self._resend_expired_leases()
        await self._periodic_maintenance()

    async def _resend_queued(self, *, older_than_seconds: float) -> None:
        """Re-enqueue the rows queued longer than *older_than_seconds*.

        Re-enqueues each entity at most once per cooldown window: under
        sustained backlog every stale-but-healthy queued row would
        otherwise receive one duplicate per worker per minute (the
        duplicates are absorbed by ack-on-duplicate and the guarded
        claim, but flooding the stream helps nobody). The window starts
        once the message is sent: a failed send leaves the row due.
        """
        stale = await self._stale_dispatch(older_than_seconds=older_than_seconds)
        now = time.monotonic()
        for dispatch in stale:
            entity_id = dispatch[0]
            if _cooling(self._reenqueued.get(entity_id), now):
                continue
            log.warning(
                "Reconciler: job %s is stuck in queued status; resending its dispatch "
                "message.",
                entity_id,
            )
            await self._enqueue_dispatch(*dispatch)
            self._reenqueued[entity_id] = now
        self._reenqueued = _within_cooldown(self._reenqueued, now)

    async def _resend_expired_leases(self) -> None:
        """Re-enqueue the running jobs whose lease ran out longer than the grace ago.

        Their holder died, and the stream lost its entry, or the stream's
        reclaim would have handed it on within the grace; a fresh delivery
        takes such a job over with the next attempt. Each job at each
        attempt goes at most once per cooldown window, in a list of its
        own: a job resent while it waited that ran and lost its holder
        since is resent again. Rests after a start and after a database
        error (:meth:`_rest_running_reconcile`).
        """
        if not self._renews_leases or time.monotonic() < self._running_rest_until:
            return
        try:
            expired = await self._store.astale_running(
                grace_seconds=_RUNNING_RECONCILE_GRACE_SECONDS
            )
        except Exception:  # a database failing this look may fail the holders' renewals too
            self._rest_running_reconcile()
            raise
        now = time.monotonic()
        for entity_id, tenant_id, attempt in expired:
            if _cooling(self._running_reenqueued.get((entity_id, attempt)), now):
                continue
            log.warning(
                "Reconciler: job %s holds a lease that ran out at attempt %d; resending "
                "its dispatch message so that a worker takes it over.",
                entity_id,
                attempt,
            )
            await self._enqueue_dispatch(entity_id, tenant_id)
            self._running_reenqueued[(entity_id, attempt)] = now
        self._running_reenqueued = _within_cooldown(self._running_reenqueued, now)

    def _rest_running_reconcile(self) -> None:
        """Hold the reconcile of running jobs back for one reclaim threshold from now.

        After a database outage longer than a lease and its grace, every
        lease seems to have run out, the healthy ones too; their holders
        need a beat to renew them. A loop rests after its start, after a
        pause of its claims, and after a renewal or its own look at the
        leases failed: the contract probe alone would miss a database that
        answers it while its updates hang.
        """
        self._running_rest_until = time.monotonic() + self._claim_idle_seconds

    async def _dead_letter_exhausted(self, job: TJob, entity_id: str) -> None:
        """Terminalize and dead-letter a job past its delivery budget.

        The takeover claim supplies the fence for the terminal write:
        superseding a possibly still-partitioned owner atomically turns
        its later writes into the existing visible fenced no-ops instead
        of racing this terminalization. A ``None`` claim means the row is
        already terminal or gone — row truth wins and only the message is
        parked. The upload store's ``fail`` REQUIRES the fence, so this
        path must never call an unfenced ``fail``. Row state is protected
        by the fence; provider SPEND is not — a partitioned owner keeps
        burning tokens until its next fenced write or cancel-poll
        observation, a deliberate property of the fencing model. A
        ``fail`` blip leaves the row RUNNING under this claim until the
        idle reclaim redelivers and retries this helper idempotently
        (about ``claim_idle_seconds`` later).
        """
        claimed = await self._aclaim(
            entity_id,
            job.tenant_id,
            allow_takeover=True,
        )
        if claimed is not None:
            await self._store.afail(
                entity_id,
                "Maximale Anzahl Ausfuehrungsversuche erreicht.",
                error_type="max_retries_exceeded",
                fence_attempt=claimed.attempt,
            )
        await self._queue.dead_letter(job, reason="max_attempts_exceeded")

    async def _claim_dispatch(self, job: TJob, entity_id: str, *, takeover: bool) -> TClaimed | None:
        """A deferred row stays queued. A fresh delivery starts only after capacity returns."""
        try:
            if job.delivery_count > self._max_attempts:
                await self._dead_letter_exhausted(job, entity_id)
                return None
            claimed = await self._aclaim(entity_id, job.tenant_id, allow_takeover=takeover)
        except ClaimDeferred:
            claimed = None
        if claimed is None:
            await self._queue.ack(job.message_id)
        return claimed

    async def _start(self, job: TJob, *, takeover: bool) -> None:
        if self._stop.is_set():
            log.info(
                "Worker %s: dispatch for job %s not claimed after the shutdown "
                "boundary; the stream entry remains available for redelivery.",
                self._store.worker_id,
                self._entity_id(job),
            )
            return
        # The durable claim boundary carries its own in-transaction fence
        # (assert_schema_head inside every _claim_db), so no forced probe is
        # needed here -- the coalesced check below only surfaces an
        # already-latched failure cheaply.
        await self._verify_claim_contract()
        if self._stop.is_set():
            log.info(
                "Worker %s: dispatch for job %s stopped during the claim check; the "
                "stream entry remains available for redelivery.",
                self._store.worker_id,
                self._entity_id(job),
            )
            return
        entity_id = self._entity_id(job)
        while True:
            active = self._active.get(entity_id)
            active_message_id = active.job.message_id if active else None
            successor_message_id = (
                active.successor.message_id
                if active is not None and active.successor is not None
                else None
            )
            handoff_in_progress = bool(
                active is not None and active.handoff_in_progress
            )
            if active is None:
                break
            if job.message_id in {
                active_message_id,
                successor_message_id,
            }:
                # Self-reclaim: XAUTOCLAIM does not exclude the calling
                # consumer, so after a heartbeat gap a worker can reclaim its
                # OWN active or held-successor entry. Acking either would
                # destroy the job's crash-recovery entry.
                log.warning(
                    "Worker %s: self-reclaim for active job %s after heartbeat silence;"
                    " the entry remains held.",
                    self._store.worker_id,
                    entity_id,
                )
                return
            if handoff_in_progress or successor_message_id is not None:
                # One held successor is sufficient. Extra messages are true
                # duplicates and must not idle in the PEL until they can steal
                # the queued/running successor.
                log.info(
                    "Worker %s: additional duplicate dispatch for job %s acknowledged.",
                    self._store.worker_id,
                    entity_id,
                )
                await self._queue.ack(job.message_id)
                return
            # A queued row while the previous segment is still active is not
            # a reconciler duplicate: it is the durable resume/child-wake
            # successor. The state above may change during this status read.
            # If it fails, the exception propagates and the message remains
            # unacked for redelivery — never degrade an uncertain successor
            # into an ACK.
            if not await self._is_successor_dispatch(job):
                log.info(
                    "Worker %s: duplicate dispatch for active job %s acknowledged.",
                    self._store.worker_id,
                    entity_id,
                )
                await self._queue.ack(job.message_id)
                return
            current = self._active.get(entity_id)
            if current is not active:
                # The old execution completed during the row-status read;
                # re-evaluate and claim normally instead of losing the
                # successor in that handoff window.
                continue
            if current.successor is None and not current.handoff_in_progress:
                current.successor = job
                log.info(
                    "Worker %s: follow-up dispatch for parked job %s held until the"
                    " segment completes.",
                    self._store.worker_id,
                    entity_id,
                )
                return
            # A successor arrived during the status read. Keep the first one
            # and acknowledge this redundant message.
            await self._queue.ack(job.message_id)
            return
        if self._stop.is_set():
            log.info(
                "Worker %s: dispatch for job %s stopped before the database mutation; "
                "the stream entry remains available for redelivery.",
                self._store.worker_id,
                entity_id,
            )
            return
        claimed = await self._claim_dispatch(job, entity_id, takeover=takeover)
        if claimed is None:
            return
        entry = _ActiveJob(job=job, cancel_event=CancelSignal(), attempt=claimed.attempt)
        self._active[entity_id] = entry
        self._start_segment(job, claimed, entry)

    def _start_segment(self, job: TJob, claimed: TClaimed, entry: _ActiveJob) -> None:
        """Start one execution; its task holds the slot until the body has ended.

        The task gets a fresh context: a successor must not inherit what the
        segment before it bound.
        """
        entry.segment = asyncio.create_task(
            self._run_segment(job, claimed, entry.cancel_event),
            name=f"inqtrix-segment-{self._entity_id(job)}",
            context=contextvars.Context(),
        )

    async def _run_segment(
        self, job: TJob, claimed: TClaimed, cancel_event: threading.Event
    ) -> None:
        acked = False
        try:
            acked = await self._execute_segment(job, claimed, cancel_event)
        except Exception:  # noqa: BLE001 - nothing else observes this task
            log.exception(
                "Worker %s: segment for job %s ended with an error; redelivery remains "
                "responsible.",
                self._store.worker_id,
                self._entity_id(job),
            )
        await self._finish_active(job, allow_successor=acked)

    async def _finish_active(self, job: TJob, *, allow_successor: bool) -> None:
        """Release one execution slot and hand off its held successor.

        A successor is activated only after the old stream entry was ACKed.
        Otherwise the old entry could later be redelivered with takeover
        permission and fence out the newly started segment. The successor is
        kept as an active placeholder during its claim so capacity and drain
        never observe a false empty slot.
        """
        entity_id = self._entity_id(job)
        active = self._active.get(entity_id)
        if active is None or active.job.message_id != job.message_id:
            return
        successor = active.successor
        if successor is None or not allow_successor:
            self._active.pop(entity_id, None)
            if successor is not None:
                log.warning(
                    "Worker %s: follow-up dispatch for job %s remains "
                    "unacknowledged because the old stream entry was not safely "
                    "released; redelivery remains responsible.",
                    self._store.worker_id,
                    entity_id,
                )
            return
        placeholder = _ActiveJob(
            job=successor,
            cancel_event=CancelSignal(),
            handoff_in_progress=True,
        )
        self._active[entity_id] = placeholder
        await self._activate_successor(entity_id, placeholder)

    def _drop_placeholder(self, entity_id: str, placeholder: _ActiveJob) -> None:
        if self._active.get(entity_id) is placeholder:
            self._active.pop(entity_id, None)

    async def _activate_successor(
        self, entity_id: str, placeholder: _ActiveJob
    ) -> None:
        """Claim and start a pre-registered successor placeholder."""
        job = placeholder.job
        try:
            if self._stop.is_set():
                self._drop_placeholder(entity_id, placeholder)
                log.info(
                    "Worker %s: follow-up dispatch for job %s not claimed during "
                    "shutdown; redelivery remains responsible.",
                    self._store.worker_id,
                    entity_id,
                )
                return
            # Successor claims carry the same in-transaction fence as every
            # other durable claim; the coalesced check only surfaces an
            # already-latched failure before spending work.
            await self._verify_claim_contract()
            if self._stop.is_set():
                self._drop_placeholder(entity_id, placeholder)
                log.info(
                    "Worker %s: follow-up dispatch for job %s stopped during the claim "
                    "check; redelivery remains responsible.",
                    self._store.worker_id,
                    entity_id,
                )
                return
            claimed = await self._claim_dispatch(job, entity_id, takeover=False)
            if claimed is None:
                self._drop_placeholder(entity_id, placeholder)
                return
            # The row is RUNNING now. Open the placeholder for the NEXT
            # generation: a handoff flag still set when the segment parks would
            # misclassify its legitimate next successor as an extra duplicate.
            if self._active.get(entity_id) is placeholder:
                placeholder.handoff_in_progress = False
            placeholder.attempt = claimed.attempt
            self._start_segment(job, claimed, placeholder)
        except SchemaHeadMismatch as exc:
            self._drop_placeholder(entity_id, placeholder)
            # The in-transaction fence fired on the successor claim. This
            # path runs at the end of a segment's task, so raising would be
            # unobserved -- latching the shared guard is what stops every
            # loop of this process, exactly as the _tick path does.
            self._latch_claim_guard(str(exc))
            log.error(
                "Worker %s: schema head changed under this process; no further claims, "
                "and the follow-up dispatch for job %s remains unacknowledged "
                "(installed=%s, expected=%s).",
                self._store.worker_id,
                entity_id,
                exc.installed,
                exc.expected,
            )
        except (RunBindingNewer, WorkflowUnavailable) as exc:
            self._drop_placeholder(entity_id, placeholder)
            # Raising here would go unobserved, as for the schema fence.
            self._stop_claiming_for_binding(exc, job=job, follow_up=entity_id)
        except Exception:
            self._drop_placeholder(entity_id, placeholder)
            # The successor entry remains unacked. Surface the failure, but do
            # not let an unobserved task's exception disappear.
            log.exception(
                "Worker %s: follow-up dispatch for job %s could not be activated; "
                "redelivery remains responsible.",
                self._store.worker_id,
                entity_id,
            )

    def _heartbeat_message_ids(self) -> list[str]:
        """Active and held-successor stream ids."""
        message_ids: list[str] = []
        for active in self._active.values():
            message_ids.append(active.job.message_id)
            if active.successor is not None:
                message_ids.append(active.successor.message_id)
        return message_ids

    async def _heartbeat_loop(self) -> None:
        # Gated on _terminated, NOT _stop: heartbeats must continue
        # through the drain window or every draining job would be
        # reclaimed and double-executed by another worker.
        while not await aio.wait_for_event(self._terminated, self._heartbeat_seconds):
            try:
                message_ids = self._heartbeat_message_ids()
                if message_ids:
                    await self._queue.heartbeat(message_ids)
            except Exception:  # noqa: BLE001 — heartbeat loss must be visible
                log.warning(
                    "Worker %s: heartbeat failed; active jobs may be reclaimed by other"
                    " workers.",
                    self._store.worker_id,
                    exc_info=True,
                )

    async def _lease_loop(self) -> None:
        # Beside the heartbeat, never inside it: the stream's heartbeat must not
        # wait for Postgres, nor fail with it. Gated on _terminated like the
        # heartbeat: a draining job keeps its lease. One renewal may take one
        # beat at most; the next beat renews again.
        while not await aio.wait_for_event(self._terminated, self._heartbeat_seconds):
            try:
                await asyncio.wait_for(self._renew_leases(), self._heartbeat_seconds)
            except Exception:  # noqa: BLE001 — lease loss must be visible
                self._rest_running_reconcile()
                log.warning(
                    "Worker %s: lease renewal failed; active jobs may be taken over by"
                    " other workers once their lease runs out.",
                    self._store.worker_id,
                    exc_info=True,
                )

    async def _renew_leases(self) -> None:
        """Renew the lease of every claimed active job, one statement per tenant, fenced by the claim's attempt."""
        held: dict[str, dict[str, int]] = {}
        for entity_id, active in self._active.items():
            if active.attempt is not None:
                held.setdefault(active.job.tenant_id, {})[entity_id] = active.attempt
        for tenant_id, attempts in held.items():
            await self._store.arenew_leases(tenant_id, attempts)

    async def _cancel_loop(self) -> None:
        # Gated on _terminated like the heartbeat: users must still be
        # able to cancel jobs that are draining.
        while not await aio.wait_for_event(self._terminated, _CANCEL_POLL_SECONDS):
            try:
                watched = {
                    self._entity_id(active.job): active.job.tenant_id
                    for active in self._active.values()
                    if not active.cancel_event.is_set()
                }
                if not watched:
                    continue
                cancelled = await self._cancel_requested(watched)
            except Exception:  # noqa: BLE001 — poller must not die silently
                log.warning(
                    "Cancellation poller: database query failed.",
                    exc_info=True,
                )
                continue
            for entity_id in cancelled:
                log.info(
                    "Worker %s: cancellation for job %s observed.",
                    self._store.worker_id,
                    entity_id,
                )
                active = self._active.get(entity_id)
                if active is not None:
                    active.cancel_event.set()


def stored_run_request(
    payload: Mapping[str, Any], resolved: Any, workflow: WorkflowDefinition, *, child: bool
) -> RunRequest:
    """Rebuild a run's request from what the run stored when it was accepted.

    Raises:
        RunExecutionFailure: ``workflow_contract_changed`` when the stored request no longer validates
            against this release's request contract; the run then ends cancelled with that reason,
            never as a failure of the server. A body the resolver refuses still fails the run.
    """
    body = payload.get("body", {}) or {}
    try:
        return RunRequest(
            workflow_input=workflow.checked_input(body.get("workflow_input", {}), child=child),
            mode=resolved.mode,
            question=payload["question"],
            history=payload.get("history", ""),
            messages=payload.get("messages", []),
            agent_overrides=resolved.agent_overrides,
            knowledge_filters=resolved.knowledge_filters,
            ui_language=str(body.get("ui_language", "") or ""),
            time_zone=str(body.get("time_zone", "") or ""),
            autonomy=str(body.get("autonomy", "") or ""),
            session_id=str(body.get("session_id", "") or ""),
            document_id=str(body.get("document_id", "") or ""),
            response_form=str(body.get("response_form", "") or ""),
            skill_ids=tuple(
                str(item) for item in (body.get("skill_ids") or [])
            ),
            skill_revisions={
                str(key): int(value)
                for key, value in (
                    body.get("skill_revisions") or {}
                ).items()
            },
            tool_directives=tuple(
                str(item)
                for item in (body.get("tool_directives") or [])
            ),
            source_policy=body.get("source_policy") or {},
            web_recency=body.get("web_recency") or None,
            canvas_context=body.get("canvas_context") or None,
            report_requirement=str(
                body.get("report_requirement", "") or ""
            ),
            report_rules=tuple(
                dict(item)
                for item in (body.get("report_rules") or [])
            ),
            attached_reports=tuple(
                dict(item)
                for item in (body.get("attached_reports") or [])
            ),
            work_profile=str(body.get("work_profile", "") or ""),
            handover=body.get("handover") or None,
        )
    except ValueError as exc:
        raise RunExecutionFailure(
            "workflow_contract_changed", "The stored request of this run no longer matches its workflow."
        ) from exc


class FencedRunHandle(RunHandle):
    """Run handle whose terminal writes carry the claim fence.

    The fence ``(claimed_by, attempt)`` makes a zombie worker's late
    writes a visible no-op instead of overwriting the result of the
    attempt that superseded it.
    """

    def __init__(
        self,
        store: "PostgresRunStore",
        run_id: str,
        cancel_event: CancelSignal,
        attempt: int,
        *,
        segment_id: str | None = None,
        progress_route: ProgressRoute | None = None,
        previous_budget: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            store,
            run_id,
            cancel_event,
            segment_id=segment_id,
            segment_attempt=attempt,
            previous_budget=previous_budget,
            progress_route=progress_route,
        )
        self._fence_attempt = attempt
        # ``terminal_landed`` False also means the dispatch message must
        # NOT be acked by this attempt.
        self.terminal_outcome: str | None = None
        """Which terminal actually landed (completed|failed|cancelled) —
        the honest outcome label for the run_duration segment metric."""

    def emit(self, event_type: str, payload: dict[str, Any] | None = None) -> None:
        """Emit one event, fenced to this claim attempt."""
        emitter = self._emitter()
        if emitter is not None:
            emitter.emit(event_type, payload or {})
            return
        self._store.emit(
            self.run_id,
            event_type,
            payload or {},
            fence_attempt=self._fence_attempt,
        )

    async def aemit(self, event_type: str, payload: dict[str, Any] | None = None) -> None:
        """:meth:`emit` for the segment on the process loop, fenced the same way."""
        emitter = self._emitter()
        if emitter is not None:
            emitter.emit(event_type, payload or {})
            return
        await self._store.aemit(
            self.run_id,
            event_type,
            payload or {},
            fence_attempt=self._fence_attempt,
        )

    @property
    def publication_fence_attempt(self) -> int:
        """Claim attempt that must own both answer-artifact writes."""
        return self._fence_attempt

    async def complete(
        self,
        result: dict[str, Any],
        snapshot: dict[str, Any] | None = None,
    ) -> None:
        """Mark the run completed, fenced to this claim attempt."""
        await self._flush_events()
        self.terminal_landed = await self._store.acomplete(
            self.run_id,
            result,
            snapshot=snapshot,
            full_answer=self.closing is not None and self.closing.full_answer,
            fence_attempt=self._fence_attempt,
        )
        if self.terminal_landed:
            self.terminal_outcome = "completed"

    async def fail(self, message: str, *, error_type: str = "server_error", meter: str | None = None, detail_code: str = "") -> None:
        """Mark the run failed, fenced to this claim attempt."""
        await self._flush_events()
        self.terminal_landed = await self._store.afail(
            self.run_id,
            message,
            error_type=error_type,
            meter=meter,
            detail_code=detail_code,
            fence_attempt=self._fence_attempt,
        )
        if self.terminal_landed:
            self.terminal_outcome = "failed"

    async def cancel(self, reason: str = "cancelled") -> None:
        """Mark the run cancelled, fenced to this claim attempt."""
        await self._flush_events()
        self.terminal_landed = await self._store.amark_cancelled(
            self.run_id, reason=reason, fence_attempt=self._fence_attempt
        )
        if self.terminal_landed:
            self.terminal_outcome = "cancelled"

    async def wait(self, status: Any) -> None:
        """Park the run, fenced to this claim attempt.

        The fence keeps a reclaimed zombie from parking a run the live
        attempt owns. After a successful park the worker loop ACKS the
        dispatch message like a terminal state — the resume re-enqueues
        a FRESH message and any worker continues from the persisted
        payload + checkpoint.
        """
        await self._flush_events()
        parked = await self._store.amark_waiting(
            self.run_id, status=status, fence_attempt=self._fence_attempt
        )
        if not parked:
            from inqtrix.harness.contracts.errors import AgentCancelled

            raise AgentCancelled("Run cancelled.")
        self.parked = True
        self.waiting_for = str(getattr(status, "value", status))


class WorkerLoop(BaseWorkerLoop["QueuedJob", "ClaimedRun"]):
    """Claim-and-execute loop for research runs.

    Args:
        store: Postgres run store (claims, events, terminal writes).
        queue: Valkey queue bound to this worker's consumer name.
        resolver: Agent context resolver — the worker re-resolves the
            persisted request body exactly like the HTTP path, so
            stacks/overrides/mode behave identically.
        registry: Workflow registry shared with the API surface.
        runtime: App-level runtime context.
        concurrency: Parallel executions in this process.
        max_attempts: Delivery budget before dead-lettering.
        heartbeat_seconds: Idle-reset interval for in-flight entries.
        claim_idle_seconds: Reclaim threshold for entries whose owner
            stopped heartbeating.
    """

    _renews_leases = True

    def __init__(
        self,
        *,
        store: "PostgresRunStore",
        queue: "ValkeyRunQueue",
        resolver: "AgentContextResolver",
        registry: "WorkflowRegistry",
        runtime: "RuntimeContext",
        concurrency: int,
        max_attempts: int,
        heartbeat_seconds: float,
        claim_idle_seconds: float,
        quota_service: "QuotaService | None" = None,
        dependency_authorizer: "ExecutionDependencyAuthorizer | None" = None,
        start_followups: Callable[[str | None], Awaitable[None]] | None = None,
        answer_publisher: "AgentAnswerPublisher | None" = None,
        claim_guard: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(
            store=store,
            queue=queue,
            concurrency=concurrency,
            max_attempts=max_attempts,
            heartbeat_seconds=heartbeat_seconds,
            claim_idle_seconds=claim_idle_seconds,
            claim_guard=claim_guard,
        )
        self._resolver = resolver
        self._registry = registry
        self._runtime = runtime
        # Metering for runs that execute off the API process. The worker
        # has no live principal, so token recording uses the canonical user
        # UUID reconstructed from the claimed run row (see _execute).
        self._quota_service = quota_service
        self._dependency_authorizer = dependency_authorizer
        self._start_followups = start_followups
        self._deferred: set[str] = set()
        self._next_deferred = 0.0
        self._answer_publisher = answer_publisher

    def _entity_id(self, job: "QueuedJob") -> str:
        return job.run_id

    async def _aclaim(
        self, entity_id: str, tenant_id: str, *, allow_takeover: bool
    ) -> "ClaimedRun | None":
        # A run executes only under the contract it is bound to; the store
        # compares that binding with what this process registered.
        try:
            claimed = await self._store.aclaim_for_execution(
                entity_id, tenant_id, allow_takeover=allow_takeover,
                restart_inputs=self._registry.restart_inputs(),
                workflow_contracts=self._registry.workflow_contracts(),
            )
        except ClaimDeferred:
            if not self._deferred:
                self._next_deferred = time.monotonic() + _CLAIM_BLOCK_MS / 1000
            self._deferred.add(entity_id)
            raise
        self._deferred.discard(entity_id)
        if claimed is not None and claimed.queued_at is not None:
            _observe_queue_wait(claimed.queued_at, self._concurrency)
        return claimed

    async def _retry_deferred(self, now: float) -> None:
        """Check only remembered ids. PostgreSQL retains the job across a worker restart."""
        if not self._deferred or now < self._next_deferred:
            return
        self._next_deferred = now + _CLAIM_BLOCK_MS / 1000
        batch = list(self._deferred)
        waiting = await self._store.aqueued_dispatches(run_ids=batch)
        self._deferred.difference_update(set(batch).difference(rid for rid, _, _ in waiting))
        for rid, tenant, lane in waiting:
            if lane is not None:
                await self._enqueue_dispatch(rid, tenant, lane)
                self._deferred.discard(rid)

    async def _periodic_maintenance(self) -> None:
        # Parked runs this process could no longer resume end at once, the
        # first time at startup, instead of at their next claim.
        ended = await self._store.aend_outdated_waits(
            self._registry.workflow_contracts()
        )
        if ended:
            log.info(
                "Worker %s ended %d parked runs that their workflow binding no "
                "longer lets resume.",
                self._store.worker_id,
                ended,
            )

        if self._start_followups is not None:
            await self._start_followups(None)

    async def _stale_dispatch(self, *, older_than_seconds: float) -> list[tuple[str, str, TierLane]]:
        return await self._store.aqueued_dispatches(older_than_seconds=older_than_seconds)

    async def _cancel_requested(self, watched: dict[str, str]) -> set[str]:
        return await self._store.acancel_requested_runs(watched)

    async def _enqueue_dispatch(self, entity_id: str, tenant_id: str, lane: TierLane = TierLane.CONTINUATION) -> None:
        await self._queue.enqueue(run_id=entity_id, tenant_id=tenant_id, lane=lane)

    async def _dispatch_status(self, entity_id: str, tenant_id: str) -> str | None:
        return await self._store.adispatch_status(entity_id, tenant_id)

    async def _is_successor_dispatch(self, job: "QueuedJob") -> bool:
        """Recognize a queued resume/wake behind an unwinding segment."""
        return await self._dispatch_status(job.run_id, job.tenant_id) == "queued"

    async def _execute_segment(
        self,
        job: "QueuedJob",
        claimed: "ClaimedRun",
        cancel_event: threading.Event,
    ) -> bool:
        """The run body on the process loop; whether the stream entry was acknowledged."""
        handle = FencedRunHandle(
            self._store,
            job.run_id,
            cancel_event,
            claimed.attempt,
            segment_id=claimed.segment_id,
            previous_budget=claimed.previous_budget,
            progress_route=claimed.progress_route,
        )
        # Correlation for the WHOLE segment: every log line of this
        # segment carries run_id/tenant (JSON mode), and the execution
        # span parents itself in the submitter's trace via the
        # traceparent persisted in request_payload. The segment's task
        # has a context of its own, so neither binding outlives it. The setup lives INSIDE the try so a telemetry failure reaches the
        # log below instead of the segment's task, like every other
        # failure of this body.
        telemetry_stack = ExitStack()
        old_message_acked = False
        try:
            telemetry_stack.enter_context(
                run_execute_span(
                    run_id=job.run_id,
                    tenant_id=job.tenant_id,
                    attempt=claimed.attempt,
                    payload=claimed.request_payload,
                )
            )
            bind_log_context(run_id=job.run_id, tenant=job.tenant_id)
            # Before the try: an exception during resolution still
            # reaches the segment observation below, which needs a
            # defined start time and run_request binding (setup time
            # then counts toward the failed segment — honest enough).
            segment_started = time.monotonic()
            run_request = None
            try:
                payload = claimed.request_payload
                if not payload:
                    raise RuntimeError(
                        ("Run has no saved assignment (request_payload is empty); "
                        "execution cannot start.")
                    )
                requested_stack = payload.get("body", {}).get("stack")
                try:
                    child = bool(
                        claimed.kind == "agent_child" and claimed.progress_route and claimed.progress_route.ancestor_run_ids
                    )
                    resolved = self._resolver.resolve(payload["body"], child=child)
                except StackResolutionError as exc:
                    raise RunExecutionFailure(
                        "provider_unavailable",
                        f"The model provider {requested_stack!r} this run was accepted on is not configured any more.",
                    ) from exc
                if requested_stack and not resolved.stack_name:
                    # The API resolved this run against a named stack the
                    # worker does not know. Running it on the default
                    # providers would swap the model underneath the user.
                    raise RunExecutionFailure(
                        "provider_unavailable",
                        f"The model provider {requested_stack!r} is not configured for this worker; "
                        "worker and API must share the same providers.",
                    )
                if "followup_choices" in payload and resolved.followup_choices() != payload["followup_choices"]:
                    raise RunExecutionFailure(
                        "provider_unavailable",
                        "The selected model or tier is no longer available for this follow-up.",
                    )
                workflow = self._registry.workflow(resolved.mode)
                body = payload.get("body", {}) or {}
                run_request = stored_run_request(payload, resolved, workflow, child=child)
                # Reconstruct quota attribution from the persisted effective
                # actor UUID — the worker has no live principal, but the run's
                # token spend must still count toward that user's monthly
                # quota (the in-process path meters via the principal).
                actor_user_id = (
                    uuid.UUID(str(claimed.execution_actor_user_id))
                    if claimed.execution_actor_user_id is not None
                    else None
                )
                if actor_user_id is None and claimed.created_by_user_id is not None:
                    raise AuthorizationRevoked(
                        "run segment has no explicit effective actor"
                    )
                if actor_user_id is not None:
                    # Same stable pseudonym as in API logs/audit — the
                    # subject stays greppable across both processes.
                    bind_log_context(user=stable_pseudonym("usr", actor_user_id))
                quota_subject = None
                if (
                    self._quota_service is not None
                    and actor_user_id is not None
                    and claimed.created_by_tenant_id
                ):
                    quota_subject = QuotaSubject(
                        tenant_id=claimed.created_by_tenant_id,
                        user_id=actor_user_id,
                    )
                # The segment actor, never the owner by implication, scopes
                # tools, knowledge, child runs, quota, and audit.
                principal = None
                if (
                    actor_user_id is not None
                    and claimed.created_by_tenant_id
                ):
                    principal = Principal(
                        user_id=actor_user_id,
                        kind="oidc_session",
                        tenant_id=claimed.created_by_tenant_id,
                        role="member",
                        scopes=frozenset(claimed.execution_scopes),
                    )

                # One probe for the whole segment, shared with the
                # in-process path: the run is checked also without an
                # actor; the actor and pinned-dependency probes live in the
                # authorizer, and a segment with an actor never runs
                # without it.
                authority = SegmentAuthority(
                    run_store=self._store,
                    run_id=job.run_id,
                    authorizer=self._dependency_authorizer,
                    request=run_request,
                    principal=principal,
                    owner_user_id=claimed.created_by_user_id,
                )

                # Admission for this segment: a resumed segment carries a
                # NEW effective actor who was never checked in this
                # process, and the job may have been queued long ago. Fail
                # closed before burning provider tokens.
                await authority.acheck()
                segment_started = time.monotonic()  # narrow to pure execution
                await execute_run_request(
                    handle,
                    workflow=workflow,
                    run_request=run_request,
                    resolved=resolved,
                    runtime=self._runtime,
                    principal=principal,
                    quota_service=self._quota_service,
                    budget_store=self._store,
                    quota_subject=quota_subject,
                    workspace_id=claimed.workspace_id,
                    trace_root=not body.get("parent_task_id"),
                    authority_check=(
                        authority.check if authority.scoped else None
                    ),
                    answer_publisher=self._answer_publisher,
                    segment=segment_binding(handle, authority),
                )
            except Exception as exc:  # noqa: BLE001 — terminal-write then ack
                log.exception("Worker run %s failed", job.run_id)
                await terminate_native_run(handle, exc)
            if (self._start_followups is not None and handle.terminal_landed
                    and handle.closing is not None and handle.closing.full_answer):
                await self._start_followups(run_request.session_id)
            # Segment metric AFTER terminal resolution (including the
            # exception path's terminate_native_run): the landed
            # terminal (completed|failed|cancelled) or the park is the
            # honest outcome. No landed terminal and no park = this
            # attempt was fenced out on EITHER path — skip; the winning
            # attempt records the segment.
            if getattr(handle, "parked", False):
                segment_outcome: str | None = "parked"
            else:
                segment_outcome = getattr(handle, "terminal_outcome", None)
            if segment_outcome is not None:
                _observe_run_segment(
                    mode=str(getattr(run_request, "mode", "") or ""),
                    outcome=segment_outcome,
                    seconds=time.monotonic() - segment_started,
                )
            if handle.terminal_landed or handle.parked:
                # Terminal state is committed (or the run is PARKED in a
                # waiting status — its resume re-enqueues a fresh
                # message); only now may the stream forget the job.
                await self._queue.ack(job.message_id)
                old_message_acked = True
                _count_worker_job(
                    "runs",
                    "parked" if handle.parked else "terminal",
                )
            else:
                # Fenced out: a superseding attempt owns the run AND
                # this very message id — acking here would strip the
                # new owner's crash-recovery entry. Leave it; the
                # owner acks on completion.
                log.warning(
                    "Worker %s: run %s was taken over by another worker during "
                    "execution; result discarded, and the message remains with the new "
                    "owner.",
                    self._store.worker_id,
                    job.run_id,
                )
                _count_worker_job("runs", "fenced")
        except Exception:  # noqa: BLE001 - the one place that says what failed
            # A failing terminal write or ack must surface in the log with
            # this job's name; the message stays pending and redelivery
            # retries the job.
            log.exception(
                "Worker %s: terminal phase for run %s failed; redelivery remains "
                "responsible.",
                self._store.worker_id,
                job.run_id,
            )
            _count_worker_job("runs", "finalization_failed")
        finally:
            telemetry_stack.close()
        return old_message_acked


def _observe_queue_wait(queued_at: float, concurrency: int) -> None:
    """The durable interval includes personal deferral and survives a new stream entry."""
    from inqtrix.observability.capacity import capacity_monitor
    from inqtrix.observability.metrics_defs import active_metrics

    seconds = max(0.0, time.time() - queued_at)
    capacity_monitor().queue_wait(seconds, limit=concurrency)
    metrics = active_metrics()
    if metrics is not None:
        metrics.observe_queue_wait(seconds=seconds)


def _count_worker_job(loop_name: str, outcome: str) -> None:
    """worker_jobs_total feed — bounded outcome vocabulary."""
    from inqtrix.observability.metrics_defs import active_metrics

    metrics = active_metrics()
    if metrics is not None:
        metrics.count_worker_job(loop=loop_name, outcome=outcome)


def _observe_run_segment(*, mode: str, outcome: str, seconds: float) -> None:
    """run_duration histogram feed (per execution SEGMENT — parked runs
    resume as fresh dispatches, so segments are the honest unit)."""
    from inqtrix.observability.metrics_defs import active_metrics

    metrics = active_metrics()
    if metrics is not None:
        metrics.observe_run(
            mode=mode or "standard",
            outcome=outcome,
            duration_seconds=seconds,
        )
