"""An attempt's receipt is the source for both budgets and quota projection."""

import uuid
from functools import partial

import pytest

from inqtrix.harness.budget import AccountGuard, InMemoryBudgetLedger
from inqtrix.harness.contracts.budget import (
    BudgetLimits, BudgetMeter as M, BudgetPurpose as P, SegmentSettlement, UsageStatus,
)
from inqtrix.harness.contracts.errors import BudgetExhausted
from inqtrix.quota.memory import MemoryQuotaStore
from inqtrix.quota.models import QuotaAdjustmentConflict, QuotaDimension, QuotaSubject


@pytest.mark.asyncio
async def test_quota_replay_and_new_work_on_the_same_segment():
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "quick", BudgetLimits(total_tokens=200))
    quota = MemoryQuotaStore()
    user = uuid.uuid4()
    ledger = ledger.for_segment(partial(quota.charge_segment, QuotaSubject("default", user)))

    async def project(result, amount):
        return await quota.add_usage_once(
            tenant_id="default", subject_user_id=user, dimension=QuotaDimension.LLM_TOKENS,
            period_start=0, amount=amount, adjustment_id=result.billing_id("llm"),
        )

    for attempt, amount, total in [(1, 17, 17), (2, 18, 35), (3, 18, 53)]:
        guard = await AccountGuard.start(ledger, "r", "s", attempt, clock=lambda: 0)
        ticket = await guard.reserve_call(
            purpose=P.AGENT_TURN, provider="local", model="test", est_input_tokens=10, max_output_tokens=10,
        )
        guard.settle_call(ticket, input_tokens=10, output_tokens=amount - 10, sent=True)
        result = await guard.fold()
        assert result.billing_id("llm") == f"run:r:s:{attempt}:llm"
        assert result.billing_id("embedding") == f"run:r:s:{attempt}:embedding"
        assert result.known[M.INPUT_TOKENS] + result.known[M.OUTPUT_TOKENS] == amount
        assert (await ledger.snapshot("r")).last_settlement == result
        usage = await quota.read_usage(
            tenant_id="default", subject_user_ids=[user], dimensions=[QuotaDimension.LLM_TOKENS], now=0,
        )
        assert usage[user][QuotaDimension.LLM_TOKENS] == total
        restored = SegmentSettlement.model_validate_json(result.model_dump_json())
        assert await project(restored, amount) == total
        assert await project(restored, amount) == total
        with pytest.raises(QuotaAdjustmentConflict):
            await project(restored, amount + 1)
        assert await guard.fold() == result
        with pytest.raises(ValueError, match="settlement"):
            await ledger.fold_segment(guard.lease, [], now=0)
    assert (await ledger.snapshot("r")).committed[M.INPUT_TOKENS] == 30


@pytest.mark.asyncio
async def test_rejection_before_acceptance_and_error_after_acceptance():
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "quick", BudgetLimits(limits={M.SEARCHES: 2}))
    guard = await AccountGuard.start(ledger, "r", "s", 1)
    async def search():
        return await guard.reserve_call(
            purpose=P.SEARCH, provider="search", model=None, est_input_tokens=10, max_output_tokens=12,
        )

    for _ in range(3):
        refusal = guard.settle_call(await search(), sent=False, input_tokens=None, output_tokens=None)
        assert refusal.status is UsageStatus.RELEASED and not refusal.charged
    assert guard.headroom(M.SEARCHES) == 2
    measured = guard.settle_call(await search(), sent=False, input_tokens=7, output_tokens=0)
    assert measured.status is UsageStatus.KNOWN and measured.charged[M.SEARCHES] == 1
    started = await search()
    lost = guard.settle_call(started, sent=True, input_tokens=None, output_tokens=None)
    assert lost.status is UsageStatus.UNKNOWN and lost.charged == started.amounts
    with pytest.raises(BudgetExhausted) as exc:
        await search()
    assert exc.value.meter is M.SEARCHES
    result = await guard.fold()
    assert result.known[M.INPUT_TOKENS] == 7
    assert result.unknown_charge[M.INPUT_TOKENS] == 10
    assert (await ledger.snapshot("r")).unknown_calls == 1


