"""The work of a whole agent run and the recursion bound of one graph have separate units."""

import pytest

from inqtrix.agents.presets import TIER_PRESETS
from inqtrix.services.provider_budget import root_budget
from inqtrix.harness.budget import AccountGuard, InMemoryBudgetLedger
from inqtrix.harness.contracts.budget import BudgetMeter as M, BudgetPurpose as P
from inqtrix.harness.contracts.errors import BudgetExhausted
from inqtrix.settings import AgentPlatformSettings, Settings


def _agent_budget(platform, tier, remaining=0):
    settings = Settings().model_copy(update={"agent_platform": platform})
    agent = settings.agent.model_copy(update={"tier": tier})
    return root_budget("agent_kernel", agent, settings, token_limit=remaining, run_token_ceiling=0)


@pytest.mark.parametrize(("tier", "base", "ceiling", "reserve"), [
    ("schnell", 12, 12, 1), ("standard", 30, 60, 1), ("gruendlich", 90, 120, 5), ("tief", 150, 300, 9),
])
def test_root_calls_are_independent_of_operator_steps(tier, base, ceiling, reserve):
    budget = _agent_budget(AgentPlatformSettings(), tier).limits
    tools, tool_ceiling = TIER_PRESETS[tier].limits.extension_range(M.TOOL_CALLS)
    children, parallel = {12: (0, 0), 30: (1, 1), 90: (3, 3), 150: (6, 3)}[base]
    assert budget.limits == {
        M.MODEL_CALLS: base, M.TOOL_CALLS: tools, M.CHILDREN: children,
        M.SEARCHES: {12: 2, 30: 12, 90: 40, 150: 120}[base], M.WALL_SECONDS: 7200,
    }
    assert budget.children_parallel == parallel
    assert budget.ceilings == {M.MODEL_CALLS: ceiling, M.TOOL_CALLS: tool_ceiling}
    assert budget.reserve == {M.MODEL_CALLS: reserve}


@pytest.mark.parametrize("answer_first", [False, True])
@pytest.mark.parametrize(("tier", "total", "reviews"), [
    ("gruendlich", 90, 4), ("tief", 150, 8),
])
@pytest.mark.asyncio
async def test_file_analysis_preserves_review_and_answer_even_with_graph_steps_left(tier, total, reviews, answer_first):
    ledger = InMemoryBudgetLedger()
    platform = AgentPlatformSettings()
    root = _agent_budget(platform, tier=tier, remaining=3 * total)
    await ledger.open_root("r", root.tier, root.limits)
    guard = await AccountGuard.start(ledger, "r", "s", 1)

    async def spend(purpose):
        ticket = await guard.reserve_call(
            purpose=purpose, provider="local", model="test", est_input_tokens=1, max_output_tokens=1,
        )
        guard.settle_call(ticket, input_tokens=2, output_tokens=1, sent=True)

    for _ in range(4):
        await spend(P.AGENT_TURN)
    for _ in range(total - 4 - reviews - 1):
        await spend(P.EXTRACTION)
    with pytest.raises(BudgetExhausted, match="model_calls") as stop:
        await spend(P.EXTRACTION)
    assert stop.value.soft
    if answer_first:
        await spend(P.ANSWER)
    for _ in range(reviews):
        await spend(P.REVIEW)
    if not answer_first:
        await spend(P.ANSWER)
    with pytest.raises(BudgetExhausted, match="model_calls") as stop:
        await spend(P.ANSWER)
    assert not stop.value.soft
    assert (await guard.fold()).known[M.MODEL_CALLS] == total
