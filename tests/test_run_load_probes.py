"""The load probes must show what they claim, before any load number is trusted.

Each test provokes the condition a probe exists to report: a blocked event loop,
a pool that is too small, a held checkpoint-saver lock. A probe that stayed quiet
here would report a healthy system no matter how the system behaves.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

_PROBES = Path(__file__).resolve().parent / "load" / "run-load" / "probes" / "with_probes.py"


@pytest.fixture(scope="module")
def probes_module():
    spec = importlib.util.spec_from_file_location("run_load_probes_under_test", _PROBES)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop(spec.name, None)


def test_a_blocking_call_on_the_loop_shows_as_lag(probes_module):
    lag = probes_module.LagHistogram(interval_ms=10)

    async def scenario(block: bool) -> None:
        sampler = asyncio.ensure_future(probes_module.sample_loop_lag(lag.add, interval=0.01))
        await asyncio.sleep(0.05)
        if block:
            time.sleep(0.3)
        await asyncio.sleep(0.05)
        sampler.cancel()

    asyncio.run(scenario(block=False))
    quiet = lag.summary()["max_ms"]
    asyncio.run(scenario(block=True))
    assert quiet < 150
    assert lag.summary()["max_ms"] >= 250


def test_a_stall_counts_the_wake_ups_it_swallowed(probes_module):
    lag = probes_module.LagHistogram(interval_ms=100)
    lag.add(1.0)
    assert lag.summary()["n"] == 1
    lag.add(500.0)
    summary = lag.summary()
    # 500, 400, 300, 200 and 100 ms: five ticks of the loop were late, not one.
    assert summary["n"] == 6
    assert summary["max_ms"] == 500.0
    limits = summary["limits_ms"]
    assert sum(count for limit, count in zip(limits, summary["counts"]) if limit >= 100) == 5
    assert len(summary["counts"]) == len(limits) + 1


def test_a_lag_beyond_the_last_limit_is_kept_and_not_lost(probes_module):
    lag = probes_module.LagHistogram(interval_ms=1_000_000)
    lag.add(2_000_000.0)
    summary = lag.summary()
    assert summary["limits_ms"][-1] < 1_000_000
    assert summary["counts"][-1] == 2
    assert summary["n"] == 2


def test_the_loop_probe_watches_the_loop_uvicorn_serves_on(probes_module):
    import uvicorn

    original_serve = uvicorn.Server.serve
    probes = probes_module.Probes("test")
    probes_module.install_loop_probe(probes)
    try:

        async def blocking_app(scope, receive, send):
            if scope["type"] == "lifespan":
                while (await receive())["type"] != "lifespan.shutdown":
                    await send({"type": "lifespan.startup.complete"})
                await send({"type": "lifespan.shutdown.complete"})
                return
            time.sleep(0.3)
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        server = uvicorn.Server(uvicorn.Config(blocking_app, host="127.0.0.1", port=0, log_config=None))
        thread = threading.Thread(target=server.run)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.02)
            time.sleep(0.25)
            quiet = probes.loop_lag.summary()
            assert quiet["n"] >= 1
            assert quiet["max_ms"] < 150
            port = server.servers[0].sockets[0].getsockname()[1]
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).read()
            time.sleep(0.2)
        finally:
            server.should_exit = True
            thread.join(10)
    finally:
        uvicorn.Server.serve = original_serve
    assert probes.loop_lag.summary()["max_ms"] >= 250


@pytest.fixture
def restored_pools():
    from sqlalchemy.pool import NullPool, QueuePool

    saved = QueuePool._do_get, QueuePool._do_return_conn, NullPool._do_get
    yield
    QueuePool._do_get, QueuePool._do_return_conn, NullPool._do_get = saved


def test_a_small_pool_shows_wait_and_its_peak(probes_module, restored_pools):
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import QueuePool

    probes = probes_module.Probes("test")
    probes_module.install_pool_probes(probes)
    engine = create_engine("sqlite://", poolclass=QueuePool, pool_size=1, max_overflow=0, pool_timeout=5, connect_args={"check_same_thread": False})
    first = engine.connect()
    waited = threading.Event()

    def second() -> None:
        with engine.connect() as connection:
            connection.execute(text("select 1"))
        waited.set()

    thread = threading.Thread(target=second)
    thread.start()
    time.sleep(0.3)
    first.close()
    assert waited.wait(5)
    thread.join()
    summary = next(iter(probes.pools.values())).summary()
    assert summary["peak_in_use"] == 1
    assert summary["in_use"] == 0
    assert summary["wait"]["max_ms"] >= 250
    assert summary["timeouts"] == 0


def test_a_checkout_that_times_out_stays_in_the_numbers(probes_module, restored_pools):
    from sqlalchemy import create_engine
    from sqlalchemy.exc import TimeoutError as PoolTimeout
    from sqlalchemy.pool import QueuePool

    probes = probes_module.Probes("test")
    probes_module.install_pool_probes(probes)
    engine = create_engine("sqlite://", poolclass=QueuePool, pool_size=1, max_overflow=0, pool_timeout=0.2, connect_args={"check_same_thread": False})
    held = engine.connect()
    with pytest.raises(PoolTimeout):
        engine.connect()
    held.close()
    summary = next(iter(probes.pools.values())).summary()
    assert summary["timeouts"] == 1
    assert summary["wait"]["max_ms"] >= 150


def test_a_caller_cancelled_while_it_waits_stays_in_the_numbers(probes_module, restored_pools):
    from sqlalchemy.pool import QueuePool

    def cancelled(self):
        raise asyncio.CancelledError

    QueuePool._do_get = cancelled
    probes = probes_module.Probes("test")
    probes_module.install_pool_probes(probes)
    pool = QueuePool(lambda: None, pool_size=1, max_overflow=0)

    with pytest.raises(asyncio.CancelledError):
        pool._do_get()

    summary = next(iter(probes.pools.values())).summary()
    assert summary["abandoned"] == 1
    assert summary["timeouts"] == 0
    assert summary["wait"]["n"] == 1


def test_null_pool_connections_are_counted(probes_module, restored_pools):
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool

    probes = probes_module.Probes("test")
    probes_module.install_pool_probes(probes)
    engine = create_engine("sqlite://", poolclass=NullPool)
    for _ in range(3):
        with engine.connect() as connection:
            connection.execute(text("select 1"))
    assert probes.null_pool_connects == 3


def test_the_saver_probe_times_the_writes_of_the_real_saver(probes_module, monkeypatch):
    from contextlib import asynccontextmanager
    from unittest.mock import MagicMock

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg_pool import AsyncConnectionPool

    from inqtrix.runs import checkpointing

    calls = []

    async def write(self, *args, **kwargs):
        calls.append(self)

    @asynccontextmanager
    async def wait_for_lock(*args):
        await asyncio.sleep(0.01)
        yield MagicMock()

    # Only the claim check takes time. A probe around just the library misses it.
    monkeypatch.setattr(checkpointing, "_claimed_connection", wait_for_lock)
    monkeypatch.setattr(AsyncPostgresSaver, "aput", write)
    monkeypatch.setattr(AsyncPostgresSaver, "aput_writes", write)
    monkeypatch.setattr(checkpointing.CheckpointerHandle, "aopen", checkpointing.CheckpointerHandle.aopen)
    monkeypatch.setattr(AsyncConnectionPool, "__init__", AsyncConnectionPool.__init__)
    probes = probes_module.Probes("test")
    probes_module.install_saver_probes(probes)

    async def build_and_write() -> None:
        handle = checkpointing.CheckpointerHandle(database_url="postgresql://localhost/unused")
        try:
            await handle.aopen(set_up=False)
            await handle.aopen(set_up=False)
            saver = handle.saver()
            await saver.aput({}, {}, {}, {})
            await saver.aput_writes({}, [], "task")
            await asyncio.to_thread(saver.put, {}, {}, {}, {})
        finally:
            await handle.aclose()

    asyncio.run(build_and_write())
    saver = probes.snapshot()["saver"]
    assert len(calls) == 3
    assert saver["instances"] == 1
    assert saver["put"]["n"] == 2
    assert saver["put_writes"]["n"] == 1
    assert saver["put"]["max_ms"] >= 10
    assert saver["put_writes"]["max_ms"] >= 10


def test_the_statements_of_an_engine_are_counted(probes_module):
    from sqlalchemy import create_engine, event, text
    from sqlalchemy.engine import Engine

    probes = probes_module.Probes("test")
    listener = probes_module.install_statement_probe(probes)
    try:
        engine = create_engine("sqlite://")
        with engine.connect() as connection:
            for _ in range(3):
                connection.execute(text("select 1"))
    finally:
        event.remove(Engine, "before_cursor_execute", listener)
    assert probes.statements == 3
    assert probes.snapshot()["statements"] == 3


def test_the_snapshot_is_served_as_json(probes_module):
    probes = probes_module.Probes("test")
    probes.loop_lag.add(12.0)
    server = probes_module.serve_probes(probes, port=0)
    try:
        port = server.server_address[1]
        body = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/probes", timeout=5))
    finally:
        server.shutdown()
    assert body["process"] == "test"
    assert body["loop_lag"]["n"] == 1
    assert body["loop_lag"]["max_ms"] == 12.0
    assert sum(body["loop_lag"]["counts"]) == 1
    assert body["saver"]["instances"] == 0


def test_the_answer_forwarding_reading_holds_what_a_percentile_needs(probes_module):
    """Each frame the API hands a viewer shows in the reading: the count, the sum and the count up to each bound."""
    from prometheus_client import CollectorRegistry

    from inqtrix.observability.metrics_defs import active_metrics, build_call_metrics, set_active_metrics

    previous = active_metrics()
    metrics = build_call_metrics(CollectorRegistry())
    set_active_metrics(metrics)
    try:
        for seconds in (0.02, 0.03, 0.2):
            metrics.observe_answer_forwarding(seconds)
        reading = probes_module.answer_forwarding_reading()
    finally:
        set_active_metrics(previous)

    assert reading["count"] == 3
    assert reading["sum"] == pytest.approx(0.25)
    assert {bound: reading["buckets"][bound] for bound in ("0.025", "0.05", "0.1", "0.2", "+Inf")} == {
        "0.025": 1,
        "0.05": 2,
        "0.1": 2,
        "0.2": 3,
        "+Inf": 3,
    }


def test_a_heartbeat_that_comes_late_shows_how_late(probes_module, monkeypatch):
    from inqtrix.worker.loop import BaseWorkerLoop

    monkeypatch.setattr(BaseWorkerLoop, "_heartbeat_message_ids", lambda self: ["id"])
    probes = probes_module.Probes("worker")
    probes_module.install_heartbeat_probe(probes)
    loop = BaseWorkerLoop.__new__(BaseWorkerLoop)
    loop._heartbeat_seconds = 0.0

    assert BaseWorkerLoop._heartbeat_message_ids(loop) == ["id"]
    time.sleep(0.05)
    BaseWorkerLoop._heartbeat_message_ids(loop)

    summary = probes.snapshot()["heartbeat_late"]
    assert summary["n"] == 1
    assert summary["max_ms"] >= 40


def test_the_renewals_of_a_lease_count_statements_rows_and_skipped_rows(probes_module, monkeypatch):
    from inqtrix.runs.durable_store import DurableJobStoreBase

    async def renew(self, tenant_id, attempts, *, key, running):
        # A row another transaction holds is skipped, never waited for: the statement leaves it out.
        await asyncio.sleep(0.01)
        return {entity_id for entity_id in attempts if entity_id != "run_locked"}

    monkeypatch.setattr(DurableJobStoreBase, "_renew_leases_db", renew)
    probes = probes_module.Probes("worker")
    probes_module.install_lease_probe(probes)
    store = DurableJobStoreBase.__new__(DurableJobStoreBase)
    beats = [
        {"run_a": 1, "run_locked": 2},
        {},  # a loop without a job sends no statement
        {"run_a": 1, "run_b": 3, "run_locked": 2},
    ]

    async def three_beats() -> list[set[str]]:
        return [await store._renew_leases_db("default", attempts, key=None, running=("running",)) for attempts in beats]

    assert asyncio.run(three_beats()) == [{"run_a"}, set(), {"run_a", "run_b"}], "the probe kept what the renewal returned"
    renewal = probes.snapshot()["lease_renewal"]
    assert {name: renewal[name] for name in ("statements", "rows", "renewed", "skipped")} == {
        "statements": 2,
        "rows": 5,
        "renewed": 3,
        "skipped": 2,
    }
    assert renewal["duration"]["n"] == 2
    assert renewal["duration"]["max_ms"] >= 10


def test_skipped_renewals_are_counted_per_attempt_and_reset_on_success(probes_module, monkeypatch):
    from inqtrix.runs.durable_store import DurableJobStoreBase

    results = iter([set(), set(), set(), set(), {"a", "b"}, set(), set(), set()])

    async def renew(*args, **kwargs):
        return next(results)

    monkeypatch.setattr(DurableJobStoreBase, "_renew_leases_db", renew)
    probes = probes_module.Probes("worker")
    probes_module.install_lease_probe(probes)
    store = DurableJobStoreBase.__new__(DurableJobStoreBase)

    async def beats():
        for attempt in (1, 1, 1, 2, 2, 2, 2, 2):
            await store._renew_leases_db("default", {"a": attempt, "b": attempt}, key=None, running=("running",))

    asyncio.run(beats())
    assert probes.snapshot()["lease_renewal"]["max_consecutive_skips"] == 3


def test_the_worker_installs_the_lease_probe_and_the_api_does_not(probes_module, monkeypatch):
    installed: list[str] = []
    for name in ("install_pool_probes", "install_statement_probe", "install_saver_probes", "serve_probes",
                 "install_loop_probe", "install_live_channel_probe", "install_live_read_probe",
                 "install_worker_loop_probe", "install_heartbeat_probe", "install_lease_probe"):
        monkeypatch.setattr(probes_module, name, lambda *_, name=name: installed.append(name))
    from inqtrix import __main__ as api_main
    from inqtrix.worker import __main__ as worker_main

    monkeypatch.setattr(api_main, "main", lambda: None)
    monkeypatch.setattr(worker_main, "main", lambda: None)
    for process in ("worker", "api"):
        installed.clear()
        monkeypatch.setattr(sys, "argv", ["with_probes.py", process])
        probes_module.main()
        assert ("install_lease_probe" in installed) is (process == "worker"), (process, installed)


def test_the_wakes_the_api_hears_over_valkey_are_counted(probes_module, monkeypatch):
    from inqtrix.runs.live_channel import Wake
    from inqtrix.runs.live_channel_valkey import ValkeyLiveChannel

    monkeypatch.setattr(ValkeyLiveChannel, "_hand_out", ValkeyLiveChannel._hand_out)
    probes = probes_module.Probes("api")
    probes_module.install_live_channel_probe(probes)
    channel = ValkeyLiveChannel(client=object())  # never used: the reader is not started
    heard: list[Wake] = []
    channel.listen(heard.append)

    channel._hand_out(Wake("default", "run_heard", 3))
    channel._hand_out(Wake("default", "run_heard", 4))

    assert [wake.sequence for wake in heard] == [3, 4], "the probe kept a wake from the tails"
    assert probes.snapshot()["live_wakes_heard"] == 2


@pytest.fixture
def restored_live_reads(monkeypatch):
    from inqtrix.auth.permissions import AuthorizationService
    from inqtrix.runs.event_tail import TailHub

    for name in ("__init__", "join", "_woken"):
        monkeypatch.setattr(TailHub, name, getattr(TailHub, name))
    monkeypatch.setattr(
        AuthorizationService, "authorization_generation", AuthorizationService.authorization_generation
    )


def test_a_tail_reads_once_per_wake_however_many_watch(probes_module, restored_live_reads, monkeypatch):
    from inqtrix.runs import event_tail
    from inqtrix.runs.event_tail import TailHub, TailKey
    from inqtrix.runs.live_channel import Wake

    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    probes = probes_module.Probes("api")
    probes_module.install_live_read_probe(probes)

    async def read(tenant_id, run_id, after, limit):
        return [{"run_id": run_id, "sequence": after + 1}] if after < 1 else []

    async def scenario() -> list[int]:
        hub = TailHub(read, job_kind="Native run")
        viewers = [hub.join(TailKey("default", "run_watched"), head=0) for _ in range(3)]
        hub.wake(Wake("default", "run_watched", 1))
        hub.wake(Wake("default", "run_nobody_watches", 1))
        for _ in range(100):
            if all(viewer.queue.qsize() for viewer in viewers):
                break
            await asyncio.sleep(0.01)
        sizes = [viewer.queue.qsize() for viewer in viewers]
        await hub.aclose()
        return sizes

    assert asyncio.run(scenario()) == [1, 1, 1], "every viewer got the one read's row"
    assert probes.snapshot()["live_reads"] == {"Native run": {"joins": 3, "reads": 1, "wakes": 1}}


def test_the_frame_gates_reads_of_the_generation_are_counted(probes_module, restored_live_reads, monkeypatch):
    from inqtrix.auth.permissions import AuthorizationService

    async def generation(self, *, tenant_id, user_id):
        return 7

    monkeypatch.setattr(AuthorizationService, "authorization_generation", generation)
    probes = probes_module.Probes("api")
    probes_module.install_live_read_probe(probes)
    service = AuthorizationService.__new__(AuthorizationService)

    async def three_frames() -> list[int | None]:
        return [await service.authorization_generation(tenant_id="default", user_id=None) for _ in range(3)]

    assert asyncio.run(three_frames()) == [7, 7, 7]
    assert probes.snapshot()["gate_reads"] == 3


def test_the_worker_probe_samples_the_loop_the_worker_serves_on(probes_module, monkeypatch):
    from inqtrix.worker import __main__ as worker_main

    probes = probes_module.Probes("worker")

    async def serve_with_a_blocked_loop(_worker) -> None:
        await asyncio.sleep(0.25)
        time.sleep(0.3)
        await asyncio.sleep(0.25)

    monkeypatch.setattr(worker_main, "_serve", serve_with_a_blocked_loop)
    probes_module.install_worker_loop_probe(probes)

    asyncio.run(worker_main._serve(None))

    assert probes.loop_lag.summary()["max_ms"] >= 150


def test_the_lanes_show_their_peak_use(probes_module):
    from inqtrix import aio

    probes = probes_module.Probes("worker")
    release = threading.Event()

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        aio.configure_loop(loop, blocking_workers=2, provider_workers=1, watch=False)
        try:
            jobs = [asyncio.ensure_future(aio.run_blocking(release.wait, 5)) for _ in range(3)]
            await asyncio.sleep(0.05)
            probes.record_lanes()
            release.set()
            await asyncio.gather(*jobs)
            probes.record_lanes()
        finally:
            aio.close_loop(loop)

    asyncio.run(scenario())

    assert probes.snapshot()["lanes"]["blocking"] == {"running": 2, "waiting": 1, "workers": 2}


def test_the_diagnosis_lowers_the_watchdogs_threshold(probes_module, monkeypatch):
    from inqtrix import aio

    for name in ("_LAG_PROBE_SECONDS", "_STALL_CHECK_SECONDS", "_STALL_SECONDS"):
        monkeypatch.setattr(aio, name, getattr(aio, name))

    probes_module.lower_the_stall_threshold(50)

    assert aio._STALL_SECONDS == pytest.approx(0.05)
    assert aio._LAG_PROBE_SECONDS == pytest.approx(0.01)


@pytest.mark.asyncio
async def test_capacity_probe_includes_zero_waits_and_groups_by_root(probes_module, monkeypatch):
    import hashlib
    from types import SimpleNamespace

    from inqtrix.harness.contracts import budget
    from inqtrix.providers import attempts

    probe = probes_module.Probes("worker")
    monkeypatch.setattr(attempts, "_admission", attempts._admission)
    monkeypatch.setattr(attempts, "_after_attempt", attempts._after_attempt)
    report = SimpleNamespace(latest=SimpleNamespace(root_run_id="shared-root"))
    monkeypatch.setattr(budget, "current_budget_report", lambda: report)
    probes_module.install_capacity_probe(probe)
    key = attempts.CapacityKey("test", "test")
    with attempts._admission(key, attempts.CapacityClass.ANSWER):
        pass
    assert probe.capacity is None
    probe.capacity = {}
    with attempts._admission(key, attempts.CapacityClass.ANSWER):
        pass
    with attempts._admission(key, attempts.CapacityClass.ANSWER) as waiting:
        waiting("concurrency", 1)
        await asyncio.sleep(0.002)
    attempts._after_attempt([], attempts.AttemptOutcome("ok"))
    attempts._after_attempt([], attempts.AttemptOutcome("failed", sent=False))
    probe.capacity, readings = None, probe.capacity
    digest = hashlib.sha256(b"shared-root").hexdigest()
    assert list(readings) == [digest]
    # Even a pre-acceptance 429 without usage was a physical attempt.
    assert readings[digest]["attempts"] == 2
    immediate, delayed = readings[digest]["waits"]
    assert immediate == 0 and delayed > 0