@pytest.mark.parametrize(("calls", "cost", "tokens", "blocking"), [
    (4, 100, 15, M.INPUT_TOKENS),
    (4, 15, 100, M.COST_MICROS),
    (1, 100, 100, M.MODEL_CALLS),
    (1, 15, 15, M.MODEL_CALLS),
    (4, 100, 100, None),
])
@pytest.mark.asyncio
async def test_a_small_segment_lease_does_not_mask_the_limit_blocking_the_answer(calls, cost, tokens, blocking):
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "standard", BudgetLimits(
        limits={M.MODEL_CALLS: calls, M.COST_MICROS: cost}, total_tokens=tokens,
    ))
    guard = await AccountGuard.start(ledger, "r", "s", 1, price_fn=lambda u: u.prompt_tokens + u.output_tokens)
    params = dict(purpose=P.ANSWER, provider="p", model="m", est_input_tokens=6, max_output_tokens=4)
    first = await guard.reserve_call(**params)
    guard.settle_call(first, sent=True, input_tokens=6, output_tokens=4)
    assert guard.lease.amounts[M.MODEL_CALLS] == 1
    if blocking is None:
        second = await guard.reserve_call(**params)
        guard.settle_call(second, sent=True, input_tokens=6, output_tokens=4)
    else:
        with pytest.raises(BudgetExhausted) as exc:
            await guard.reserve_call(**params)
        assert exc.value.public_error()["meter"] == blocking.value
        assert (exc.value.limit, exc.value.used) == ((1, 2) if blocking is M.MODEL_CALLS else (15, 20))
        assert not exc.value.soft
    result = await guard.fold()
    assert result.known[M.MODEL_CALLS] == (2 if blocking is None else 1)


@pytest.mark.asyncio
async def test_cache_reads_cost_money_but_do_not_spend_the_token_allowance():
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "quick", BudgetLimits(total_tokens=100, limits={M.COST_MICROS: 500}))
    guard = await AccountGuard.start(ledger, "r", "s", 1, price_fn=lambda usage: (
        (usage.prompt_tokens - usage.cache_read_tokens) * 2 + usage.cache_read_tokens + 3 * usage.output_tokens
    ))
    ticket = await guard.reserve_call(
        purpose=P.ANSWER, provider="p", model="m", est_input_tokens=50, max_output_tokens=10,
    )
    assert ticket.amounts[M.COST_MICROS] == 130
    receipt = guard.settle_call(ticket, sent=True, input_tokens=40, cache_read_tokens=30, output_tokens=5)
    assert receipt.actual == {M.MODEL_CALLS: 1, M.INPUT_TOKENS: 10, M.OUTPUT_TOKENS: 5, M.COST_MICROS: 65}
    assert receipt.cache_read_tokens == 30
    assert guard.headroom(M.INPUT_TOKENS) == 85
    with pytest.raises(ValueError):
        guard.settle_call(ticket, sent=True, input_tokens=40, output_tokens=5)
    with pytest.raises(TypeError):
        receipt.charged[M.INPUT_TOKENS] = 900


@pytest.mark.parametrize(("limits", "meter"), [
    (BudgetLimits(limits={M.INPUT_TOKENS: 40}), M.INPUT_TOKENS),
    (BudgetLimits(total_tokens=60), M.INPUT_TOKENS),
    (BudgetLimits(limits={M.COST_MICROS: 60}), M.COST_MICROS),
])
@pytest.mark.asyncio
async def test_input_estimates_yield_to_measured_spend_and_outstanding_reservations(limits, meter):
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "quick", limits)
    guard = await AccountGuard.start(ledger, "r", "s", 1, price_fn=lambda u: u.prompt_tokens + u.output_tokens)
    params = dict(provider="p", model="m", est_input_tokens=5, max_output_tokens=5)
    item = await guard.reserve_call(purpose=P.AGENT_TURN, **params)
    pending = await guard.reserve_call(purpose=P.AGENT_TURN, **params)
    receipt = guard.settle_call(item, sent=True, input_tokens=20, output_tokens=2)
    assert receipt.over_reservation and receipt.charged[M.INPUT_TOKENS] == 20
    assert receipt.charged[M.COST_MICROS] == 22
    # The answer fits exactly, including the outstanding call. It needs a larger lease.
    async def answer(tokens):
        return await guard.reserve_call(
            purpose=P.ANSWER, provider="p", model="m", est_input_tokens=tokens, max_output_tokens=13,
        )

    with pytest.raises(BudgetExhausted) as exc:
        await answer(16)
    assert exc.value.meter is meter
    ticket = await answer(15)
    guard.settle_call(pending, sent=True, input_tokens=None, output_tokens=None)
    guard.settle_call(ticket, sent=True, input_tokens=15, output_tokens=13)
    with pytest.raises(BudgetExhausted):
        await answer(1)
    result = await guard.fold()
    assert result.known[M.INPUT_TOKENS] == 35 and result.known[M.COST_MICROS] == 50
    assert result.unknown_charge == pending.amounts


