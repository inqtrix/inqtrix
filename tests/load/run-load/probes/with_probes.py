"""Starts the API or the worker with measurement probes, for the load stack only.

The load stack has to answer questions the application has no instrument for:
how long the event loop stalls, how long a request waits for a pooled connection
and how full each pool gets, how long a checkpoint write takes and waits for
the saver's pool, how many live wakes the API hears over Valkey, what its
tails and frame gates read to serve the live streams, and how many statements
and rows a worker spends renewing the leases of its jobs. These probes
answer them from the outside. The application is not changed and does not know
about them; `compose.run-load.yaml` starts the process through this file instead of
its console script.

    python with_probes.py api
    python with_probes.py worker

The values are served as JSON on 127.0.0.1:9400/probes inside the container, and
the load engine reads them with `podman exec`. Counts and durations only.
"""

from __future__ import annotations

import asyncio
import bisect
import collections
import hashlib
import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

PORT = 9400
_RESERVOIR = 20_000
_LOOP_INTERVAL = 0.1
_LAG_LIMITS_MS = tuple(round(1.25**step, 1) for step in range(53))


class Durations:
    """Recent durations in milliseconds, summarized without unbounded memory."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._recent: collections.deque[float] = collections.deque(maxlen=_RESERVOIR)
        self.count = 0
        self.total_ms = 0.0
        self.max_ms = 0.0

    def add(self, milliseconds: float) -> None:
        with self._lock:
            self._recent.append(milliseconds)
            self.count += 1
            self.total_ms += milliseconds
            self.max_ms = max(self.max_ms, milliseconds)

    def summary(self) -> dict[str, float]:
        with self._lock:
            ordered = sorted(self._recent)
        if not ordered:
            return {"n": 0}
        rank = lambda fraction: ordered[min(len(ordered) - 1, int(fraction * len(ordered)))]
        return {"n": self.count, "total_ms": round(self.total_ms, 1), "p50_ms": round(rank(0.5), 2),
                "p95_ms": round(rank(0.95), 2), "p99_ms": round(rank(0.99), 2), "max_ms": round(self.max_ms, 2)}


class LagHistogram:
    """Event-loop lag in fixed buckets, so that two readings can be subtracted.

    A stalled loop reports one late sample while the wake-ups it swallowed report
    nothing. Each sample therefore also counts those wake-ups, the usual correction
    for coordinated omission: a percentile here is a share of the time, not a share
    of the wake-ups that happened to get through.
    """

    def __init__(self, interval_ms: float = _LOOP_INTERVAL * 1000) -> None:
        self._interval_ms = interval_ms
        self.counts = [0] * (len(_LAG_LIMITS_MS) + 1)
        self.max_ms = 0.0

    def add(self, milliseconds: float) -> None:
        self.max_ms = max(self.max_ms, milliseconds)
        remaining = milliseconds
        while True:
            self.counts[bisect.bisect_left(_LAG_LIMITS_MS, remaining)] += 1
            remaining -= self._interval_ms
            if remaining <= 0:
                return

    def summary(self) -> dict[str, Any]:
        return {"limits_ms": list(_LAG_LIMITS_MS), "counts": list(self.counts), "n": sum(self.counts), "max_ms": round(self.max_ms, 2)}


class PoolProbe:
    """Wait and occupancy of one SQLAlchemy queue pool.

    The wait includes opening a connection when the pool has to: that is what the
    caller waits for. A checkout that fails counts its wait and as a timeout, so the
    worst case stays in the numbers.
    """

    def __init__(self, pool: Any) -> None:
        self.name = type(pool).__name__
        self.size = getattr(pool, "_pool", None).maxsize if hasattr(getattr(pool, "_pool", None), "maxsize") else None
        self.max_overflow = getattr(pool, "_max_overflow", None)
        self.wait = Durations()
        self.in_use = 0
        self.peak = 0
        self.timeouts = 0
        self.abandoned = 0
        self._guard = threading.Lock()

    def failed(self, milliseconds: float) -> None:
        self.wait.add(milliseconds)
        with self._guard:
            self.timeouts += 1

    def gave_up(self, milliseconds: float) -> None:
        """A caller cancelled while it waited: no timeout, but it did not get one."""
        self.wait.add(milliseconds)
        with self._guard:
            self.abandoned += 1

    def got(self, milliseconds: float) -> None:
        self.wait.add(milliseconds)
        with self._guard:
            self.in_use += 1
            self.peak = max(self.peak, self.in_use)

    def returned(self) -> None:
        with self._guard:
            self.in_use = max(0, self.in_use - 1)

    def summary(self) -> dict[str, Any]:
        return {"kind": self.name, "size": self.size, "max_overflow": self.max_overflow, "in_use": self.in_use, "abandoned": self.abandoned, "peak_in_use": self.peak, "timeouts": self.timeouts, "wait": self.wait.summary()}


def event_flush_reading() -> dict[str, Any] | None:
    """What the process's two event-flush histograms add up to: the events written and the lock wait, per flush."""
    from inqtrix.observability.metrics_defs import active_metrics

    metrics = active_metrics()
    if metrics is None:
        return None
    reading: dict[str, Any] = {}
    for key, histogram in (("events", metrics.event_flush_events), ("lock_wait", metrics.event_flush_lock_wait)):
        totals = {"sum": 0.0, "count": 0.0}
        for family in histogram.collect():
            for sample in family.samples:
                for part in totals:
                    if sample.name.endswith("_" + part):
                        totals[part] = sample.value
        reading[key] = totals
    return reading


