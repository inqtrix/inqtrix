"""Deployment limits survive competing processes, late releases and missing wakes."""

import asyncio
import os
from uuid import uuid4

import pytest
import pytest_asyncio

from inqtrix.harness import InMemoryCapacityGate
from inqtrix.harness.contracts.capacity import CapacityClass as C, CapacityKey, CapacityLimits, CapacityTimeout
from inqtrix.runs.capacity_valkey import ValkeyCapacityGate

pytestmark = pytest.mark.valkey


@pytest_asyncio.fixture
async def cluster():
    from valkey.asyncio import Valkey

    url = os.environ["INQTRIX_TEST_VALKEY_URL"]
    client = Valkey.from_url(url, decode_responses=True)
    key = CapacityKey("test", uuid4().hex)
    rate = CapacityKey("test", uuid4().hex)
    limits = {key: CapacityLimits(max_concurrent=1), rate: CapacityLimits(requests_per_minute=1)}
    gates = [
        ValkeyCapacityGate(client, limits, fallback=InMemoryCapacityGate(limits), lease_seconds=0.6)
        for _ in range(3)
    ]
    try:
        yield client, gates, key, rate
    finally:
        for gate in gates:
            await gate.aclose()
        for target in limits:
            await client.delete(*ValkeyCapacityGate.keys(target))
        await client.aclose()


async def get(gate, key, *, seconds=2, cls=C.EXPLORATION):
    return await gate.acquire(key, cls, wait_seconds=seconds)


@pytest.mark.asyncio
async def test_workers_share_capacity_and_a_separate_minute_limit(cluster):
    _, (one, two, three), key, rate = cluster
    grant = await get(one, key)
    await two.release(await get(two, rate))
    reasons = []

    def report(reason, limit):
        reasons.append((reason, limit))

    with pytest.raises(CapacityTimeout):
        await three.acquire(rate, C.EXPLORATION, wait_seconds=0.05, on_wait=report)
    assert set(reasons) == {("rate", 1)}
    reasons.clear()
    with pytest.raises(CapacityTimeout):
        await two.acquire(key, C.EXPLORATION, wait_seconds=0.05, on_wait=report)
    assert set(reasons) == {("concurrency", 1)}
    reasons.clear()
    await three.cooldown(key, seconds=0.2)
    with pytest.raises(CapacityTimeout):
        await two.acquire(key, C.EXPLORATION, wait_seconds=0.05, on_wait=report)
    assert set(reasons) == {("cooldown", None)}
    await one.release(grant)
    await three.release(await get(three, key))


@pytest.mark.asyncio
async def test_death_expires_a_slot_but_a_renewed_request_keeps_it(cluster):
    _, (one, two, three), key, _ = cluster
    old = await get(one, key)
    with pytest.raises(CapacityTimeout):
        await get(two, key, seconds=0.85)
    await one.aclose()
    replacement = await get(three, key)
    assert replacement.waited_seconds > 0
    await one.release(old)
    with pytest.raises(CapacityTimeout):
        await get(two, key, seconds=0.05)
    await three.release(replacement)


@pytest.mark.asyncio
async def test_cancelled_waiter_never_blocks_the_next_worker(cluster):
    _, (one, two, three), key, _ = cluster
    grant = await get(one, key)
    queued = asyncio.create_task(get(two, key))
    await asyncio.sleep(0.08)
    assert not queued.done()
    queued.cancel()
    with pytest.raises(asyncio.CancelledError):
        await queued
    await one.release(grant)
    await three.release(await get(three, key, seconds=0.3))


@pytest.mark.asyncio
async def test_release_wakes_the_highest_priority_waiter_across_workers(cluster):
    _, (one, two, three), key, _ = cluster
    grant = await get(one, key)
    slow = asyncio.create_task(get(two, key))
    await asyncio.sleep(0.06)
    urgent = asyncio.create_task(get(three, key, cls=C.ANSWER))
    await asyncio.sleep(0.06)
    await one.release(grant)
    async with asyncio.timeout(0.7):
        answer = await urgent
    assert not slow.done()
    await three.release(answer)
    await two.release(await slow)


@pytest.mark.asyncio
async def test_an_empty_broker_does_not_strand_a_waiter(cluster):
    client, (one, two, _), key, _ = cluster
    held = await get(one, key)
    waiting = asyncio.create_task(get(two, key))
    await asyncio.sleep(0.08)
    assert not waiting.done()
    await client.delete(*ValkeyCapacityGate.keys(key))
    await two.release(await waiting)
    await one.release(held)


