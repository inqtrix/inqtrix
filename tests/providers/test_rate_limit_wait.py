"""Provider slots, admission time and the lifetime of the physical request."""

import asyncio
import threading
import time

import httpx
import pytest

from inqtrix import aio
from inqtrix.harness import InMemoryCapacityGate
from inqtrix.harness.contracts.capacity import CapacityClass, CapacityKey, CapacityLimits
from inqtrix.providers import base
from inqtrix.providers.attempts import call_with_retries, count_attempts
from inqtrix.providers.base import ProviderAttemptBudget, provider_attempt_scope

KEY = CapacityKey("AzureOpenAI", "chat")


async def call(send, *, seconds=10, outer=None):
    return await call_with_retries(
        send, provider_label=KEY.provider, model=KEY.deployment, operation="chat",
        deadline=time.monotonic() + seconds, outer_deadline=outer, timeout_label="Model request",
    )


@pytest.mark.asyncio
async def test_wait_does_not_consume_the_shared_execution_deadline(standalone_provider_calls):
    gate = InMemoryCapacityGate({KEY: CapacityLimits(max_concurrent=1)})
    standalone_provider_calls.capacity = gate
    held = await gate.acquire(KEY, CapacityClass.ANSWER, wait_seconds=1)
    budget = ProviderAttemptBudget()

    async def send(attempt):
        assert attempt.deadline == budget.deadline
        return attempt.deadline - time.monotonic()

    with provider_attempt_scope(budget), count_attempts() as observed:
        job = asyncio.create_task(call(send, seconds=0.1, outer=time.monotonic() + 3))
        await asyncio.sleep(0.15)
        assert not job.done() and budget.used == 0
        await gate.release(held)
        assert 0 < await job <= 0.1
    assert observed.value == budget.used == 1


@pytest.mark.asyncio
async def test_cancelling_a_waiter_releases_the_reservation_without_an_attempt(standalone_provider_calls):
    gate = InMemoryCapacityGate({KEY: CapacityLimits(max_concurrent=1)})
    standalone_provider_calls.capacity = gate
    held = await gate.acquire(KEY, CapacityClass.ANSWER, wait_seconds=1)

    async def send(_):
        pytest.fail("A waiting request must not be sent.")

    with count_attempts() as observed:
        task = asyncio.create_task(call(send))
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await gate.release(held)
    assert observed.value == 0
    (receipt,) = standalone_provider_calls.receipts
    assert receipt.status == "released" and receipt.actual is None and not receipt.charged


@pytest.mark.asyncio
async def test_cancelled_sync_request_keeps_capacity_until_its_thread_finishes(standalone_provider_calls):
    standalone_provider_calls.capacity = InMemoryCapacityGate({KEY: CapacityLimits(max_concurrent=1)})
    started, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def block():
        loop.call_soon_threadsafe(started.set)
        release.wait(5)

    async def send(_):
        await aio.run_provider_blocking(block)

    async def next_send(_):
        return "ready"

    job = asyncio.create_task(call(send))
    try:
        await asyncio.wait_for(started.wait(), 2)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(job, 1)
        next_job = asyncio.create_task(call(next_send))
        await asyncio.sleep(0.05)
        assert not next_job.done()
    finally:
        release.set()
    assert await asyncio.wait_for(next_job, 2) == "ready"


def refusal(status=429, code="rate_limit_exceeded"):
    request = httpx.Request("POST", "https://provider.test")
    response = httpx.Response(status, json={"error": {"code": code}}, request=request)
    return httpx.HTTPStatusError("Refused", request=request, response=response)


@pytest.mark.asyncio
async def test_capacity_retries_wait_in_the_gate_and_keep_one_receipt_per_send(standalone_provider_calls, monkeypatch):
    from unittest.mock import AsyncMock

    gate = standalone_provider_calls.capacity
    pause = AsyncMock(wraps=gate.cooldown)
    monkeypatch.setattr(gate, "cooldown", pause)
    monkeypatch.setattr(base, "_retry_delay_seconds", lambda *_: 0.14)
    replies = iter([429, 429, 429, 200])
    budget = ProviderAttemptBudget()

    async def send(attempt):
        if next(replies) == 429:
            raise refusal()
        return "done"

    from inqtrix.providers.attempts import observe_retries

    with provider_attempt_scope(budget), count_attempts() as observed, observe_retries("model") as retries:
        assert await call(send, seconds=0.1, outer=time.monotonic() + 2) == "done"
    assert [n["max_attempts"] for n in retries.notices()] == [3, 3, 3]
    assert pause.await_count == 3 and budget.used == 1
    assert observed.value == len(standalone_provider_calls.receipts) == 4