def answer_forwarding_reading() -> dict[str, Any] | None:
    """What the process's histogram of the answer forwarding delay holds: its count, its sum and the count up to each
    bucket's bound, so that two readings can be subtracted and the percentiles between them estimated."""
    from inqtrix.observability.metrics_defs import active_metrics

    metrics = active_metrics()
    if metrics is None:
        return None
    reading: dict[str, Any] = {"buckets": {}, "count": 0.0, "sum": 0.0}
    for family in metrics.answer_forwarding_delay.collect():
        for sample in family.samples:
            if sample.name.endswith("_bucket"):
                reading["buckets"][sample.labels["le"]] = sample.value
            elif sample.name.endswith("_count"):
                reading["count"] = sample.value
            elif sample.name.endswith("_sum"):
                reading["sum"] = sample.value
    return reading


class Probes:
    """Everything one process measures."""

    def __init__(self, process: str) -> None:
        self.process = process
        self.capacity: dict[str, dict[str, Any]] | None = None
        self.loop_lag = LagHistogram()
        self.pools: dict[int, PoolProbe] = {}
        self.null_pool_connects = 0
        self.savers = 0
        self.checkpoint_put = Durations()
        self.checkpoint_put_writes = Durations()
        self.psycopg_pools: list[Any] = []
        self.statements = 0
        self.lanes: dict[str, dict[str, int]] = {}
        self.heartbeat_late = Durations()
        self.live_wakes_heard = 0
        self.live_reads: dict[str, dict[str, int]] = {}
        self.gate_reads = 0
        self.lease_renewal = {"statements": 0, "rows": 0, "renewed": 0}
        self.max_consecutive_skips = 0
        self.lease_renewal_time = Durations()

    def record_lanes(self) -> None:
        """The peaks of each thread lane: a full lane leaves the loop healthy."""
        from inqtrix import aio

        for name, lane in aio.lane_snapshot().items():
            peak = self.lanes.setdefault(name, {"running": 0, "waiting": 0, "workers": lane.workers})
            peak["running"] = max(peak["running"], lane.running)
            peak["waiting"] = max(peak["waiting"], lane.waiting)

    def snapshot(self) -> dict[str, Any]:
        psycopg = []
        for pool in self.psycopg_pools:
            stats = pool.get_stats()
            psycopg.append({key: stats.get(key) for key in ("pool_size", "pool_min", "pool_max", "requests_num", "requests_queued", "requests_wait_ms", "connections_num")})
        return {
            "process": self.process,
            "loop_lag": self.loop_lag.summary(),
            "event_flush": event_flush_reading(),
            "answer_forwarding": answer_forwarding_reading(),
            "lanes": self.lanes,
            "pools": [probe.summary() for probe in self.pools.values()],
            "null_pool_connects": self.null_pool_connects,
            "statements": self.statements,
            "heartbeat_late": self.heartbeat_late.summary(),
            "live_wakes_heard": self.live_wakes_heard,
            "live_reads": {kind: dict(counts) for kind, counts in list(self.live_reads.items())},
            "gate_reads": self.gate_reads,
            "lease_renewal": {
                **self.lease_renewal,
                "skipped": self.lease_renewal["rows"] - self.lease_renewal["renewed"],
                "max_consecutive_skips": self.max_consecutive_skips,
                "duration": self.lease_renewal_time.summary(),
            },
            "saver": {
                "instances": self.savers,
                "put": self.checkpoint_put.summary(),
                "put_writes": self.checkpoint_put_writes.summary(),
            },
            "checkpointer_pools": psycopg,
        }