@pytest.mark.asyncio
async def test_cooldown_without_config_is_shared_between_workers(cluster):
    client, (one, two, _), _, _ = cluster
    key = CapacityKey("test", uuid4().hex)
    try:
        await one.cooldown(key, seconds=0.3)
        await two.cooldown(key, seconds=0.01)
        with pytest.raises(CapacityTimeout):
            await get(two, key, seconds=0.05)
        await two.release(await get(two, key))
    finally:
        await client.delete(*ValkeyCapacityGate.keys(key))


@pytest.mark.asyncio
async def test_release_after_a_cancelled_grant_response_and_outage_notice(cluster, monkeypatch, caplog):
    from valkey.exceptions import ConnectionError

    client, (one, two, _), key, rate = cluster
    original = client.eval

    async def cancel_after_write(*args):
        await original(*args)
        monkeypatch.setattr(client, "eval", original)
        raise asyncio.CancelledError

    monkeypatch.setattr(client, "eval", cancel_after_write)
    with pytest.raises(asyncio.CancelledError):
        await get(one, key)
    await two.release(await get(two, key, seconds=0.25))

    monkeypatch.setattr(client, "eval", cancel_after_write)
    with pytest.raises(asyncio.CancelledError):
        await get(one, rate)
    await two.release(await get(two, rate, seconds=0.25))

    async def unavailable(*args):
        raise ConnectionError("unavailable")

    monkeypatch.setattr(client, "eval", unavailable)
    fallback = await get(one, key)
    assert one.degraded and "local" in caplog.text
    with pytest.raises(CapacityTimeout):
        await get(one, key, seconds=0.05)
    await one.release(fallback)
    monkeypatch.setattr(client, "eval", original)
    await one.release(await get(one, key))
    assert not one.degraded


@pytest.mark.asyncio
async def test_one_process_keeps_renewal_outside_request_context(cluster, monkeypatch):
    from contextvars import ContextVar

    client, (one, _, _), key, _ = cluster
    marker = ContextVar("caller", default=None)
    observed = asyncio.Event()
    calls = []
    original = client.eval

    async def record(*args):
        if asyncio.current_task().get_name() == "provider-lease-renewal":
            calls.append(marker.get())
            observed.set()
        return await original(*args)

    monkeypatch.setattr(client, "eval", record)
    token = marker.set("active request")
    try:
        held = await get(one, key)
    finally:
        marker.reset(token)
    await asyncio.wait_for(observed.wait(), timeout=1)
    await one.release(held)
    assert calls and all(value is None for value in calls)


