"""Admission is local to the lease until it needs more capacity or a refreshed deadline."""

import pytest

from inqtrix.harness.budget import AccountGuard, InMemoryBudgetLedger
from inqtrix.harness.contracts.budget import BudgetLimits, BudgetMeter as M, BudgetPurpose as P
from inqtrix.harness.contracts.errors import BudgetExhausted, ErrorCode


async def reserve(guard, purpose=P.AGENT_TURN, **kwargs):
    return await guard.reserve_call(
        purpose=purpose, provider="p", model="m", est_input_tokens=4, max_output_tokens=6, **kwargs,
    )


@pytest.mark.asyncio
async def test_joint_limit_and_reserve_are_not_available_twice():
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "standard", BudgetLimits(
        total_tokens=29, reserve={M.OUTPUT_TOKENS: 10}, limits={M.MODEL_CALLS: 5},
    ))
    guard = await AccountGuard.start(ledger, "r", "s", 1)
    await reserve(guard)
    with pytest.raises(BudgetExhausted) as exc:
        await reserve(guard)
    assert exc.value.code is ErrorCode.BUDGET_EXHAUSTED and exc.value.soft
    await reserve(guard, P.ANSWER)
    with pytest.raises(BudgetExhausted) as exc:
        await reserve(guard, P.REVIEW)
    assert not exc.value.soft
    assert guard.headroom(M.OUTPUT_TOKENS) == 9


@pytest.mark.asyncio
async def test_a_small_lease_grows_before_refusing_and_keeps_the_answer_turn():
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "standard", BudgetLimits(limits={M.MODEL_CALLS: 4}, reserve={M.MODEL_CALLS: 1}))
    guard = await AccountGuard.start(ledger, "r", "s", 1)
    assert guard.lease.amounts[M.MODEL_CALLS] == 1
    for _ in range(3):
        await reserve(guard)
    with pytest.raises(BudgetExhausted):
        await reserve(guard)
    await reserve(guard, P.JUDGE)
    assert guard.headroom(M.MODEL_CALLS) == 0
    assert guard.headroom(M.INPUT_TOKENS) is None


@pytest.mark.asyncio
async def test_money_limit_requires_a_bound_on_every_priced_search_component():
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "standard", BudgetLimits(limits={M.COST_MICROS: 100}))
    guard = await AccountGuard.start(ledger, "r", "s", 1)
    with pytest.raises(BudgetExhausted) as unknown:
        await reserve(guard)
    assert unknown.value.detail_code == "price_unknown"
    for extra in ({}, {"max_search_calls": 1}, {"max_model_cost_micros": 20}):
        with pytest.raises(BudgetExhausted, match="cost_micros"):
            await reserve(guard, P.SEARCH, search_fee_micros=10, **extra)
    with pytest.raises(BudgetExhausted):
        await reserve(guard, P.SEARCH, search_fee_micros=14, max_search_calls=3, max_model_cost_micros=59)
    for purpose in (P.SEARCH, P.RERANK, P.EMBEDDING):
        ticket = await reserve(guard, purpose)
        assert M.COST_MICROS not in ticket.amounts
    await ledger.open_root("free", "standard", BudgetLimits())
    free = await AccountGuard.start(ledger, "free", "s", 1)
    await reserve(free, P.SEARCH, search_fee_micros=14)


@pytest.mark.asyncio
async def test_exploration_leaves_time_for_an_answer_and_refreshes_once_at_the_hard_boundary():
    class CountingStore(InMemoryBudgetLedger):
        reads = 0

        async def extend_lease(self, *args, **kwargs):
            self.reads += 1
            return await super().extend_lease(*args, **kwargs)

    now = 100
    store = CountingStore()
    await store.open_root("r", "quick", BudgetLimits(hard_wall_seconds=200, exploration_seconds=180))
    guard = await AccountGuard.start(store, "r", "s", 1, clock=lambda: now, reasoning_timeout=20)
    assert guard.finalize_at() == 250
    now = 249
    await reserve(guard)
    assert store.reads == 0
    now = 250
    with pytest.raises(BudgetExhausted) as exc:
        await reserve(guard)
    assert exc.value.soft
    await reserve(guard, P.REVIEW)
    now = 300
    before = store.reads
    with pytest.raises(BudgetExhausted) as exc:
        await reserve(guard, P.ANSWER)
    assert exc.value.meter is M.WALL_SECONDS and not exc.value.soft
    assert store.reads == before + 1


@pytest.mark.asyncio
async def test_an_active_limit_is_bounded_by_the_operator_and_moves_only_after_confirmation():
    class Refreshed(InMemoryBudgetLedger):
        async def extend_lease(self, lease, required):
            account = await super().extend_lease(lease, required)
            return account.model_copy(update={"hard_deadline_at": 14400})

    store = Refreshed()
    now = 0
    await store.open_root("r", "standard", BudgetLimits(limits={M.WALL_SECONDS: 7200}, hard_wall_seconds=14400))
    guard = await AccountGuard.start(store, "r", "s", 1, clock=lambda: now)
    assert guard.finalize_at() == 7170
    now = 7200
    await reserve(guard, P.ANSWER)
    assert guard.finalize_at() == 14370
    now = 14400
    with pytest.raises(BudgetExhausted):
        await reserve(guard, P.ANSWER)
    short = InMemoryBudgetLedger()
    await short.open_root("r", "standard", BudgetLimits(limits={M.WALL_SECONDS: 7200}, hard_wall_seconds=600))
    other = await AccountGuard.start(short, "r", "s", 1, clock=lambda: 0)
    assert other.finalize_at() == 570


@pytest.mark.asyncio
async def test_a_known_search_price_cannot_be_bypassed_by_omitting_the_charge_bounds():
    store = InMemoryBudgetLedger()
    await store.open_root("r", "standard", BudgetLimits(limits={M.COST_MICROS: 10}))
    guard = await AccountGuard.start(store, "r", "s", 1, price_fn=lambda _: 25)
    with pytest.raises(BudgetExhausted):
        await reserve(guard, P.SEARCH)
    assert guard.headroom(M.COST_MICROS) == 10


@pytest.mark.asyncio
async def test_an_expired_call_cannot_grow_the_grant_while_rechecking_time():
    now = 0
    store = InMemoryBudgetLedger()
    await store.open_root("r", "quick", BudgetLimits(total_tokens=100, hard_wall_seconds=600))
    guard = await AccountGuard.start(store, "r", "s", 1, clock=lambda: now)
    before = guard.lease
    now = 600
    with pytest.raises(BudgetExhausted):
        await guard.reserve_call(
            purpose=P.ANSWER, provider="p", model="m", est_input_tokens=80, max_output_tokens=10,
        )
    assert (await store.snapshot("r")).lease == before
