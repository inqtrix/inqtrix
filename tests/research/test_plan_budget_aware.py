"""Research plans the work that fits, before sending any of its searches."""

import json
from functools import partial

import pytest

from inqtrix import aio
from inqtrix.harness import AccountGuard, InMemoryBudgetLedger
from inqtrix.harness.contracts.budget import BudgetLimits, BudgetMeter, BudgetPurpose, bind_budget_guard
from inqtrix.nodes import plan, search
from inqtrix.providers.base import ProviderContext
from inqtrix.result import ResearchResult
from inqtrix.settings import AgentSettings
from inqtrix.state import initial_state
from inqtrix.strategies import create_default_strategies
from tests.test_orchestration import _RecordingLLMStub, _SearchStub


async def _next_round(*, remaining_models=None, searches=8, elapsed=False):
    settings = AgentSettings(report_profile="compact", testing_mode=True)
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "standard", BudgetLimits(
        limits={BudgetMeter.SEARCHES: searches, BudgetMeter.MODEL_CALLS: remaining_models},
        exploration_seconds=1 if elapsed else None,
    ))
    now = 1
    guard = await AccountGuard.start(ledger, "r", "s", 1, clock=lambda: now)
    for _ in range(6):
        ticket = await guard.reserve_call(
            purpose=BudgetPurpose.SEARCH, provider="local", model="test", est_input_tokens=0, max_output_tokens=0,
        )
        guard.settle_call(ticket, input_tokens=0, output_tokens=0, sent=True)
    now += 1
    events = []
    state = initial_state("Welche Änderungen gab es?", max_total_seconds=30,
                          run_event_sink=lambda name, row: events.append((name, row)))
    state.update(round=1, queries=[f"prior {i}" for i in range(6)], search_offset=6)
    model = _RecordingLLMStub(json.dumps([f"query {i}" for i in range(6)]))
    providers = ProviderContext(llm=model, search=_SearchStub())
    with bind_budget_guard(guard, subject=None):
        await aio.run_legacy_segment(partial(
            plan, state, providers=providers, strategies=create_default_strategies(settings), settings=settings,
        ))
        if not state["done"]:
            await aio.run_legacy_segment(partial(
                search, state, providers=providers, strategies=create_default_strategies(settings), settings=settings,
            ))
    return state, model.recorded_prompts, events


@pytest.mark.asyncio
async def test_second_round_only_plans_the_two_remaining_searches():
    state, prompts, _ = await _next_round()
    assert len(prompts) == 1
    assert len(state["queries"][6:]) == 2
    assert not state["done"]
    assert state["search_offset"] == 8
    executed = state["iteration_logs"][-1]
    assert executed["node"] == "search"
    assert executed["queries_executed"] == executed["target_query_count"] == 2


@pytest.mark.asyncio
async def test_planning_and_evaluation_leave_room_for_every_answer_section():
    sections = len(AgentSettings(report_profile="compact").report_tuning.answer_sections)
    state, _, _ = await _next_round(remaining_models=sections + 3)
    assert len(state["queries"][6:]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("limits", "reason"), [({"searches": 6}, "budget"), ({"elapsed": True}, "deadline")])
async def test_the_answer_path_keeps_the_stop_reason_in_progress_and_export(limits, reason):
    state, prompts, events = await _next_round(**limits)
    assert not prompts
    assert state["done"] and state["_stop_reason"] == reason
    assert events[-1][1]["snapshot"]["stop_reason"] == reason
    payload = ResearchResult.from_raw({"result_state": state, "answer": "Fertig."}).to_export_payload()
    assert payload["stop_reason"] == reason


@pytest.mark.asyncio
@pytest.mark.parametrize("tier,profile", [("gruendlich", "compact"), ("tief", "deep")])
async def test_every_parallel_web_assignment_can_open_its_first_search(tier, profile):
    from inqtrix.agents.presets import TIER_PRESETS
    from inqtrix.harness.budget import lease_segment, open_child
    from inqtrix.harness.contracts.budget import RootBudget
    from inqtrix.harness.contracts.tiers import TierId
    from inqtrix.nodes import _round_budget, _target_query_count_for_round
    from inqtrix.plugins.web_research.plan import resolve_plan

    selected = resolve_plan(TierId(tier)).profile
    assert selected == profile
    settings = AgentSettings(report_profile=selected)
    root = RootBudget(tier=tier, limits=TIER_PRESETS[tier].limits).account("r")
    accounts = {"r": lease_segment(root, "first", 1, now=1)}
    for index in range(3):
        child = str(index)
        accounts.update(open_child(accounts, "r", child, batch_size=3))
        guard = await AccountGuard.start(InMemoryBudgetLedger(accounts), child, child, 1, clock=lambda: 2)
        # Classification precedes planning for every independent search.
        call = await guard.reserve_call(
            purpose=BudgetPurpose.AGENT_TURN, provider="local", model="test", est_input_tokens=1, max_output_tokens=1,
        )
        guard.settle_call(call, input_tokens=1, output_tokens=1, sent=True)
        width, reason = await _round_budget(guard, _target_query_count_for_round(0, settings), settings)
        assert not reason and width > 0