async def sample_loop_lag(
    record: Callable[[float], None],
    interval: float = _LOOP_INTERVAL,
    on_tick: Callable[[], None] | None = None,
) -> None:
    """Record how much later than asked this loop came back from a short sleep."""
    while True:
        started = time.perf_counter()
        await asyncio.sleep(interval)
        record(max(0.0, (time.perf_counter() - started - interval) * 1000))
        if on_tick is not None:
            on_tick()


def install_pool_probes(probes: Probes) -> None:
    """Time connection checkout on every queue pool and count NullPool connects."""
    from sqlalchemy.pool import NullPool, QueuePool

    original_get = QueuePool._do_get
    original_return = QueuePool._do_return_conn
    original_null = NullPool._do_get

    def probe_for(pool: Any) -> PoolProbe:
        return probes.pools.setdefault(id(pool), PoolProbe(pool))

    def timed_get(self: Any) -> Any:
        started = time.perf_counter()
        try:
            connection = original_get(self)
        except Exception:
            probe_for(self).failed((time.perf_counter() - started) * 1000)
            raise
        except BaseException:
            probe_for(self).gave_up((time.perf_counter() - started) * 1000)
            raise
        probe_for(self).got((time.perf_counter() - started) * 1000)
        return connection

    def counted_return(self: Any, record: Any) -> None:
        probe_for(self).returned()
        original_return(self, record)

    def counted_null(self: Any) -> Any:
        probes.null_pool_connects += 1
        return original_null(self)

    QueuePool._do_get = timed_get
    QueuePool._do_return_conn = counted_return
    NullPool._do_get = counted_null


def install_statement_probe(probes: Probes) -> Callable[..., None]:
    """Count the statements of every SQLAlchemy engine this process builds."""
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    def counted(*_: Any) -> None:
        probes.statements += 1

    event.listen(Engine, "before_cursor_execute", counted)
    return counted


def install_saver_probes(probes: Probes) -> None:
    """Time the pooled saver's entire write, including checkout and claim validation.

    A connection-bound library writer lives for only one transaction. Count
    each pooled saver once, even if its owner opens it more than once.
    """
    from functools import wraps
    from weakref import WeakSet

    from psycopg_pool import AsyncConnectionPool
    from inqtrix.runs.checkpointing import CheckpointerHandle

    original_open = CheckpointerHandle.aopen
    original_pool_init = AsyncConnectionPool.__init__
    observed = WeakSet()

    def timed(method, durations):
        @wraps(method)
        async def write(*args, **kwargs):
            started = time.perf_counter()
            try:
                return await method(*args, **kwargs)
            finally:
                durations.add((time.perf_counter() - started) * 1000)
        return write

    async def watched_open(self: Any, *args: Any, **kwargs: Any) -> None:
        await original_open(self, *args, **kwargs)
        if self.durable:
            saver = self.saver()
            if saver not in observed:
                observed.add(saver)
                probes.savers += 1
                saver.aput = timed(saver.aput, probes.checkpoint_put)
                saver.aput_writes = timed(saver.aput_writes, probes.checkpoint_put_writes)

    def watched_pool_init(self: Any, *args: Any, **kwargs: Any) -> None:
        original_pool_init(self, *args, **kwargs)
        probes.psycopg_pools.append(self)

    CheckpointerHandle.aopen = watched_open
    AsyncConnectionPool.__init__ = watched_pool_init


def install_loop_probe(probes: Probes) -> None:
    """Sample the server's own event loop from the moment uvicorn serves."""
    import uvicorn

    original_serve = uvicorn.Server.serve

    async def serve(self: Any, *args: Any, **kwargs: Any) -> Any:
        sampler = asyncio.ensure_future(
            sample_loop_lag(probes.loop_lag.add, on_tick=probes.record_lanes)
        )
        try:
            return await original_serve(self, *args, **kwargs)
        finally:
            sampler.cancel()

    uvicorn.Server.serve = serve


