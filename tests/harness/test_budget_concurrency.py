"""Cross-thread callers always reserve on the guard's owning event loop."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, get_ident

import pytest

from inqtrix import aio
from inqtrix.harness.budget import AccountGuard, InMemoryBudgetLedger
from inqtrix.harness.contracts.budget import (
    BudgetContextMissing, BudgetLimits, BudgetMeter as M, BudgetPurpose as P,
    bind_budget_guard, bind_budget_purpose, current_budget_guard, current_budget_purpose,
    current_capacity_subject,
)
from inqtrix.harness.contracts.errors import BudgetExhausted


class SlowLedger(InMemoryBudgetLedger):
    concurrent = 0
    peak = 0
    extensions = 0

    async def extend_lease(self, *args, **kwargs):
        self.extensions += 1
        self.concurrent += 1
        self.peak = max(self.concurrent, self.peak)
        try:
            await asyncio.sleep(0)
            return await super().extend_lease(*args, **kwargs)
        finally:
            self.concurrent -= 1


async def reserve(guard):
    return await guard.reserve_call(
        purpose=P.ANSWER, provider="p", model="m", est_input_tokens=1, max_output_tokens=1,
    )


@pytest.mark.asyncio
async def test_tasks_and_foreign_threads_share_one_finite_lease():
    store = SlowLedger()
    await store.open_root("r", "standard", BudgetLimits(limits={M.MODEL_CALLS: 699}))
    guard = await AccountGuard.start(store, "r", "s", 1)
    barrier = Barrier(8, timeout=8)

    async def spend():
        accepted = 0
        for _ in range(50):
            try:
                ticket = await reserve(guard)
            except BudgetExhausted as exc:
                assert exc.meter is M.MODEL_CALLS
                continue
            accepted += 1
            await asyncio.sleep(0)
            guard.settle_call(ticket, input_tokens=1, output_tokens=1, sent=True)
        return accepted

    def worker():
        barrier.wait()
        return get_ident(), aio.call_from_thread(spend())

    with ThreadPoolExecutor(max_workers=8) as pool:
        loop = asyncio.get_running_loop()
        threads = [loop.run_in_executor(pool, worker) for _ in range(8)]
        results = await asyncio.wait_for(asyncio.gather(*threads, *(spend() for _ in range(8))), 20)
        with pytest.raises(RuntimeError, match="loop"):
            await loop.run_in_executor(pool, lambda: asyncio.run(reserve(guard)))
    assert len({thread for thread, _ in results[:8]}) == 8
    assert sum(count for _, count in results[:8]) + sum(results[8:]) == 699
    assert store.peak == 1 and store.extensions > 0
    assert (await guard.fold()).known[M.MODEL_CALLS] == 699


@pytest.mark.asyncio
async def test_an_expansion_does_not_authorize_a_closed_guard():
    ledger = SlowLedger()
    await ledger.open_root("r", "quick", BudgetLimits(limits={M.MODEL_CALLS: 2}))
    guard = await AccountGuard.start(ledger, "r", "s", 1)
    await reserve(guard)
    waiting = asyncio.create_task(reserve(guard))
    await asyncio.sleep(0)
    assert ledger.concurrent == 1
    await guard.fold()
    with pytest.raises(RuntimeError):
        await waiting
    with pytest.raises(RuntimeError, match="closed"):
        await reserve(guard)


@pytest.mark.asyncio
async def test_bindings_follow_the_process_bridge_and_restore_the_outer_context():
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "standard", BudgetLimits())
    guard = await AccountGuard.start(ledger, "r", "s", 1)

    def bindings():
        return current_budget_guard(), current_capacity_subject(), current_budget_purpose()

    async def on_loop():
        return bindings()

    with bind_budget_guard(guard, subject="team"), bind_budget_purpose(P.SEARCH):
        with bind_budget_purpose(P.ANSWER):
            assert await aio.run_blocking(bindings) == (guard, "team", P.ANSWER)
        assert await aio.run_legacy_segment(lambda: aio.call_from_thread(on_loop())) == (guard, "team", P.SEARCH)
    assert current_budget_purpose() is P.UNATTRIBUTED
    with pytest.raises(BudgetContextMissing):
        current_budget_guard()


@pytest.mark.asyncio
@pytest.mark.parametrize("limit,large,small", [(8, 7, 2), (100, 30, 20)])
async def test_a_fast_admission_while_growing_a_lease_cannot_spend_the_same_capacity(limit, large, small):
    class Waiting(SlowLedger):
        async def extend_lease(self, lease, required):
            extending.set()
            await release.wait()
            return await super().extend_lease(lease, required)

    extending, release = asyncio.Event(), asyncio.Event()
    ledger = Waiting()
    await ledger.open_root("r", "quick", BudgetLimits(total_tokens=limit))
    guard = await AccountGuard.start(ledger, "r", "s", 1)
    slow = asyncio.create_task(guard.reserve_call(
        purpose=P.ANSWER, provider="p", model="m", est_input_tokens=large, max_output_tokens=0,
    ))
    await asyncio.wait_for(extending.wait(), 2)
    await guard.reserve_call(
        purpose=P.ANSWER, provider="p", model="m", est_input_tokens=small, max_output_tokens=0,
    )
    release.set()
    if large + small > limit:
        with pytest.raises(BudgetExhausted):
            await slow
        assert guard.headroom(M.INPUT_TOKENS) == limit - small
    else:
        await slow
        assert guard.headroom(M.INPUT_TOKENS) == limit - small - large


@pytest.mark.asyncio
async def test_two_ready_callers_cannot_both_book_the_last_slot():
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "quick", BudgetLimits(limits={M.MODEL_CALLS: 1}))
    guard = await AccountGuard.start(ledger, "r", "s", 1)
    results = await asyncio.gather(reserve(guard), reserve(guard), return_exceptions=True)
    assert sum(isinstance(item, BudgetExhausted) for item in results) == 1
    assert (await guard.fold()).unknown_charge[M.MODEL_CALLS] == 1