@pytest.mark.asyncio
async def test_a_local_cooldown_survives_reconnection(cluster, monkeypatch):
    from valkey.exceptions import ConnectionError

    client, (one, _, _), key, _ = cluster

    async def down(*args):
        raise ConnectionError("unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(client, "eval", down)
        await one.cooldown(key, seconds=0.25)
    with pytest.raises(CapacityTimeout):
        await get(one, key, seconds=0.05)
    await one.release(await get(one, key))


@pytest.mark.asyncio
@pytest.mark.parametrize("outage_first", [False, True])
async def test_a_change_of_backend_never_reuses_a_live_slot(cluster, monkeypatch, outage_first):
    from valkey.exceptions import ConnectionError

    client, (one, _, _), key, _ = cluster

    async def down(*args):
        raise ConnectionError("unavailable")

    with monkeypatch.context() as patch:
        if outage_first:
            patch.setattr(client, "eval", down)
        held = await get(one, key)
    with monkeypatch.context() as patch:
        if not outage_first:
            patch.setattr(client, "eval", down)
        with pytest.raises(CapacityTimeout):
            await get(one, key, seconds=0.08)
    await one.release(held)
    await one.release(await get(one, key))


@pytest.mark.asyncio
async def test_a_cancelled_unsent_request_wakes_an_existing_rate_waiter(cluster, monkeypatch):
    client, (one, two, _), _, rate = cluster
    written = asyncio.Event()
    real = client.eval

    async def lost_response(*args):
        result = await real(*args)
        if not written.is_set():
            written.set()
            await asyncio.Event().wait()
        return result

    monkeypatch.setattr(client, "eval", lost_response)
    pending = asyncio.create_task(get(one, rate))
    await asyncio.wait_for(written.wait(), 1)
    other = asyncio.create_task(get(two, rate, seconds=0.7))
    await asyncio.sleep(0.1)
    assert not other.done()
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    await two.release(await other)


@pytest.mark.asyncio
async def test_equal_priority_waiters_are_fifo_across_processes(cluster):
    client, (one, two, three), key, _ = cluster
    held = await get(one, key)
    first = asyncio.create_task(get(two, key))
    async with asyncio.timeout(1):
        while await client.zcard(ValkeyCapacityGate.keys(key)[0]) < 2:
            await asyncio.sleep(0.01)
    second = asyncio.create_task(get(three, key))
    async with asyncio.timeout(1):
        while await client.zcard(ValkeyCapacityGate.keys(key)[0]) < 3:
            await asyncio.sleep(0.01)
    await one.release(held)
    grant = await first
    assert not second.done()
    await two.release(grant)
    await three.release(await second)


@pytest.mark.asyncio
async def test_a_waiter_rechecks_the_broker_after_waiting_locally(cluster, monkeypatch):
    from valkey.exceptions import ConnectionError

    client, (one, two, _), key, _ = cluster
    offline = asyncio.Event()

    async def down(*args):
        offline.set()
        raise ConnectionError("unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(client, "eval", down)
        held = await get(one, key)
        offline.clear()
        pending = asyncio.create_task(get(one, key, seconds=0.4))
        await asyncio.wait_for(offline.wait(), timeout=0.2)
        await asyncio.sleep(0.02)
        assert not pending.done()
    await two.cooldown(key, seconds=1)
    await one.release(held)
    with pytest.raises(CapacityTimeout):
        await pending


@pytest.mark.asyncio
async def test_two_process_lifespans_share_the_configured_gate_at_the_actual_attempt(cluster):
    import time
    from types import SimpleNamespace
    from inqtrix.harness import AccountGuard, InMemoryBudgetLedger
    from inqtrix.harness.contracts.budget import BudgetLimits, bind_budget_guard
    from inqtrix.providers.attempts import call_with_retries
    from inqtrix.server.container import provider_capacity
    from inqtrix.settings import ProviderSettings, QueueSettings

    client, _, key, _ = cluster
    settings = SimpleNamespace(
        queue=QueueSettings(backend="valkey", valkey_url=os.environ["INQTRIX_TEST_VALKEY_URL"]),
        providers=ProviderSettings(provider_limits={key.provider: {key.deployment: {"max_concurrent": 1}}}),
    )

    async def account(name):
        ledger = InMemoryBudgetLedger()
        await ledger.open_root(name, "agent", BudgetLimits())
        return await AccountGuard.start(ledger, name, name, 1)

    started = asyncio.Event()
    release = asyncio.Event()
    sent = []

    async def invoke(guard, name):
        async def send(_):
            sent.append(name)
            started.set()
            await release.wait()
            return name

        with bind_budget_guard(guard, subject=None):
            return await call_with_retries(
                send, provider_label=key.provider, model=key.deployment, operation="chat",
                deadline=time.monotonic() + 3, outer_deadline=None, timeout_label="Request",
            )

    async with provider_capacity(settings):
        api = await account("api")
        async with provider_capacity(settings):
            worker = await account("worker")
            assert api.capacity is not worker.capacity
            first = asyncio.create_task(invoke(api, "first"))
            await asyncio.wait_for(started.wait(), 2)
            second = asyncio.create_task(invoke(worker, "second"))
            try:
                async with asyncio.timeout(2):
                    while await client.zcard(ValkeyCapacityGate.keys(key)[0]) != 2:
                        await asyncio.sleep(0.01)
                assert sent == ["first"]
            finally:
                release.set()
                results = await asyncio.gather(first, second)
            assert results == ["first", "second"]
            assert await client.zcard(ValkeyCapacityGate.keys(key)[0]) == 0


@pytest.mark.asyncio
async def test_worker_capacity_history_is_bounded_shared_and_optional(cluster, monkeypatch):
    from inqtrix.observability import capacity

    client, _, key, _ = cluster
    stream = f"test:capacity:{key.deployment}"
    monkeypatch.setattr(capacity, "_STREAM", stream)
    try:
        worker = capacity.CapacityMonitor("worker", client)
        api = capacity.CapacityMonitor("api", client)
        for _ in range(500):
            worker.refused(key, permanent=False)
        await worker.flush()
        records = await api.history()
        assert len(records) == 1
        assert records[0]["reason"] == "provider_throttled" and records[0]["source"].startswith("worker-")
        assert key.deployment not in str(records)
        assert 0 < await client.ttl(stream) <= 86400
        api.success(key, admitted_at=asyncio.get_running_loop().time())
        await api.flush()
        assert await api.history() == records
        worker.success(key, admitted_at=asyncio.get_running_loop().time())
        await worker.flush()
        recovery, warning = await api.history()
        assert recovery["state"] == "recovered" and recovery["count"] == 500
        assert warning == records[0]
        await client.xadd(stream, {"unexpected": "malformed"})
        assert await api.history() is None
    finally:
        await client.delete(stream)


@pytest.mark.asyncio
async def test_an_unsent_grant_restores_the_minute_slot_on_every_worker(cluster):
    _, (one, two, three), _, rate = cluster
    grant = await get(one, rate)
    await one.release(grant, sent=False)
    await two.release(await get(two, rate, seconds=0.5))
    with pytest.raises(CapacityTimeout):
        await get(three, rate, seconds=0.05)