@pytest.mark.parametrize(("purpose", "limits", "meter"), [
    (P.SEARCH, BudgetLimits(total_tokens=100), M.OUTPUT_TOKENS),
    (P.AGENT_TURN, BudgetLimits(total_tokens=100), M.OUTPUT_TOKENS),
    (P.AGENT_TURN, BudgetLimits(limits={M.COST_MICROS: 100}), M.COST_MICROS),
    (P.SEARCH, BudgetLimits(limits={M.COST_MICROS: 100}), M.COST_MICROS),
])
@pytest.mark.asyncio
async def test_a_broken_output_or_search_ceiling_still_stops_the_next_attempt(purpose, limits, meter):
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "quick", limits)
    guard = await AccountGuard.start(ledger, "r", "s", 1, price_fn=lambda u: u.prompt_tokens + u.output_tokens)
    item = await guard.reserve_call(
        purpose=purpose, provider="p", model="m", est_input_tokens=5, max_output_tokens=5,
        max_model_cost_micros=10 if purpose is P.SEARCH else None,
    )
    receipt = guard.settle_call(item, sent=True, input_tokens=6, output_tokens=6)
    assert receipt.over_reservation and guard.headroom(meter) > 10
    with pytest.raises(BudgetExhausted) as exc:
        await guard.reserve_call(
            purpose=P.ANSWER, provider="p", model="m", est_input_tokens=5, max_output_tokens=5,
        )
    assert exc.value.meter is meter and not exc.value.soft


@pytest.mark.asyncio
async def test_missing_usage_is_not_a_zero_cost_search():
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "quick", BudgetLimits(limits={M.COST_MICROS: 1000}))
    guard = await AccountGuard.start(ledger, "r", "s", 1, price_fn=lambda usage: usage.prompt_tokens)
    params = dict(purpose=P.SEARCH, provider="p", model="m", est_input_tokens=2, max_output_tokens=5,
                  search_fee_micros=20, max_search_calls=3, max_model_cost_micros=40)
    for count, charged in [(0, 3), (2, 43), (None, 63)]:
        ticket = await guard.reserve_call(**params)
        assert ticket.amounts[M.COST_MICROS] == 100
        receipt = guard.settle_call(ticket, sent=True, input_tokens=3, output_tokens=2, search_tool_calls=count)
        assert receipt.charged[M.COST_MICROS] == charged
        assert receipt.search_tool_calls == count
        assert receipt.charged[M.SEARCHES] == 1
    result = await guard.fold()
    assert result.known[M.COST_MICROS] == 49
    assert result.unknown_charge[M.COST_MICROS] == 60
    assert not (await ledger.snapshot("r")).cost_known


@pytest.mark.asyncio
async def test_partial_measurements_and_unpriced_work_are_not_reported_as_free():
    store = InMemoryBudgetLedger()
    await store.open_root("r", "standard", BudgetLimits())
    guard = await AccountGuard.start(store, "r", "s", 1)
    item = await guard.reserve_call(
        purpose=P.AGENT_TURN, provider="p", model="m", est_input_tokens=8, max_output_tokens=10,
    )
    receipt = guard.settle_call(item, sent=True, input_tokens=7, output_tokens=None)
    assert receipt.status is UsageStatus.UNKNOWN
    assert receipt.actual == {M.MODEL_CALLS: 1, M.INPUT_TOKENS: 7}
    for purpose in (P.EMBEDDING, P.RERANK):
        item = await guard.reserve_call(
            purpose=purpose, provider="p", model="m", est_input_tokens=9, max_output_tokens=0,
        )
        extra = guard.settle_call(item, sent=True, input_tokens=8, output_tokens=None)
        assert not extra.charged
    result = await guard.fold()
    assert result.embedding_tokens == 8
    assert result.unknown_charge == {M.OUTPUT_TOKENS: 10}
    assert not (await store.snapshot("r")).cost_known


