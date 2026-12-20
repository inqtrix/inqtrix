"""Worker entry point: ``python -m inqtrix.worker`` / ``inqtrix-worker``.

Builds the same composition as the HTTP server (providers, strategies,
registry, resolver) plus worker-scoped Postgres stores and Valkey queues
bound to this worker's consumer name, then runs the claim loops until
SIGTERM/SIGINT. Requires ``INQTRIX_STORAGE_BACKEND=postgres`` and
``INQTRIX_QUEUE_BACKEND=valkey`` — the zero-infrastructure default
deployment has no worker.

One process runs four claim loops when knowledge is enabled: research
runs, durable reindex jobs, aggregate deletions, and upload recovery share the same
fencing/heartbeat/reclaim
machinery (:class:`~inqtrix.worker.loop.BaseWorkerLoop`) over separate
Valkey streams. With knowledge disabled, run and deletion loops remain;
the missing reindex consumer is logged rather than silently omitted.

The process has one event loop. Its long synchronous composition runs off the
loop, between the bootstrap contract check and :func:`_serve`; both run on the
same loop through one :class:`asyncio.Runner`.

Graceful shutdown: stop claiming, drain in-flight jobs for a bounded
window, then exit. Jobs that did not finish are NOT cancelled — the
worker's heartbeat silence hands their dispatch entries to another
worker (at-least-once redelivery, absorbed by the job-row state machine).
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import signal
import socket
import time
from collections.abc import Awaitable
from dataclasses import dataclass
from functools import partial
from typing import Any, Callable

from inqtrix import aio
from inqtrix.logging_config import configure_logging, log_status_line
from inqtrix.runs.postgres_store import PostgresRunStore
from inqtrix.runs.valkey_queue import ValkeyRunQueue
from inqtrix.server.container import build_container, provider_capacity, set_run_event_catalog
from inqtrix.settings import Settings, check_retired_settings
from inqtrix.worker.indexing_loop import IndexingWorkerLoop
from inqtrix.worker.loop import (
    BaseWorkerLoop,
    WorkerClaimGuardError,
    WorkerClaimUnavailableError,
    WorkerLoop,
    job_lease_seconds,
)

# Run as ``python -m inqtrix.worker`` this module's ``__name__`` is
# ``"__main__"``; the logger keeps the import path either way.
log = logging.getLogger("inqtrix.worker.__main__")

_DRAIN_SECONDS = 90.0
# A healthy contract is re-proved once a minute: every probe opens its own
# connection and reads thousands of catalog rows, and per-claim safety does
# not depend on this cadence (the schema fence runs inside every claim
# transaction). A lost database is retried every few seconds so claims resume
# quickly after an outage.
_DATABASE_CONTRACT_INTERVAL_SECONDS = 60.0
_DATABASE_CONTRACT_RETRY_SECONDS = 5.0


class _DatabaseClaimGuard:
    """Coalesce and latch the periodic PostgreSQL claim-safety probe.

    Both run and indexing loops share one instance. The lock prevents two
    concurrent probes, while a latched failure ensures the worker never
    resumes claims after observing an unsafe role or schema revision.
    """

    def __init__(
        self,
        *,
        database_url: str,
        app_role: str,
        login_policy: str,
        interval_seconds: float = _DATABASE_CONTRACT_INTERVAL_SECONDS,
        retry_seconds: float = _DATABASE_CONTRACT_RETRY_SECONDS,
    ) -> None:
        self._database_url = database_url
        self._app_role = app_role
        self._login_policy = login_policy
        self._interval_seconds = interval_seconds
        self._retry_seconds = retry_seconds
        self._lock = asyncio.Lock()
        self._next_check = 0.0
        self._probe_count = 0
        self._probe_seconds = 0.0
        self._failure: str | None = None
        self._unavailable: str | None = None

    async def __call__(self) -> None:
        """Verify when due, or fail immediately after any prior violation."""
        await self._verify(force=False)

    _PROBE_REPORT_EVERY = 50

    def _record_probe(self, seconds: float) -> None:
        """Say what the probe costs at its remaining call sites.

        The probe runs at worker start and on the coalesced interval (one
        shared guard across all loops) -- NOT per claimed job; per-job
        protection is the in-transaction schema fence (assert_schema_head)
        inside every durable-claim transaction. Each probe still opens its
        own connection, runs the schema and grant checks, and disposes the
        engine again under a process-wide lock, so the counter grows with
        wall-clock intervals: a rapidly growing count or a rising mean
        signals probe contention, not claim traffic.
        """
        self._probe_count += 1
        self._probe_seconds += seconds
        if self._probe_count % self._PROBE_REPORT_EVERY:
            return
        log.info(
            "Claim contract probe: %d runs, mean %.0f ms, total %.1f s since process "
            "start.",
            self._probe_count,
            1000 * self._probe_seconds / self._probe_count,
            self._probe_seconds,
        )

    def latch_failure(self, message: str) -> None:
        """Stick the guard shut from outside the probe.

        The in-transaction schema fence fires inside a store's claim
        transaction, not inside this guard's own probe -- but its verdict
        is about the PROCESS (stale code), so it must stop every loop
        sharing this guard, exactly as a failed probe does. Idempotent;
        the first message wins. Runs on the process loop like everything
        that reads the verdict, so no lock is taken.
        """
        if self._failure is None:
            self._failure = message

    async def verify_now(self) -> None:
        """Force an uncoalesced probe; used only by the startup waits.

        The durable claim boundary itself is fenced in-transaction via
        assert_schema_head, so no per-claim forced probe exists.
        """
        await self._verify(force=True)

    async def _verify(self, *, force: bool) -> None:
        """Run the shared latched probe, optionally bypassing coalescing."""
        from inqtrix.storage.runtime_contract import (
            DatabaseRuntimeUnavailableError,
            verify_database_url_runtime_contract,
        )
        from inqtrix.urls import sanitize_log_message

        async with self._lock:
            if self._failure is not None:
                raise WorkerClaimGuardError(self._failure)
            now = time.monotonic()
            if self._unavailable is not None and now < self._next_check:
                raise WorkerClaimUnavailableError(
                    self._unavailable,
                    retry_after_seconds=self._next_check - now,
                )
            if not force and now < self._next_check:
                return
            try:
                probe_started = time.monotonic()
                await verify_database_url_runtime_contract(
                    self._database_url,
                    app_role=self._app_role,
                    login_policy=self._login_policy,
                )
                self._record_probe(time.monotonic() - probe_started)
            except DatabaseRuntimeUnavailableError as exc:
                self._unavailable = sanitize_log_message(exc)
                self._next_check = now + self._retry_seconds
                cause = exc.__cause__ or exc
                log.warning(
                    "Worker database runtime contract temporarily "
                    "unavailable; new claims pause for %.1fs "
                    "(error_type=%s)",
                    self._retry_seconds,
                    type(cause).__name__,
                    extra={
                        "event": "worker.database_contract_unavailable",
                        "retry_after_seconds": self._retry_seconds,
                    },
                )
                raise WorkerClaimUnavailableError(
                    self._unavailable,
                    retry_after_seconds=self._retry_seconds,
                ) from None
            except Exception as exc:
                self._failure = sanitize_log_message(exc)
                raise WorkerClaimGuardError(self._failure) from None
            recovered = self._unavailable is not None
            self._unavailable = None
            self._next_check = now + self._interval_seconds
            if recovered:
                log.info(
                    "Worker database runtime contract recovered; "
                    "new claims resume.",
                    extra={"event": "worker.database_contract_recovered"},
                )


async def _wait_for_database_claim_contract(
    guard: Callable[[], Awaitable[None]],
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Keep bootstrap alive for transient outages, not unsafe contracts."""
    while True:
        try:
            await guard()
        except WorkerClaimUnavailableError as exc:
            await sleep(exc.retry_after_seconds)
            continue
        return