@pytest.mark.asyncio
async def test_only_ordinary_failures_spend_the_error_allowance(standalone_provider_calls, monkeypatch):
    monkeypatch.setattr(base, "_retry_delay_seconds", lambda *_: 0.0)
    replies = iter([500, 429, 500, 500])
    budget = ProviderAttemptBudget()

    async def send(_):
        raise refusal(next(replies))

    with provider_attempt_scope(budget), count_attempts() as observed, pytest.raises(httpx.HTTPStatusError):
        await call(send)
    assert observed.value == 4 and budget.used == 3


@pytest.mark.asyncio
async def test_a_shared_wait_allowance_bounds_standalone_retries(standalone_provider_calls, monkeypatch):
    monkeypatch.setattr(base, "_retry_delay_seconds", lambda *_: 0.1)
    budget = ProviderAttemptBudget()

    async def send(_):
        raise refusal()

    with provider_attempt_scope(budget), count_attempts() as observed, pytest.raises(httpx.HTTPStatusError):
        await call(send, seconds=0.17)
    assert observed.value == 2 and budget.used == 0
    assert 0 < budget.wait_remaining < 0.1


@pytest.mark.asyncio
async def test_terminal_provider_quota_is_not_temporary_capacity(standalone_provider_calls, monkeypatch):
    from inqtrix.provider_failure_contract import ProviderFailureKind, classify_provider_failure

    monkeypatch.setattr(base, "_retry_delay_seconds", lambda *_: 0.0)

    async def send(_):
        raise refusal(code="insufficient_quota")

    with count_attempts() as observed, pytest.raises(httpx.HTTPStatusError) as error:
        await call(send)
    assert classify_provider_failure(error.value).kind == ProviderFailureKind.TERMINAL
    assert observed.value == 1


