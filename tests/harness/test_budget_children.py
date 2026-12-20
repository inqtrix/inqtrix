"""Delegations share one root allowance, including when a parent is parked."""

import pytest

from inqtrix.harness import AccountGuard, BUDGET_TRANSITIONS, InMemoryBudgetLedger
from inqtrix.harness.contracts.budget import (
    BudgetLimits, BudgetMeter as M, BudgetPurpose as P, RootBudget, SettlementStatus,
)
from inqtrix.harness.contracts.errors import BudgetExhausted


def tree():
    limits = BudgetLimits(
        limits={M.MODEL_CALLS: 100, M.COST_MICROS: 500, M.CHILDREN: 6},
        reserve={M.MODEL_CALLS: 5}, total_tokens=200, children_parallel=3, delegation_depth=2,
    )
    return {"r": RootBudget(tier="tief", limits=limits).account("r")}


def submit(accounts, parent, child, width=1):
    accounts.update(BUDGET_TRANSITIONS.open_child(accounts, parent, child, width))


def finish(accounts, child, *terminal):
    accounts.update(BUDGET_TRANSITIONS.end_run(accounts, child, set(terminal).__contains__))


def check_active(accounts, expected):
    leaves = [a for a in accounts.values() if a.parent_run_id and not a.folded and not a.children_carved]
    assert accounts["r"].children_active == len(leaves) == expected


def test_nested_delegation_transfers_one_slot_and_returns_it_only_after_the_last_child():
    accounts = tree()
    for i in range(3):
        submit(accounts, "r", f"p{i}", 3)
        check_active(accounts, i + 1)
    with pytest.raises(BudgetExhausted) as exc:
        submit(accounts, "r", "extra")
    assert exc.value.meter is M.CHILDREN_PARALLEL
    for i in range(3):
        submit(accounts, f"p{i}", f"c{i}")
        check_active(accounts, 3)
        assert accounts[f"c{i}"].depth == 2
    for i in range(3):
        finish(accounts, f"c{i}")
        check_active(accounts, 3 - i)
        finish(accounts, f"p{i}")
        check_active(accounts, 2 - i)
    assert accounts["r"].children_started == 6 and not accounts["r"].children_carved
    with pytest.raises(BudgetExhausted) as exc:
        submit(accounts, "r", "again")
    assert exc.value.meter is M.CHILDREN


def test_siblings_keep_the_parents_slot_until_both_finish_and_depth_is_root_relative():
    accounts = tree()
    submit(accounts, "r", "p")
    submit(accounts, "p", "a", 2)
    submit(accounts, "p", "b", 2)
    check_active(accounts, 2)
    with pytest.raises(BudgetExhausted) as exc:
        submit(accounts, "a", "too-deep")
    assert exc.value.meter is M.DELEGATION_DEPTH
    finish(accounts, "a")
    check_active(accounts, 1)
    assert accounts["p"].children_carved
    finish(accounts, "b")
    check_active(accounts, 1)
    assert not accounts["p"].children_carved


@pytest.mark.asyncio
async def test_a_child_draws_only_free_capacity_and_returns_the_unused_part_once():
    accounts = tree()
    ledger = InMemoryBudgetLedger(accounts)
    parent = await AccountGuard.start(ledger, "r", "s", 1, price_fn=lambda u: u.prompt_tokens)
    submit(accounts, "r", "c", 2)
    child = accounts["c"]
    assert child.limits.limits[M.MODEL_CALLS] == 21  # (100 - 25 leased - 5 reserved) * 0.6 / 2
    assert child.limits.total_tokens == 45 and child.limits.limits[M.COST_MICROS] == 112
    with pytest.raises(BudgetExhausted):
        await parent.reserve_call(
            purpose=P.ANSWER, provider="local", model="m", est_input_tokens=156, max_output_tokens=0,
        )
    worker = await AccountGuard.start(ledger, "c", "cs", 1, price_fn=lambda u: u.prompt_tokens)
    ticket = await worker.reserve_call(
        purpose=P.ANSWER, provider="local", model="m", est_input_tokens=9, max_output_tokens=6,
    )
    worker.settle_call(ticket, input_tokens=9, output_tokens=6, sent=True)
    await worker.fold()
    finish(accounts, "c")
    finish(accounts, "c")
    assert accounts["r"].committed == {M.MODEL_CALLS: 1, M.INPUT_TOKENS: 9, M.OUTPUT_TOKENS: 6, M.COST_MICROS: 9}
    assert accounts["r"].lease == parent.lease
    await parent.fold()
    resumed = await AccountGuard.start(ledger, "r", "next", 2)
    assert resumed.headroom(M.MODEL_CALLS) == 99 and resumed.headroom(M.INPUT_TOKENS) == 185


@pytest.mark.asyncio
async def test_a_cancelled_parent_accounts_for_a_late_grandchild_without_rebooking_its_lease():
    accounts = tree()
    submit(accounts, "r", "p")
    submit(accounts, "p", "c")
    guard = await AccountGuard.start(InMemoryBudgetLedger(accounts), "c", "s", 1)
    finish(accounts, "p")
    check_active(accounts, 1)
    finish(accounts, "c", "p")
    check_active(accounts, 0)
    assert accounts["p"].folded and accounts["c"].folded
    assert accounts["c"].last_settlement.status == SettlementStatus.CHARGED_UNKNOWN
    assert not accounts["r"].children_carved and accounts["r"].unknown_leases == 1
    assert accounts["r"].unallocated_tokens == guard.lease.total_tokens
    assert accounts["r"].committed == guard.lease.amounts
    assert not accounts["r"].cost_known
    with pytest.raises(RuntimeError):
        await guard.fold()


def test_the_confirmed_model_limit_changes_only_its_meter_at_resume():
    root = RootBudget(tier="test", limits=BudgetLimits(
        limits={M.MODEL_CALLS: 10, M.WALL_SECONDS: 100}, ceilings={M.MODEL_CALLS: 20},
        hard_wall_seconds=200,
    )).account("r")
    waiting = BUDGET_TRANSITIONS.human_wait(root, True, 1, None)
    with pytest.raises(ValueError):
        BUDGET_TRANSITIONS.human_wait(waiting, False, 2, (M.MODEL_CALLS, 21))
    extended = BUDGET_TRANSITIONS.human_wait(waiting, False, 2, (M.MODEL_CALLS, 20))
    assert extended.limits.limits == {M.MODEL_CALLS: 20, M.WALL_SECONDS: 100}
    assert extended.human_waits_open == 0


def test_a_token_extension_cannot_raise_a_private_quota_or_the_operator_ceiling():
    def waiting(total):
        root = RootBudget(tier="test", limits=BudgetLimits(
            run_token_ceiling=100, token_extension_ceiling=200, total_tokens=total,
        )).account("r")
        return BUDGET_TRANSITIONS.human_wait(root, True, 1, None)

    with pytest.raises(ValueError):
        BUDGET_TRANSITIONS.human_wait(waiting(70), False, 2, ("tokens", 120))
    with pytest.raises(ValueError):
        BUDGET_TRANSITIONS.human_wait(waiting(100), False, 2, ("tokens", 201))
    extended = BUDGET_TRANSITIONS.human_wait(waiting(100), False, 2, ("tokens", 200))
    assert extended.limits.total_tokens == extended.limits.run_token_ceiling == 200
    assert not extended.human_waits_open