async def _verified_database_claim_contract(
    guard: Callable[[], Awaitable[None]],
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Hold the bootstrap until the contract holds, and NAME what stopped it.

    The message a failed bootstrap dies with is the whole diagnosis an
    operator gets: the process exits, and a container log line is the
    only thing left. Naming one hypothesis — that the orchestrated
    migration job had not reached schema head — while suppressing the
    exception that actually occurred would report a role that cannot log
    in as a schema problem and start the search in the wrong place.

    So the cause travels, twice over: in the message, and as the chained
    exception behind it. It is scrubbed on the way, because a database
    error carries the DSN and the DSN carries the password — the claim
    guard already does this for what it raises, and this covers whatever
    else reaches here.
    """
    from inqtrix.urls import sanitize_log_message

    try:
        await _wait_for_database_claim_contract(guard, sleep=sleep)
    except Exception as exc:
        cause = sanitize_log_message(exc)
        # The scrubbed cause travels in the exception below; the process hook
        # shows it once, at exit. This line stays free of exception text.
        log.error(
            "Worker database runtime contract failed before queue claims "
            "(error_type=%s).",
            type(exc).__name__,
        )
        # The MESSAGE names the cause, scrubbed. The CHAIN is kept only
        # where the cause is sanitized BY CONSTRUCTION: a
        # WorkerClaimGuardError carries the scrubbed text and nothing else,
        # so standing behind the new error costs nothing and helps whoever
        # reads the traceback. Any other exception reaching this broad
        # `except` is a raw driver error, and `raise ... from exc` makes the
        # interpreter print its repr and traceback verbatim — a connection
        # string travels inside those (urls.py:493-497). Naming a cause and
        # printing it raw are two different things.
        raise RuntimeError(
            "Worker database runtime contract failed before queue claims: "
            f"{cause}"
        ) from (exc if isinstance(exc, WorkerClaimGuardError) else None)


_TRACE_RETENTION_INTERVAL_SECONDS = 6 * 3600.0
_TRACE_RETENTION_INITIAL_DELAY_SECONDS = 120.0
_DAILY_RETENTION_INTERVAL_SECONDS = 24 * 3600.0
_DAILY_RETENTION_INITIAL_DELAY_SECONDS = 300.0
_RETENTION_CLOSE_SECONDS = 5.0


def _start_retention(
    *,
    name: str,
    label: str,
    stop_event: asyncio.Event,
    run_pass: "Callable[[], Awaitable[int | None]]",
    interval_seconds: float,
    initial_delay_seconds: float,
    event: str,
    retention_days: int,
) -> "asyncio.Task[None]":
    """Start ONE retention task (traces, audit, usage ledger).

    Deliberately NOT a ``_periodic_maintenance`` hook: the claim loop waits
    for its maintenance, and a database or HTTP cleanup pass must never
    stall claims. A failing pass costs one WARNING, never the
    worker. Overlapping replicas are harmless — every pass is a DELETE
    (or a delete request) that is idempotent by construction.

    Args:
        run_pass: Executes one pass; may return a pruned-row count that
            is logged when non-zero.
    """

    async def _run() -> None:
        delay = initial_delay_seconds
        while not await aio.wait_for_event(stop_event, delay):
            delay = interval_seconds
            try:
                pruned = await run_pass()
                if pruned:
                    log.info(
                        "%s: deleted %d entries older than %d days.",
                        label,
                        pruned,
                        retention_days,
                        extra={
                            "event": event,
                            "pruned": pruned,
                            "retention_days": retention_days,
                        },
                    )
            except Exception:  # noqa: BLE001 — cleanup never kills the worker
                log.warning("%s pass failed.", label, exc_info=True)

    task = asyncio.create_task(_run(), name=name)
    log.info(
        "%s enabled: every %.0fh, entries older than %d days.",
        label,
        interval_seconds / 3600,
        retention_days,
    )
    return task


def _start_trace_retention(
    settings, stop_event: asyncio.Event
) -> "asyncio.Task[None] | None":
    """Langfuse trace retention — otlp mode with a positive day count."""
    observability = settings.observability
    days = int(observability.trace_retention_days or 0)
    if observability.tracing != "otlp" or days <= 0:
        return None

    def _pass() -> None:
        from inqtrix.observability.trace_retention import run_trace_retention

        run_trace_retention(settings)

    return _start_retention(
        name="inqtrix-trace-retention",
        label="Trace-Retention",
        stop_event=stop_event,
        run_pass=partial(aio.run_legacy_segment, _pass),
        interval_seconds=_TRACE_RETENTION_INTERVAL_SECONDS,
        initial_delay_seconds=_TRACE_RETENTION_INITIAL_DELAY_SECONDS,
        event="trace.retention.completed",
        retention_days=days,
    )


def _start_audit_retention(
    settings, stop_event: asyncio.Event, audit_sink
) -> "asyncio.Task[None] | None":
    """audit_log retention through the SECURITY DEFINER prune door."""
    days = int(settings.observability.audit_retention_days or 0)
    prune = getattr(audit_sink, "prune_audit_log", None)
    if days <= 0 or prune is None:
        return None
    return _start_retention(
        name="inqtrix-audit-retention",
        label="Audit-Retention",
        stop_event=stop_event,
        run_pass=partial(prune, days=days),
        interval_seconds=_DAILY_RETENTION_INTERVAL_SECONDS,
        initial_delay_seconds=_DAILY_RETENTION_INITIAL_DELAY_SECONDS,
        event="audit.retention.completed",
        retention_days=days,
    )


def _start_usage_retention(
    settings, stop_event: asyncio.Event, usage_store
) -> "asyncio.Task[None] | None":
    """llm_usage retention through the SECURITY DEFINER prune door."""
    days = int(settings.observability.usage_retention_days or 0)
    prune = getattr(usage_store, "prune", None)
    if days <= 0 or prune is None:
        return None
    return _start_retention(
        name="inqtrix-usage-retention",
        label="Usage-Retention",
        stop_event=stop_event,
        run_pass=partial(prune, days=days),
        interval_seconds=_DAILY_RETENTION_INTERVAL_SECONDS,
        initial_delay_seconds=_DAILY_RETENTION_INITIAL_DELAY_SECONDS,
        event="usage.retention.completed",
        retention_days=days,
    )


def _start_object_orphan_sweep(
    settings, stop_event: asyncio.Event, session_factory
) -> "asyncio.Task[None] | None":
    """Object-store/registry consistency sweep (files without a row)."""
    grace_hours = float(settings.storage.object_orphan_grace_hours or 0.0)
    if grace_hours <= 0 or session_factory is None:
        return None
    if settings.storage.backend != "postgres":
        return None

    def _pass() -> int:
        from inqtrix.server.container import build_object_store
        from inqtrix.storage.object_orphan_sweep import (
            sweep_orphaned_file_objects,
        )

        return sweep_orphaned_file_objects(
            object_store=build_object_store(settings),
            session_factory=session_factory,
            app_role=settings.storage.app_role,
            grace_seconds=grace_hours * 3600.0,
        )

    return _start_retention(
        name="inqtrix-object-orphan-sweep",
        label="Object orphan sweep",
        stop_event=stop_event,
        run_pass=partial(aio.run_legacy_segment, _pass),
        interval_seconds=_DAILY_RETENTION_INTERVAL_SECONDS,
        initial_delay_seconds=_DAILY_RETENTION_INITIAL_DELAY_SECONDS,
        event="object_store.orphan_sweep.completed",
        retention_days=max(1, round(grace_hours / 24.0)),
    )


# Loop class name -> (display name, settings group, field name). Keyed by the
# class actually constructed, so a ceiling is only ever reported for a loop
# this process really runs. The environment-variable name is read from the
# field itself rather than spelled again here, or renaming the alias would
# leave this message pointing at a variable that no longer exists.
_DOMAIN_CEILINGS = {
    "IndexingWorkerLoop": ("Indexing", "knowledge", "reindex_max_concurrent"),
    "UploadWorkerLoop": ("Upload", "server", "upload_max_concurrent"),
    "DeletionWorkerLoop": ("Deletion", "server", "deletion_max_concurrent"),
}


def _ceiling_alias(group: object, field: str) -> str:
    """The environment-variable name a settings field is bound to."""
    return type(group).model_fields[field].alias or field


def _vector_write_slots(settings: "Settings", loops: "list") -> int:
    """Jobs of this worker that may each hold a connection across a vector write."""
    if not settings.knowledge.enabled:
        return 0
    return sum(
        width
        for loop, width in zip(loops, _effective_loop_widths(settings, loops))
        if type(loop).__name__ in {"IndexingWorkerLoop", "DeletionWorkerLoop"}
    )


def _effective_loop_widths(settings: "Settings", loops: "list") -> "list[int]":
    """The width each constructed loop actually runs at.

    Not the process-wide value: a loop bound by its own domain ceiling has
    fewer jobs in flight and therefore asks for fewer connections. Counting
    the process-wide value for all of them would overstate the budget and
    warn on deployments that fit.
    """
    process_wide = settings.queue.worker_concurrency
    widths = []
    for loop in loops:
        entry = _DOMAIN_CEILINGS.get(type(loop).__name__)
        if entry is None:
            widths.append(process_wide)
            continue
        _, group_name, field = entry
        widths.append(
            min(process_wide, getattr(getattr(settings, group_name), field))
        )
    return widths


def _report_binding_ceilings(settings: "Settings", loops: "list") -> None:
    """Name every constructed loop whose ceiling sits below the worker-wide one.

    Each loop runs at the LOWER of ``INQTRIX_WORKER_CONCURRENCY`` and its
    domain ceiling. Raising only the former therefore leaves some loops
    where they were, which looks like the raise did not take effect.

    Only loops this process actually built are named: a worker without the
    knowledge profile runs no indexing loop, and reporting a ceiling for it
    would describe work that cannot happen here.
    """
    process_wide = settings.queue.worker_concurrency
    built = {type(loop).__name__ for loop in loops}
    binding = []
    for key, (name, group_name, field) in _DOMAIN_CEILINGS.items():
        if key not in built:
            continue
        group = getattr(settings, group_name)
        value = getattr(group, field)
        if value < process_wide:
            binding.append(f"{name} {value} ({_ceiling_alias(group, field)})")
    if binding:
        log.info(
            "Worker workload limits under INQTRIX_WORKER_CONCURRENCY=%d: %s. These "
            "loops use the lower value.",
            process_wide,
            ", ".join(binding),
        )


@dataclass
class _Worker:
    """What the synchronous composition hands to the process loop."""

    worker_id: str
    settings: Settings
    container: Any
    loops: list[BaseWorkerLoop]
    stores: list[Any]
    database_engine: Any


def main() -> None:
    """Run one worker process until SIGTERM/SIGINT."""
    resolved = configure_logging(service="worker")
    retired = check_retired_settings()
    log_status_line(resolved, retired=retired)
    settings = Settings()
    # Same instance pepper as the API server: worker log lines must carry
    # the SAME subject pseudonyms, otherwise cross-process correlation
    # (the whole point of the pepper) breaks exactly where runs execute.
    from inqtrix.auth.log_redaction import configure_stable_pseudonyms

    configure_stable_pseudonyms(settings.auth.pseudonym_pepper)
    from inqtrix.observability.otel import setup_tracing

    setup_tracing(settings, service_role="worker")
    if settings.storage.backend != "postgres":
        raise RuntimeError(
            ("The worker requires INQTRIX_STORAGE_BACKEND=postgres; without durable job "
            "rows there is nothing to process.")
        )
    if settings.queue.backend != "valkey" or not settings.queue.valkey_url.strip():
        raise RuntimeError(
            ("The worker requires INQTRIX_QUEUE_BACKEND=valkey and INQTRIX_VALKEY_URL to"
            " be set.")
        )
    if not settings.storage.database_url.strip():
        raise RuntimeError(
            "INQTRIX_STORAGE_BACKEND=postgres requires INQTRIX_DATABASE_URL to be set."
        )

    database_claim_guard = _DatabaseClaimGuard(
        database_url=settings.storage.database_url,
        app_role=settings.storage.app_role,
        login_policy=settings.storage.runtime_login_policy,
    )
    with asyncio.Runner() as runner:
        runner.run(_verified_database_claim_contract(database_claim_guard))
        worker = _compose_worker(settings, database_claim_guard)
        aio.freeze_startup_heap()
        runner.run(_serve(worker))


def _compose_worker(
    settings: Settings, database_claim_guard: _DatabaseClaimGuard
) -> _Worker:
    """Build stores, queues, container and claim loops, off the event loop."""
    # The stores come before the container here: the catalog they write run logs against comes first.
    set_run_event_catalog(settings)
    worker_id = (
        f"{socket.gethostname()}-{os.getpid()}-{secrets.token_hex(4)}"
    )

    from inqtrix.storage.db import build_process_engine

    engine = build_process_engine(settings.storage)
    queue = ValkeyRunQueue(
        url=settings.queue.valkey_url, consumer=worker_id, weights=settings.server.run_lane_weights,
    )
    # The lease a claim of this process holds in the row of a run, an indexing
    # job or a deletion; the claim loops renew it on every heartbeat, and
    # refuse a store without it. Uploads keep a lease of their own.
    lease_seconds = job_lease_seconds(
        heartbeat_seconds=settings.queue.worker_heartbeat_seconds,
        claim_idle_seconds=settings.queue.worker_claim_idle_seconds,
    )
    store = PostgresRunStore(
        engine=engine,
        app_role=settings.storage.app_role,
        # queue=None here is CLAIM-MODE wiring (the ValkeyRunQueue goes
        # to the WorkerLoop, not the store), not in-process ownership —
        # without the explicit recover_orphans=False the store would
        # infer no-queue mode and blanket-fail every open run of the
        # deployment on worker start ("Verwaister Run ...").
        # Crash recovery in queue mode is stream reclaim + the TTL
        # sweeps, never the orphan sweep.
        queue=None,
        # Submission and wake dispatch are separate from claim ownership:
        # children created inside a worker and parents woken by terminal
        # children must return to the shared stream, while queue=None above
        # remains the load-bearing claim-mode contract.
        dispatch_queue=queue,
        recover_orphans=False,
        max_concurrent=(
            settings.server.run_max_concurrent
            or settings.server.max_concurrent
        ),
        max_queue_size=settings.server.run_queue_max_size,
        # DURABLE retention (default 90d), NEVER the in-memory replay TTL
        # (run_completed_ttl_seconds, 300s): the API process sweeps with the
        # durable window, and a sweep of this store with the short replay
        # TTL would delete terminal reports, answers, and child runs after
        # only a few minutes.
        completed_ttl_seconds=settings.server.run_durable_retention_seconds,
        incognito_ttl_seconds=settings.server.run_incognito_retention_seconds,
        worker_id=worker_id,
        # The per-user cap is an ADMISSION bound firing in submit() --
        # and the worker DOES call submit(): an agent run executing
        # here submits its child runs through this very store
        # (the kernel's delegate projections -> run_service.submit). Child
        # runs count against the parent's user, so the cap governs
        # worker-side child submission exactly as it does API-side
        # submission. It does NOT re-check already-admitted runs the
        # worker merely claims and executes.
        max_concurrent_per_user=settings.server.run_max_concurrent_per_user,
        lane_weights=settings.server.run_lane_weights,
        restrict_to_workspace_members=(
            settings.sharing.restrict_to_workspace_members
        ),
        sharing_enabled=settings.sharing.enabled,
        audit_service_starts=settings.observability.audit_service_starts,
        lease_seconds=lease_seconds,
    )
    # The reindex consumer runs in the SAME process when knowledge is
    # enabled: its store claims rows itself (queue=None worker-claim
    # mode, like the run store) over a separate reindex stream. Built
    # before the container so it can be injected (avoids the container
    # constructing an unused dispatch-mode store).
    index_store = None
    index_queue = None
    if settings.knowledge.enabled:
        from inqtrix.runs.indexing_auto_resume import AutoResumePolicy
        from inqtrix.runs.indexing_postgres import PostgresIndexingJobStore
        from inqtrix.runs.indexing_queue import ValkeyIndexingQueue

        index_store = PostgresIndexingJobStore(
            engine=engine,
            app_role=settings.storage.app_role,
            # Claim-mode wiring like the run store above: never sweep.
            queue=None,
            recover_orphans=False,
            max_concurrent=settings.knowledge.reindex_max_concurrent,
            max_queue_size=settings.knowledge.reindex_queue_max_size,
            completed_ttl_seconds=(
                settings.knowledge.reindex_completed_ttl_seconds
            ),
            history_limit=settings.knowledge.reindex_history_limit,
            # Pauses happen here: the plan for their automatic resume too.
            auto_resume=AutoResumePolicy(
                max_attempts=settings.knowledge.reindex_auto_resume_attempts
            ),
            worker_id=worker_id,
            restrict_to_workspace_members=(
                settings.sharing.restrict_to_workspace_members
            ),
            sharing_enabled=settings.sharing.enabled,
            lease_seconds=lease_seconds,
        )
        index_queue = ValkeyIndexingQueue(
            url=settings.queue.valkey_url, consumer=worker_id
        )

    from inqtrix.runs.deletion_postgres import PostgresDeletionOperationStore
    from inqtrix.runs.deletion_queue import ValkeyDeletionQueue

    deletion_store = PostgresDeletionOperationStore(
        engine=engine,
        app_role=settings.storage.app_role,
        queue=None,
        recover_orphans=False,
        max_concurrent=settings.server.deletion_max_concurrent,
        completed_ttl_seconds=(
            settings.server.deletion_receipt_retention_seconds
        ),
        # Same bound as the API: both processes must agree on when an
        # undispatchable operation is given up on, or one keeps reviving
        # what the other just failed.
        dispatch_timeout_seconds=(
            settings.server.deletion_dispatch_timeout_seconds
        ),
        worker_id=worker_id,
        restrict_to_workspace_members=(
            settings.sharing.restrict_to_workspace_members
        ),
        sharing_enabled=settings.sharing.enabled,
        lease_seconds=lease_seconds,
    )
    deletion_queue = ValkeyDeletionQueue(
        url=settings.queue.valkey_url, consumer=worker_id
    )

    from inqtrix.runs.upload_postgres import PostgresUploadOperationStore
    from inqtrix.runs.upload_queue import ValkeyUploadQueue

    upload_store = PostgresUploadOperationStore(
        engine=engine,
        app_role=settings.storage.app_role,
        queue=None,
        recover_orphans=False,
        worker_id=worker_id,
    )
    upload_queue = ValkeyUploadQueue(
        url=settings.queue.valkey_url, consumer=worker_id
    )

    # The same stacks as the API from the same settings: a run resolves to the
    # stack the API stored, on whichever worker claims it.
    from inqtrix.server.stacks import stacks_from_settings

    stacks, default_stack = stacks_from_settings(settings)
    providers = stacks[default_stack].providers
    strategies = stacks[default_stack].strategies
    container = build_container(
        providers=providers,
        strategies=strategies,
        settings=settings,
        stacks=stacks,
        default_stack=default_stack,
        semaphore_factory=lambda: asyncio.Semaphore(
            settings.server.max_concurrent
        ),
        run_store=store,
        indexing_store=index_store,
        deletion_store=deletion_store,
        upload_store=upload_store,
        database_engine=engine,
        serves_http=False,
    )
    indexing_authority = None
    if container.knowledge_service is not None:
        from inqtrix.services.execution_dependency_authority import (
            CollectionEditAuthorizer,
        )

        indexing_authority = CollectionEditAuthorizer(
            authorization=container.permission_service,
            knowledge_service=container.knowledge_service,
            user_lookup=container.run_user_lookup,
        )

    loops: list[BaseWorkerLoop] = [
        WorkerLoop(
            store=store,
            queue=queue,
            resolver=container.resolver,
            registry=container.registry,
            runtime=container.runtime,
            concurrency=settings.queue.worker_concurrency,
            max_attempts=settings.queue.worker_max_attempts,
            heartbeat_seconds=settings.queue.worker_heartbeat_seconds,
            claim_idle_seconds=settings.queue.worker_claim_idle_seconds,
            quota_service=container.quota_service,
            start_followups=container.run_service.start_followups,
            dependency_authorizer=container.run_service.dependency_authorizer,
            answer_publisher=container.run_service.answer_publisher,
            claim_guard=database_claim_guard,
        )
    ]
    if (
        index_store is not None
        and index_queue is not None
        and container.knowledge_service is not None
    ):
        loops.append(
            IndexingWorkerLoop(
                store=index_store,
                queue=index_queue,
                knowledge_service=container.knowledge_service,
                concurrency=min(
                    settings.queue.worker_concurrency,
                    settings.knowledge.reindex_max_concurrent,
                ),
                max_attempts=settings.queue.worker_max_attempts,
                heartbeat_seconds=settings.queue.worker_heartbeat_seconds,
                claim_idle_seconds=settings.queue.worker_claim_idle_seconds,
                quota_service=container.quota_service,
                authority=indexing_authority,
                claim_guard=database_claim_guard,
            )
        )
    else:
        # Visibility over a silent no-op: a knowledge-disabled worker
        # simply has no reindex stream to consume.
        log.info(
            "Worker %s: Knowledge engine disabled; no reindex consumer.",
            worker_id,
        )
    if container.asset_deletion_service is not None:
        from inqtrix.worker.deletion_loop import DeletionWorkerLoop

        loops.append(
            DeletionWorkerLoop(
                store=deletion_store,
                queue=deletion_queue,
                service=container.asset_deletion_service,
                concurrency=min(
                    settings.queue.worker_concurrency,
                    settings.server.deletion_max_concurrent,
                ),
                max_attempts=settings.queue.worker_max_attempts,
                heartbeat_seconds=settings.queue.worker_heartbeat_seconds,
                claim_idle_seconds=settings.queue.worker_claim_idle_seconds,
                claim_guard=database_claim_guard,
            )
        )
    if container.upload_operation_service is not None:
        from inqtrix.worker.upload_loop import UploadWorkerLoop

        loops.append(
            UploadWorkerLoop(
                store=upload_store,
                queue=upload_queue,
                service=container.upload_operation_service,
                concurrency=min(
                    settings.queue.worker_concurrency,
                    settings.server.upload_max_concurrent,
                ),
                max_attempts=settings.queue.worker_max_attempts,
                heartbeat_seconds=settings.queue.worker_heartbeat_seconds,
                claim_idle_seconds=settings.queue.worker_claim_idle_seconds,
                claim_guard=database_claim_guard,
            )
        )
    stores = [store, deletion_store, upload_store]
    if index_store is not None:
        stores.append(index_store)
    return _Worker(
        worker_id=worker_id,
        settings=settings,
        container=container,
        loops=loops,
        stores=stores,
        database_engine=engine,
    )


async def _close_at_shutdown(
    worker_id: str, what: str, close: Callable[[], Awaitable[None]]
) -> None:
    """One failing close must not take the exit decision after it with it."""
    try:
        await close()
    except Exception as exc:  # noqa: BLE001 - shutdown goes on, visibly
        log.warning(
            "Worker %s: closing the %s failed at shutdown (error_type=%s).",
            worker_id,
            what,
            type(exc).__name__,
        )


async def _serve(worker: _Worker) -> None:
    async with provider_capacity(worker.settings, service="worker"):
        await _serve_loops(worker)


async def _serve_loops(worker: _Worker) -> None:
    """Run the claim loops on the process loop until a signal or a fatal failure.

    Leaves through ``os._exit`` when work is still running: the bodies are not
    cancelled, their stream entries go to another worker through heartbeat
    silence, and the runner's implicit cancel path must never reach them.
    """
    worker_id = worker.worker_id
    settings = worker.settings
    container = worker.container
    loops = worker.loops
    event_loop = asyncio.get_running_loop()
    aio.configure_loop(
        event_loop,
        blocking_workers=settings.queue.blocking_pool_size,
        provider_workers=settings.queue.provider_pool_size,
        # One thread per slot, so the lane never bounds tighter than the claim, and
        # room for the short sync steps a body's coroutines hand back to a thread.
        legacy_segment_workers=(
            sum(_effective_loop_widths(settings, loops)) + settings.queue.blocking_pool_size
        ),
    )
    if container.agent_checkpointer is not None:
        # The saver binds this loop; the claim loops start after it.
        await container.agent_checkpointer.aopen()
    stop_event = asyncio.Event()
    retention_stop = asyncio.Event()
    loop_failure: list[Exception] = []

    def _stop_everything() -> None:
        for active_loop in loops:
            active_loop.request_stop()
        retention_stop.set()
        stop_event.set()

    def _request_stop(signum: int) -> None:
        log.info("Worker %s: received signal %d.", worker_id, signum)
        _stop_everything()

    event_loop.add_signal_handler(signal.SIGTERM, _request_stop, signal.SIGTERM)
    event_loop.add_signal_handler(signal.SIGINT, _request_stop, signal.SIGINT)

    async def _run_claim_loop(active_loop: BaseWorkerLoop) -> None:
        try:
            await active_loop.run_forever()
        except Exception as exc:
            loop_failure.append(exc)
            log.error(
                "Worker database/claim contract failed; stopping all claims "
                "(error_type=%s)",
                type(exc).__name__,
            )
            _stop_everything()

    log.info(
        "Inqtrix worker starting | worker_id=%s | loops=%d "
        "| worker_concurrency=%d "
        "| max_attempts=%d | heartbeat=%.0fs | claim_idle=%.0fs",
        worker_id,
        len(loops),
        settings.queue.worker_concurrency,
        settings.queue.worker_max_attempts,
        settings.queue.worker_heartbeat_seconds,
        settings.queue.worker_claim_idle_seconds,
    )
    # A domain ceiling that binds below the process-wide one changes how much
    # work this replica actually does, so it is said rather than inferred from
    # throughput later.
    _report_binding_ceilings(settings, loops)
    # The engines exist by now, so the budget comes from what was built
    # rather than from a count kept by hand alongside them.
    from inqtrix.storage.connection_budget import report_connection_budget

    await report_connection_budget(
        database_url=settings.storage.database_url,
        process_label="worker process",
        pool_size=settings.storage.pool_size,
        pool_max_overflow=settings.storage.pool_max_overflow,
        # The worker executes agent runs too: the checkpointer's own
        # psycopg pool holds connections no engine count can see --
        # same line item the API process reports.
        extra_connections=(
            container.agent_checkpointer.max_connections
            if container.agent_checkpointer is not None
            else 0
        ),
        extra_label="agent checkpointer",
        vector_write_slots=_vector_write_slots(settings, loops),
    )
    # Metrics holder BEFORE the claim loops start: jobs claimed in the
    # startup window (including the immediate crash-recovery drain)
    # would otherwise record nothing.
    from inqtrix.worker.metrics import start_worker_metrics

    start_worker_metrics(settings, worker.database_engine)
    # Usage-ledger recorder — same startup-window rule as the metrics
    # holder; the shutdown path below flushes the last buffer.
    from inqtrix.usage.recorder import install_usage_recorder

    usage_recorder = install_usage_recorder(settings, engine=worker.database_engine)
    usage_recorder.start()
    claim_tasks = [
        asyncio.create_task(_run_claim_loop(active_loop), name=f"inqtrix-claim-{index}")
        for index, active_loop in enumerate(loops)
    ]
    retention_tasks = [
        task
        for task in (
            _start_trace_retention(settings, retention_stop),
            _start_audit_retention(
                settings, retention_stop, container.permission_service.audit_sink
            ),
            _start_usage_retention(settings, retention_stop, usage_recorder.store),
            _start_object_orphan_sweep(
                settings, retention_stop, container.session_factory
            ),
        )
        if task is not None
    ]
    await stop_event.wait()
    # Claims first: a claim in flight can still start a segment, so an empty
    # active set means nothing before the claim tasks have ended. Both share one
    # window, and a claim task still running counts as not drained.
    window_ends = time.monotonic() + _DRAIN_SECONDS
    _, still_claiming = await asyncio.wait(claim_tasks, timeout=_DRAIN_SECONDS)
    if still_claiming:
        log.warning(
            "Worker %s: %d claim loops did not end within the drain window.",
            worker_id,
            len(still_claiming),
        )
    remaining_window = max(0.0, window_ends - time.monotonic())
    drained = all(
        await asyncio.gather(
            *(active_loop.drain(remaining_window) for active_loop in loops)
        )
    ) and not still_claiming
    log.info(
        "Inqtrix worker stopping | worker_id=%s | drained=%s",
        worker_id,
        drained,
    )
    if retention_tasks:
        await asyncio.wait(retention_tasks, timeout=_RETENTION_CLOSE_SECONDS)
    # Their connections live on this loop, so they go before it does. A body
    # still running keeps its store until the process leaves through the exit below.
    if drained:
        for store in worker.stores:
            await _close_at_shutdown(worker_id, "job store", store.aclose)
        # The worker only publishes; the last commits of its stores did so by now.
        close_live_channel = getattr(getattr(container, "live_channel", None), "aclose", None)
        if close_live_channel is not None:
            await _close_at_shutdown(worker_id, "live channel", close_live_channel)
        if container.agent_checkpointer is not None:
            await _close_at_shutdown(
                worker_id, "agent checkpointer", container.agent_checkpointer.aclose
            )
    # Flush the last span batch before exit (BatchSpanProcessor would
    # otherwise drop it — the documented SIGTERM span-loss window).
    from inqtrix.observability.otel import shutdown_tracing

    async def _flush_tracing() -> None:
        await aio.run_blocking(shutdown_tracing)

    await _close_at_shutdown(worker_id, "tracing", _flush_tracing)
    # Same for the last ledger buffer (fail-safe: close never raises out
    # of the flusher; the os._exit paths below may still drop seconds).
    from inqtrix.usage.recorder import set_active_usage_recorder

    await _close_at_shutdown(worker_id, "usage ledger", usage_recorder.aclose)
    set_active_usage_recorder(None)
    # Last of all that uses it, and only when no body still runs: such a body
    # keeps its connections until the process leaves through the exit below.
    if drained:
        await _close_at_shutdown(worker_id, "database engine", worker.database_engine.dispose)
    lanes_busy = any(lane.running for lane in aio.lane_snapshot(event_loop).values())
    aio.close_loop(event_loop)
    if loop_failure and (not drained or lanes_busy):
        os._exit(1)
    if loop_failure:
        # The claim loop's own exception was captured on its thread; it is
        # the only thing that says WHAT failed. Naming the generic contract
        # and dropping it left the operator with a shutdown notice and no
        # diagnosis.
        from inqtrix.urls import sanitize_log_message

        raise RuntimeError(
            "Worker claim contract failed; in-flight jobs were drained and "
            "the process must be restarted after deployment repair: "
            f"{sanitize_log_message(loop_failure[0])}"
            # The MESSAGE names the cause, scrubbed. The CHAIN stays cut:
            # `raise ... from exc` makes the interpreter print the cause's
            # own repr and traceback above this one, and a driver exception
            # carries the DSN it failed to connect with (urls.py:493-497).
            # Naming the cause and printing it raw are two different things;
            # only the first is owed to the reader.
        ) from None
    if not drained or lanes_busy:
        # Lane threads are non-daemon and would block interpreter
        # exit for up to the full job duration; the orchestrator's
        # SIGKILL window plus stream redelivery is the designed
        # recovery path, so leave decisively.
        os._exit(0)


if __name__ == "__main__":
    main()