@pytest.mark.asyncio
async def test_cache_writes_are_a_reported_subset_of_billable_input():
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "quick", BudgetLimits(total_tokens=100))
    guard = await AccountGuard.start(ledger, "r", "s", 1)
    for writes in (None, 0, 7):
        ticket = await guard.reserve_call(
            purpose=P.ANSWER, provider="p", model="m", est_input_tokens=12, max_output_tokens=7,
        )
        with pytest.raises(ValueError, match="Cache"):
            guard.settle_call(ticket, sent=True, input_tokens=12, output_tokens=7,
                              cache_read_tokens=2, cache_creation_tokens=11)
        receipt = guard.settle_call(ticket, sent=True, input_tokens=12, output_tokens=7,
                                    cache_read_tokens=2, cache_creation_tokens=writes)
        assert receipt.actual[M.INPUT_TOKENS] == 10
        assert receipt.cache_creation_tokens == writes
    assert (await guard.fold()).known[M.INPUT_TOKENS] == 30


@pytest.mark.asyncio
async def test_hosted_search_spends_its_actual_tokens_without_blocking_a_funded_answer():
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "quick", BudgetLimits(total_tokens=100))
    guard = await AccountGuard.start(ledger, "r", "s", 1)
    item = await guard.reserve_call(
        purpose=P.SEARCH, provider="hosted", model="agent", est_input_tokens=4, max_output_tokens=0,
    )
    receipt = guard.settle_call(item, sent=True, input_tokens=49, output_tokens=11, cache_read_tokens=9)
    assert receipt.over_reservation and guard.headroom(M.INPUT_TOKENS) == 49
    answer = await guard.reserve_call(
        purpose=P.ANSWER, provider="llm", model="m", est_input_tokens=20, max_output_tokens=29,
    )
    guard.settle_call(answer, sent=True, input_tokens=20, output_tokens=29)
    with pytest.raises(BudgetExhausted):
        await guard.reserve_call(
            purpose=P.SEARCH, provider="hosted", model="agent", est_input_tokens=1, max_output_tokens=0,
        )
    result = await guard.fold()
    assert result.known == {M.INPUT_TOKENS: 60, M.OUTPUT_TOKENS: 40, M.MODEL_CALLS: 1, M.SEARCHES: 1}


@pytest.mark.asyncio
async def test_concurrent_searches_finish_and_count_in_full_even_past_the_allowance():
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "quick", BudgetLimits(total_tokens=100))
    guard = await AccountGuard.start(ledger, "r", "s", 1)
    params = dict(purpose=P.SEARCH, provider="hosted", model="agent", est_input_tokens=5, max_output_tokens=0)
    first, second = await guard.reserve_call(**params), await guard.reserve_call(**params)
    guard.settle_call(first, sent=True, input_tokens=103, output_tokens=15)
    with pytest.raises(BudgetExhausted):
        await guard.reserve_call(**params)
    guard.settle_call(second, sent=True, input_tokens=31, output_tokens=2)
    result = await guard.fold()
    assert result.known == {M.INPUT_TOKENS: 134, M.OUTPUT_TOKENS: 17, M.SEARCHES: 2}
    resumed = await AccountGuard.start(ledger, "r", "next", 2)
    with pytest.raises(BudgetExhausted):
        await resumed.reserve_call(**params)


@pytest.mark.asyncio
async def test_interrupted_output_preserves_measured_work_and_holds_the_unreported_remainder():
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "quick", BudgetLimits(total_tokens=100, limits={M.COST_MICROS: 500}))
    guard = await AccountGuard.start(ledger, "r", "s", 1, price_fn=lambda u: u.prompt_tokens + 2 * u.output_tokens)
    ticket = await guard.reserve_call(
        purpose=P.ANSWER, provider="p", model="m", est_input_tokens=10, max_output_tokens=20,
    )
    receipt = guard.settle_call(ticket, sent=True, input_tokens=8, output_tokens=3, output_final=False)
    assert receipt.status is UsageStatus.UNKNOWN and not receipt.cost_known
    assert receipt.actual == {M.MODEL_CALLS: 1, M.INPUT_TOKENS: 8, M.OUTPUT_TOKENS: 3, M.COST_MICROS: 14}
    assert receipt.charged[M.COST_MICROS] == 50 and receipt.charged[M.OUTPUT_TOKENS] == 20
    result = await guard.fold()
    assert result.unknown_charge == {M.OUTPUT_TOKENS: 17, M.COST_MICROS: 36}