@pytest.mark.asyncio
async def test_throttle_warnings_are_grouped_and_recover_only_on_the_same_deployment(
    standalone_provider_calls, monkeypatch, caplog,
):
    monkeypatch.setattr(base, "_retry_delay_seconds", lambda *_: 0.0)
    replies = iter([429, 429, 200])

    async def send(_):
        if next(replies) == 429:
            raise refusal()
        return "done"

    caplog.set_level("INFO")
    assert await call(send) == "done"
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and "provider_throttled" in warnings[0].message
    assert any("recovered" in r.message and "count=2" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_a_throttle_beyond_exploration_leaves_the_answer_reserve(standalone_provider_calls, monkeypatch):
    from inqtrix.harness.contracts.errors import BudgetExhausted

    monkeypatch.setattr(standalone_provider_calls, "remaining_seconds", lambda *, exploring=False: 1 if exploring else 10)
    monkeypatch.setattr(base, "_retry_delay_seconds", lambda *_: 3)

    async def send(_):
        raise refusal()

    with pytest.raises(BudgetExhausted) as exc, count_attempts() as observed:
        await call(send)
    assert exc.value.soft and exc.value.detail_code == "capacity"
    assert observed.value == 1
    assert standalone_provider_calls.receipts[0].status == "released"


@pytest.mark.asyncio
async def test_cancellation_publishing_a_pause_keeps_the_received_refusal(standalone_provider_calls, monkeypatch):
    publishing = asyncio.Event()

    async def pause(*args, **kwargs):
        publishing.set()
        await asyncio.Event().wait()

    async def send(_):
        raise refusal()

    monkeypatch.setattr(standalone_provider_calls.capacity, "cooldown", pause)
    job = asyncio.create_task(call(send))
    await asyncio.wait_for(publishing.wait(), 1)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    (receipt,) = standalone_provider_calls.receipts
    assert receipt.status == "released" and not receipt.charged


@pytest.mark.asyncio
async def test_throttled_stream_pauses_siblings_without_replaying_visible_text(standalone_provider_calls, monkeypatch):
    from unittest.mock import AsyncMock
    from inqtrix.harness.contracts.errors import StreamInterrupted
    from inqtrix.providers.attempts import stream_with_retries

    async def send(_):
        yield "visible"
        raise refusal()

    pause = AsyncMock()
    monkeypatch.setattr(standalone_provider_calls.capacity, "cooldown", pause)
    monkeypatch.setattr(base, "_retry_delay_seconds", lambda *_: 2)
    visible = []
    with pytest.raises(StreamInterrupted), count_attempts() as observed:
        async for part in stream_with_retries(
            send, provider_label=KEY.provider, model=KEY.deployment, operation="chat",
            deadline=time.monotonic() + 10, outer_deadline=None, timeout_label="Model request",
        ):
            visible.append(part)
    assert visible == ["visible"] and observed.value == 1
    pause.assert_awaited_once_with(KEY, seconds=2)


@pytest.mark.asyncio
async def test_capacity_history_only_reports_slow_admission_and_real_recovery(caplog):
    from inqtrix.observability.capacity import CapacityMonitor

    monitor = CapacityMonitor("worker")
    monitor.queue_wait(0.01, limit=40)
    assert await monitor.history() == []
    monitor.queue_wait(7, limit=40)
    monitor.queue_wait(12, limit=40)
    monitor.queue_wait(0.01, limit=40)
    last, first = await monitor.history()
    assert first["reason"] == "queue_wait" and first["limit"] == 40
    assert last["state"] == "recovered" and last["wait_seconds"] == 12 and last["count"] == 2
    assert "INQTRIX_WORKER_CONCURRENCY" in caplog.text


@pytest.mark.asyncio
async def test_a_search_cannot_hide_an_admission_timeout(standalone_provider_calls, monkeypatch):
    from unittest.mock import MagicMock
    from inqtrix.exceptions import AgentRateLimited
    from tests.test_providers_azure_web_search import _provider
    from inqtrix.harness.contracts.capacity import CapacityTimeout

    async def unavailable(*args, **kwargs):
        raise CapacityTimeout

    monkeypatch.setattr(standalone_provider_calls.capacity, "acquire", unavailable)
    with pytest.raises(AgentRateLimited):
        await _provider(MagicMock()).asearch("query")


@pytest.mark.asyncio
async def test_a_burst_is_summarized_even_if_the_provider_stays_silent(monkeypatch, caplog):
    from inqtrix.observability import capacity

    monkeypatch.setattr(capacity, "_REPORT_INTERVAL", 0.02)
    monitor = capacity.CapacityMonitor("api")
    for _ in range(500):
        monitor.refused(KEY, permanent=False)
    monitor.success(CapacityKey(KEY.provider, "other"), admitted_at=time.monotonic())
    await asyncio.sleep(0.06)
    summary, first = await monitor.history()
    assert first["provider"] == "AzureOpenAI" and first["count"] == 1
    assert summary["state"] == "summary" and summary["count"] == 500
    assert len(caplog.records) == 2


@pytest.mark.asyncio
async def test_capacity_is_reported_before_a_blocked_request_is_admitted(standalone_provider_calls, monkeypatch):
    from inqtrix.observability import capacity

    monkeypatch.setattr(capacity, "_SLOW_SECONDS", 0.02)
    gate = InMemoryCapacityGate({KEY: CapacityLimits(max_concurrent=1)})
    standalone_provider_calls.capacity = gate
    held = await gate.acquire(KEY, CapacityClass.ANSWER, wait_seconds=1)

    async def send(_):
        return "ok"

    job = asyncio.create_task(call(send))
    try:
        await asyncio.sleep(0.06)
        assert not job.done()
        (warning,) = await capacity.capacity_monitor().history()
        assert warning["reason"] == "provider_wait" and warning["limit"] == 1
    finally:
        await gate.release(held)
        await job


@pytest.mark.asyncio
async def test_an_earlier_request_finishing_does_not_clear_a_later_throttle(standalone_provider_calls, monkeypatch):
    from inqtrix.observability.capacity import capacity_monitor

    started = asyncio.Event()
    release = asyncio.Event()

    async def earlier(_):
        started.set()
        await release.wait()
        return "ok"

    async def later(_):
        raise refusal()

    monkeypatch.setattr(base, "_retry_delay_seconds", lambda *_: 60)
    job = asyncio.create_task(call(earlier))
    await started.wait()
    with pytest.raises(httpx.HTTPStatusError):
        await call(later)
    release.set()
    await job
    assert [entry["state"] for entry in await capacity_monitor().history()] == ["warning"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cooldown", [True, False])
async def test_a_configured_target_reports_the_actual_blocking_resource(
    standalone_provider_calls, monkeypatch, cooldown,
):
    from inqtrix.observability import capacity

    monkeypatch.setattr(capacity, "_SLOW_SECONDS", 0.02)
    gate = InMemoryCapacityGate({KEY: CapacityLimits(max_concurrent=3, requests_per_minute=1)})
    standalone_provider_calls.capacity = gate
    if cooldown:
        await gate.cooldown(KEY, seconds=5)
    else:
        await gate.release(await gate.acquire(KEY, CapacityClass.ANSWER, wait_seconds=1))

    async def send(_):
        pytest.fail("The target has no capacity.")

    job = asyncio.create_task(call(send))
    await asyncio.sleep(0.06)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    (warning,) = await capacity.capacity_monitor().history()
    assert warning["reason"] == ("provider_pause" if cooldown else "provider_rate")
    assert warning["limit"] == (None if cooldown else 1)


@pytest.mark.asyncio
async def test_progress_names_the_oldest_active_wait_before_any_transport(standalone_provider_calls):
    from inqtrix.harness.contracts.progress import LivenessCount, bind_liveness

    gate = InMemoryCapacityGate({KEY: CapacityLimits(max_concurrent=1)})
    standalone_provider_calls.capacity = gate
    held = await gate.acquire(KEY, CapacityClass.ANSWER, wait_seconds=1)
    count = LivenessCount()

    async def send(_):
        return "ok"

    with bind_liveness(count):
        first = asyncio.create_task(call(send))
        await asyncio.sleep(0.01)
        second = asyncio.create_task(call(send))
        await asyncio.sleep(0.01)
        try:
            frame = count.liveness()
            assert frame.waiting_for == "capacity" and frame.provider_calls == 0
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            assert count.liveness().waiting_since > frame.waiting_since
        finally:
            first.cancel()
            await gate.release(held)
            await asyncio.gather(first, second, return_exceptions=True)
    assert second.result() == "ok"
    assert count.liveness().waiting_since is None and count.provider_calls == 1


@pytest.mark.asyncio
async def test_provider_metrics_count_a_throttle_and_the_actual_wait_without_target_ids(
    standalone_provider_calls, monkeypatch,
):
    import prometheus_client
    from inqtrix.observability import metrics_defs

    registry = prometheus_client.CollectorRegistry()
    metrics = metrics_defs.build_call_metrics(registry)
    monkeypatch.setattr(metrics_defs, "active_metrics", lambda: metrics)
    monkeypatch.setattr(base, "_retry_delay_seconds", lambda *_: 0.02)
    replies = iter([429, 200])

    async def send(_):
        if next(replies) == 429:
            raise refusal()
        return "ok"

    assert await call(send) == "ok"
    assert registry.get_sample_value("inqtrix_provider_throttles_total", {"provider": "AzureOpenAI"}) == 1
    assert registry.get_sample_value("inqtrix_provider_capacity_wait_seconds_count", {"class": "exploration"}) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [True, False])
async def test_progress_reporting_cannot_cancel_or_replace_a_provider_attempt(
    standalone_provider_calls, caplog, cancel,
):
    from inqtrix.harness.contracts.progress import LivenessCount, bind_liveness

    def broken():
        raise RuntimeError("Progress unavailable.")

    async def send(_):
        return "ok"

    gate = InMemoryCapacityGate({KEY: CapacityLimits(max_concurrent=1)})
    standalone_provider_calls.capacity = gate
    held = await gate.acquire(KEY, CapacityClass.ANSWER, wait_seconds=1)
    count = LivenessCount(on_change=broken)
    with bind_liveness(count):
        job = asyncio.create_task(call(send))
        await asyncio.sleep(0.01)
        if cancel:
            job.cancel()
        await gate.release(held)
        if cancel:
            with pytest.raises(asyncio.CancelledError):
                await job
        else:
            assert await job == "ok"
    assert count.liveness() is None or count.liveness().waiting_for is None
    assert "capacity progress" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("already_cancelled", [False, True])
async def test_closing_a_segment_releases_its_waiters_before_charging(already_cancelled):
    from inqtrix.harness import AccountGuard, InMemoryBudgetLedger
    from inqtrix.harness.contracts.budget import BudgetLimits, bind_budget_guard

    store = InMemoryBudgetLedger()
    await store.open_root("r", "standard", BudgetLimits(total_tokens=4000))
    guard = await AccountGuard.start(store, "r", "s", 1)
    guard.capacity = InMemoryCapacityGate({KEY: CapacityLimits(max_concurrent=1)})
    held = await guard.capacity.acquire(KEY, CapacityClass.ANSWER, wait_seconds=1)

    async def send(_):
        pytest.fail("No request can start after a segment ends.")

    with bind_budget_guard(guard, subject=None):
        jobs = [asyncio.create_task(call(send)) for _ in range(2)]
        await asyncio.sleep(0)
        assert all(not job.done() for job in jobs)
        if already_cancelled:
            jobs[0].cancel()
        try:
            result = await guard.fold()
            assert all(job.done() for job in jobs)
            assert not result.known and not result.unknown_charge
        finally:
            for job in jobs:
                if not job.done():
                    job.cancel()
            outcomes = await asyncio.gather(*jobs, return_exceptions=True)
            await guard.capacity.release(held)
    assert all(isinstance(exc, asyncio.CancelledError) for exc in outcomes)


@pytest.mark.asyncio
async def test_an_expired_request_returns_its_unused_minute_slot(standalone_provider_calls, monkeypatch):
    from inqtrix.exceptions import AgentTimeout
    from inqtrix.providers import attempts

    gate = InMemoryCapacityGate({KEY: CapacityLimits(requests_per_minute=1)})
    standalone_provider_calls.capacity = gate
    original = attempts._check_provider_operation_deadline

    def expire_after_grant(*args, **kwargs):
        if gate.busy(KEY):
            raise AgentTimeout("expired")
        original(*args, **kwargs)

    async def send(_):
        pytest.fail("An expired operation cannot be sent.")

    monkeypatch.setattr(attempts, "_check_provider_operation_deadline", expire_after_grant)
    with pytest.raises(AgentTimeout):
        await call(send)
    assert not gate.busy(KEY)
    assert standalone_provider_calls.receipts[0].status == "released"


@pytest.mark.asyncio
async def test_closing_wins_a_simultaneous_grant_without_waiting_for_the_caller():
    from inqtrix.harness import AccountGuard, InMemoryBudgetLedger
    from inqtrix.harness.contracts.budget import BudgetLimits, bind_budget_guard

    entered = asyncio.Event()
    finished = asyncio.Event()

    class LateGrant(InMemoryCapacityGate):
        async def acquire(self, *args, **kwargs):
            grant = await super().acquire(*args, **kwargs)
            entered.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                return grant

    store = InMemoryBudgetLedger()
    await store.open_root("r", "standard", BudgetLimits(total_tokens=4000))
    guard = await AccountGuard.start(store, "r", "s", 1)
    gate = LateGrant({KEY: CapacityLimits(requests_per_minute=1)})
    guard.capacity = gate

    async def send(_):
        pytest.fail("A late grant cannot start a request.")

    async def caller():
        with bind_budget_guard(guard, subject=None):
            with pytest.raises(asyncio.CancelledError):
                await call(send)
        await finished.wait()

    task = asyncio.create_task(caller())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        async with asyncio.timeout(2):
            result = await guard.fold()
        assert not gate.busy(KEY)
        assert not result.unknown_charge
    finally:
        finished.set()
        await task


@pytest.mark.asyncio
async def test_a_thread_stop_drains_the_cancelled_admission_before_settlement(configured_test_loop):
    from inqtrix.harness import AccountGuard, InMemoryBudgetLedger
    from inqtrix.harness.contracts.budget import BudgetLimits, bind_budget_guard

    entered = threading.Event()
    returning = asyncio.Event()
    release = asyncio.Event()

    class WaitingGate(InMemoryCapacityGate):
        async def acquire(self, *args, **kwargs):
            entered.set()
            try:
                await asyncio.Future()
            finally:
                returning.set()
                await release.wait()

    def stop():
        if entered.is_set():
            raise InterruptedError

    async def send(_):
        pytest.fail("No request can be sent while waiting.")

    store = InMemoryBudgetLedger()
    await store.open_root("r", "standard", BudgetLimits(total_tokens=4000))
    guard = await AccountGuard.start(store, "r", "s", 1)
    guard.capacity = WaitingGate({})
    async with asyncio.timeout(3):
        with bind_budget_guard(guard, subject=None), pytest.raises(InterruptedError):
            await aio.run_legacy_segment(lambda: aio.call_from_thread(call(send), while_waiting=stop))
        await returning.wait()
        closing = asyncio.create_task(guard.fold())
        await asyncio.sleep(0)
        try:
            assert not closing.done()
        finally:
            release.set()
        result = await closing
    assert not result.known and not result.unknown_charge
