"""The published ladder owns the work limits, including the final answer."""

import pytest

from inqtrix.agents.presets import TIER_PRESETS
from inqtrix.harness.contracts.budget import BudgetMeter as M
from inqtrix.harness.contracts.tiers import TierId
from inqtrix.harness import resolve_preset


@pytest.mark.parametrize(("tier", "calls", "tools", "searches", "children", "width", "seconds"), [
    ("direkt", (2, 2, 1), (0, 0), 0, (0, 0, 0), 1, None),
    ("schnell", (12, 12, 1), (30, 30), 2, (0, 0, 0), 4, 90),
    ("standard", (30, 60, 1), (30, 60), 12, (1, 1, 1), 4, 300),
    ("gruendlich", (90, 120, 5), (30, 60), 40, (3, 3, 1), 6, 900),
    ("tief", (150, 300, 9), (60, 120), 120, (6, 3, 2), 8, 1800),
    ("ultra", (300, 600, 13), (120, 240), 300, (12, 4, 2), 8, 2700),
])
def test_one_budget_per_tier(tier, calls, tools, searches, children, width, seconds):
    assert list(TIER_PRESETS) == list(TierId)
    preset = TIER_PRESETS[TierId(tier)]
    assert preset.tier == tier
    budget = resolve_preset(preset)
    assert (budget.limits[M.MODEL_CALLS], budget.ceilings[M.MODEL_CALLS], budget.reserve[M.MODEL_CALLS]) == calls
    assert (budget.limits[M.TOOL_CALLS], budget.ceilings[M.TOOL_CALLS]) == tools
    assert budget.limits[M.SEARCHES] == searches
    assert (budget.limits[M.CHILDREN], budget.children_parallel, budget.delegation_depth) == children
    assert preset.max_concurrency == width
    assert budget.exploration_seconds == seconds
    assert budget.total_tokens is None and M.COST_MICROS not in budget.limits
    assert 0 < budget.reserve[M.MODEL_CALLS] < budget.limits[M.MODEL_CALLS]
    with pytest.raises(TypeError):
        budget.limits[M.MODEL_CALLS] = 100


def test_a_checkpoint_can_lower_the_initial_allowance_only():
    preset = TIER_PRESETS[TierId.STANDARD]
    early = resolve_preset(preset, checkpoint=(M.MODEL_CALLS, 10))
    late = resolve_preset(preset, checkpoint=(M.MODEL_CALLS, 80))
    assert early.limits[M.MODEL_CALLS] == 10
    assert late.limits[M.MODEL_CALLS] == 30
    assert early.ceilings[M.MODEL_CALLS] == late.ceilings[M.MODEL_CALLS] == 60
    assert resolve_preset(preset).limits[M.MODEL_CALLS] == 30


def test_unpriced_work_does_not_acquire_a_cost_limit_from_a_checkpoint():
    preset = TIER_PRESETS[TierId.STANDARD]
    point = (M.COST_MICROS, 200)
    unknown = resolve_preset(preset, checkpoint=point, price_known=False)
    assert M.COST_MICROS not in unknown.limits
    priced = resolve_preset(preset, checkpoint=point, price_known=True, cost_cap=10_000)
    assert priced.limits[M.COST_MICROS] == 200
    assert priced.ceilings[M.COST_MICROS] == 10_000
    hard = resolve_preset(preset, checkpoint=point, price_known=False, cost_cap=10_000)
    assert hard.limits[M.COST_MICROS] == 1_500


def test_only_the_money_limit_is_scaled_before_personal_admission():
    preset = TIER_PRESETS[TierId.GRUENDLICH]
    limited = resolve_preset(preset, token_cap=10_000, cost_cap=10_000, remaining_tokens=850)
    assert limited.total_tokens == 850
    assert limited.run_token_ceiling == 10_000
    assert limited.limits[M.COST_MICROS] == 3_000
    assert limited.ceilings[M.COST_MICROS] == 10_000
    assert resolve_preset(preset, remaining_tokens=0).total_tokens == 0
    assert resolve_preset(preset, token_cap=0, cost_cap=0).total_tokens is None
    assert resolve_preset(preset, token_cap=1, cost_cap=1).limits[M.COST_MICROS] == 1


def test_knowing_the_main_price_cannot_turn_a_personal_point_into_a_hard_cap():
    preset = TIER_PRESETS[TierId.GRUENDLICH]
    account = resolve_preset(preset, checkpoint=(M.COST_MICROS, 2_000_000), price_known=True)
    assert M.COST_MICROS not in account.limits
    assert M.COST_MICROS not in account.ceilings
    limited = resolve_preset(preset, cost_cap=10_000_000, checkpoint=(M.COST_MICROS, 2_000_000), price_known=True)
    assert limited.limits[M.COST_MICROS] == 2_000_000
    assert limited.ceilings[M.COST_MICROS] == 10_000_000
    assert resolve_preset(preset, cost_cap=10_000_000).limits[M.COST_MICROS] == 3_000_000


def test_every_published_preset_field_has_an_execution_reader():
    from inqtrix.harness.contracts.tiers import InteractionRules, QualityTarget, TierPreset, WorkPlan

    # Every additional field needs a consumer and corresponding behavioural coverage.
    readers = {
        TierPreset: {
            "tier", "execution",  # admission and availability
            "limits", "spend_share",  # root allocation
            "max_concurrency",  # graph stream
            "quality", "interaction",  # review, evidence advice and question rounds
            "default_effort", "response_form",  # main route and output instruction
        },
        WorkPlan: {"profile", "operation_caps"},  # child submission and pre-approval accounting
        QualityTarget: {"verify", "role_review", "sufficiency_min_tool_calls"},
        InteractionRules: {"clarification_rounds"},
    }
    for model, covered in readers.items():
        assert set(model.model_fields) == covered, model.__name__