def install_worker_loop_probe(probes: Probes) -> None:
    """Sample the worker's one event loop from the moment it serves."""
    from inqtrix.worker import __main__ as worker_main

    original_serve = worker_main._serve

    async def serve(worker: Any) -> None:
        sampler = asyncio.ensure_future(
            sample_loop_lag(probes.loop_lag.add, on_tick=probes.record_lanes)
        )
        try:
            await original_serve(worker)
        finally:
            sampler.cancel()

    worker_main._serve = serve


def install_heartbeat_probe(probes: Probes) -> None:
    """How much later than its interval each heartbeat of a worker loop comes.

    Every tick asks for the message ids, with or without a job, so the gap between
    two questions holds the loop's delay and the previous call to the queue.
    """
    from inqtrix.worker.loop import BaseWorkerLoop

    original = BaseWorkerLoop._heartbeat_message_ids
    previous: dict[int, float] = {}

    def timed(self: Any) -> Any:
        now = time.perf_counter()
        last = previous.get(id(self))
        if last is not None:
            probes.heartbeat_late.add(max(0.0, (now - last - self._heartbeat_seconds) * 1000))
        previous[id(self)] = now
        return original(self)

    BaseWorkerLoop._heartbeat_message_ids = timed


def install_lease_probe(probes: Probes) -> None:
    """Count what a worker spends renewing the leases of its jobs, and time each renewal.

    A loop renews every beat in one statement per tenant: the rows it asks for are the jobs it holds, the rows it
    gets back the leases it renewed. A row another transaction holds is skipped, never waited for, and comes again
    next beat. A loop without a job sends no statement.
    """
    from inqtrix.runs.durable_store import DurableJobStoreBase

    from weakref import WeakKeyDictionary

    skipped = WeakKeyDictionary()
    original = DurableJobStoreBase._renew_leases_db

    async def counted(self: Any, tenant_id: str, attempts: Any, **kwargs: Any) -> Any:
        by_tenant = skipped.setdefault(self, {})
        if not attempts:
            by_tenant.pop(tenant_id, None)
            return await original(self, tenant_id, attempts, **kwargs)
        started = time.perf_counter()
        renewed = await original(self, tenant_id, attempts, **kwargs)
        probes.lease_renewal_time.add((time.perf_counter() - started) * 1000)
        probes.lease_renewal["statements"] += 1
        probes.lease_renewal["rows"] += len(attempts)
        probes.lease_renewal["renewed"] += len(renewed)
        # Only the previous beat of each store is needed. No identifiers leave the probe.
        previous = by_tenant.get(tenant_id, {})
        missed = {
            (job, attempt): previous.get((job, attempt), 0) + 1
            for job, attempt in attempts.items() if job not in renewed
        }
        by_tenant[tenant_id] = missed
        probes.max_consecutive_skips = max(probes.max_consecutive_skips, max(missed.values(), default=0))
        return renewed

    DurableJobStoreBase._renew_leases_db = counted


def install_live_channel_probe(probes: Probes) -> None:
    """Count the wakes the API's reader hears over the Valkey of the job queue: after a restart of it they come back."""
    from inqtrix.runs.live_channel_valkey import ValkeyLiveChannel

    original = ValkeyLiveChannel._hand_out

    def counted(self: Any, wake: Any) -> None:
        probes.live_wakes_heard += 1
        original(self, wake)

    ValkeyLiveChannel._hand_out = counted


