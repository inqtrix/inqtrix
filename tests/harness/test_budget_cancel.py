"""Only the owner can settle a lease. An interrupted attempt keeps its reservation."""

import asyncio

import pytest

from inqtrix.harness.budget import AccountGuard, InMemoryBudgetLedger
from inqtrix.harness.contracts.budget import BudgetLimits, BudgetMeter as M, BudgetPurpose as P, SettlementStatus
from inqtrix.services.run_service import _book_despite_cancel


@pytest.mark.asyncio
async def test_cancellation_keeps_the_open_attempt_and_a_second_cancel_cannot_lose_the_fold():
    store = InMemoryBudgetLedger()
    await store.open_root("r", "quick", BudgetLimits(total_tokens=80))
    guard = await AccountGuard.start(store, "r", "s", 1)
    started, folding, resume, folded = (asyncio.Event() for _ in range(4))

    async def close():
        folding.set()
        await resume.wait()
        await guard.fold()
        folded.set()

    async def body():
        await guard.reserve_call(
            purpose=P.AGENT_TURN, provider="p", model="m", est_input_tokens=10, max_output_tokens=15,
        )
        started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            await _book_despite_cancel(close)
            raise

    task = asyncio.create_task(body())
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    await asyncio.wait_for(folding.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    resume.set()
    await asyncio.wait_for(folded.wait(), 2)
    result = (await store.snapshot("r")).last_settlement
    assert result.status is SettlementStatus.FOLDED
    assert not result.known
    assert result.unknown_charge == {M.MODEL_CALLS: 1, M.INPUT_TOKENS: 10, M.OUTPUT_TOKENS: 15}


@pytest.mark.asyncio
async def test_lost_lease_charges_the_extended_joint_allowance_once_and_fences_old_writers():
    store = InMemoryBudgetLedger()
    await store.open_root("r", "quick", BudgetLimits(total_tokens=80))
    old = await AccountGuard.start(store, "r", "s", 1)
    await old.reserve_call(
        purpose=P.ANSWER, provider="p", model="m", est_input_tokens=35, max_output_tokens=5,
    )
    granted = old.lease.total_tokens
    assert 40 <= granted <= 80
    new = await AccountGuard.start(store, "r", "s", 2)
    lost = (await store.snapshot("r")).last_settlement
    assert lost.status is SettlementStatus.CHARGED_UNKNOWN and lost.attempt == 1
    assert lost.unallocated_tokens == granted and not lost.known
    assert new.headroom(M.INPUT_TOKENS) == 80 - granted
    with pytest.raises(RuntimeError):
        await old.fold()
    with pytest.raises(RuntimeError):
        await AccountGuard.start(store, "r", "s", 1)
    assert (await store.snapshot("r")).unknown_leases == 1
    await new.fold()
    with pytest.raises(RuntimeError):
        await AccountGuard.start(store, "r", "s", 2)


@pytest.mark.asyncio
async def test_a_lost_grant_does_not_restore_a_smaller_directional_budget():
    store = InMemoryBudgetLedger()
    await store.open_root("r", "quick", BudgetLimits(total_tokens=80, limits={M.INPUT_TOKENS: 8}))
    first = await AccountGuard.start(store, "r", "s", 1)
    await first.reserve_call(
        purpose=P.ANSWER, provider="p", model="m", est_input_tokens=8, max_output_tokens=2,
    )
    next_guard = await AccountGuard.start(store, "r", "s", 2)
    assert next_guard.headroom(M.INPUT_TOKENS) == 0
    assert next_guard.headroom(M.OUTPUT_TOKENS) == 60


@pytest.mark.asyncio
async def test_failure_during_closing_leaves_the_full_lease_for_the_next_claim(caplog):
    from inqtrix.services.run_service import _closing_step

    class Unavailable(InMemoryBudgetLedger):
        async def fold_segment(self, lease, receipts, *, now):
            raise RuntimeError("Storage unavailable")

    store = Unavailable()
    await store.open_root("r", "standard", BudgetLimits(limits={M.MODEL_CALLS: 12}))
    first = await AccountGuard.start(store, "r", "s", 1)
    await _closing_step("r", "budget", first.fold)
    assert "closing step budget failed" in caplog.text
    assert (await store.snapshot("r")).lease == first.lease
    await AccountGuard.start(store, "r", "s", 2)
    assert (await store.snapshot("r")).committed[M.MODEL_CALLS] == 3
    assert ((await store.snapshot("r")).last_settlement).status is SettlementStatus.CHARGED_UNKNOWN