def install_live_read_probe(probes: Probes) -> None:
    """Count what the API reads to serve its live streams, the two kinds of read apart.

    A tail reads the new events of its run once per wake, however many viewers it has: per tail kind
    the probe counts its reads, the wakes that reached one of its tails, and the viewers that joined.
    The frame gate reads the viewer's authorization generation once per decision: at the first frame
    after each quarter of a second and at each keepalive.
    """
    from inqtrix.auth.permissions import AuthorizationService
    from inqtrix.runs.event_tail import TailHub

    original_init = TailHub.__init__
    original_join = TailHub.join
    original_woken = TailHub._woken
    original_generation = AuthorizationService.authorization_generation

    def counts(kind: str) -> dict[str, int]:
        return probes.live_reads.setdefault(kind, {"joins": 0, "reads": 0, "wakes": 0})

    def counted_init(self: Any, read: Any, *, job_kind: str) -> None:
        async def counted_read(*args: Any) -> Any:
            counts(job_kind)["reads"] += 1
            return await read(*args)

        original_init(self, counted_read, job_kind=job_kind)

    def counted_join(self: Any, *args: Any, **kwargs: Any) -> Any:
        viewer = original_join(self, *args, **kwargs)
        counts(self._job_kind)["joins"] += 1
        return viewer

    def counted_woken(self: Any, tail: Any, sequence: int) -> None:
        counts(self._job_kind)["wakes"] += 1
        original_woken(self, tail, sequence)

    async def counted_generation(self: Any, **kwargs: Any) -> Any:
        probes.gate_reads += 1
        return await original_generation(self, **kwargs)

    TailHub.__init__ = counted_init
    TailHub.join = counted_join
    TailHub._woken = counted_woken
    AuthorizationService.authorization_generation = counted_generation


def install_capacity_probe(probes: Probes) -> None:
    """Join admissions to a root only inside a dedicated comparison window."""
    from inqtrix.harness.contracts.budget import current_budget_report
    from inqtrix.providers import attempts

    original = attempts._admission
    after = attempts._after_attempt

    def sample() -> dict[str, Any] | None:
        if probes.capacity is None:
            return None
        report = current_budget_report()
        if report is None:
            return None
        root = hashlib.sha256(report.latest.root_run_id.encode()).hexdigest()
        return probes.capacity.setdefault(root, {"waits": [], "attempts": 0})

    def count_attempt(tickets: Any, outcome: Any) -> None:
        after(tickets, outcome)
        # A pre-acceptance 429 still used the transport.
        if (row := sample()) is not None:
            row["attempts"] += 1

    @contextmanager
    def measured(key: Any, cls: Any):
        row = sample()
        if row is None:
            with original(key, cls) as waiting:
                yield waiting
            return
        observer = attempts.AttemptCount()
        try:
            with attempts.bind_attempt_observer(observer), original(key, cls) as waiting:
                yield waiting
        finally:
            row["waits"].append(observer.capacity_seconds * 1000)

    attempts._admission = measured
    attempts._after_attempt = count_attempt


def lower_the_stall_threshold(milliseconds: float) -> None:
    """Diagnosis only: let the watchdog name what holds the loop for this long."""
    from inqtrix import aio

    aio._LAG_PROBE_SECONDS = milliseconds / 5000
    aio._STALL_CHECK_SECONDS = milliseconds / 5000
    aio._STALL_SECONDS = milliseconds / 1000


def serve_probes(probes: Probes, port: int = PORT) -> ThreadingHTTPServer:
    """Serve the snapshot on loopback from a daemon thread."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - the stdlib names it
            if self.path != "/probes":
                self.send_error(404)
                return
            self.reply(probes.snapshot())

        def do_POST(self) -> None:  # noqa: N802
            if self.path not in ("/capacity/start", "/capacity/end"):
                self.send_error(404)
                return
            previous = probes.capacity
            probes.capacity = {} if self.path == "/capacity/start" else None
            self.reply(previous if self.path == "/capacity/end" else {})

        def reply(self, values: Any) -> None:
            body = json.dumps(values).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, name="load-probes", daemon=True).start()
    return server


def main() -> None:
    process = sys.argv[1] if len(sys.argv) > 1 else ""
    if process not in ("api", "worker"):
        raise SystemExit("usage: with_probes.py api|worker")
    probes = Probes(process)
    stall_ms = os.environ.get("INQTRIX_RUN_LOAD_STALL_MS", "").strip()
    if stall_ms:
        lower_the_stall_threshold(float(stall_ms))
    install_pool_probes(probes)
    install_statement_probe(probes)
    install_saver_probes(probes)
    serve_probes(probes)
    if process == "api":
        install_loop_probe(probes)
        install_live_channel_probe(probes)
        install_live_read_probe(probes)
        from inqtrix.__main__ import main as run
    else:
        install_capacity_probe(probes)
        install_worker_loop_probe(probes)
        install_heartbeat_probe(probes)
        install_lease_probe(probes)
        from inqtrix.worker.__main__ import main as run
    run()


if __name__ == "__main__":
    main()
