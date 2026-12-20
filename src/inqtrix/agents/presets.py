"""Agent work limits. Permissions and model selection are independent of this ladder."""

from inqtrix.harness import PluginRegistry, resolve_preset
from inqtrix.harness.contracts.budget import BudgetLimits, BudgetMeter
from inqtrix.harness.contracts.tiers import InteractionRules, QualityTarget, TierId, TierPreset


def _budget(
    *, models: tuple[int, int], reserve: int, tools: tuple[int, int], searches: int,
    children: int, parallel: int, depth: int, exploration: int | None,
) -> BudgetLimits:
    return BudgetLimits(
        limits={
            BudgetMeter.MODEL_CALLS: models[0], BudgetMeter.TOOL_CALLS: tools[0],
            BudgetMeter.SEARCHES: searches, BudgetMeter.CHILDREN: children,
        },
        ceilings={BudgetMeter.MODEL_CALLS: models[1], BudgetMeter.TOOL_CALLS: tools[1]},
        reserve={BudgetMeter.MODEL_CALLS: reserve},
        children_parallel=parallel, delegation_depth=depth, exploration_seconds=exploration,
    )


TIER_PRESETS = {preset.tier: preset for preset in (
    TierPreset(
        tier=TierId.DIREKT, execution="direct",
        limits=_budget(models=(2, 2), reserve=1, tools=(0, 0), searches=0,
                       children=0, parallel=0, depth=0, exploration=None),
        max_concurrency=1, spend_share=0.02,
        quality=QualityTarget(verify="labels", role_review=False, sufficiency_min_tool_calls=None),
        interaction=InteractionRules(clarification_rounds=0), default_effort=None, response_form="chat",
    ),
    TierPreset(
        tier=TierId.SCHNELL, execution="kernel",
        limits=_budget(models=(12, 12), reserve=1, tools=(30, 30), searches=2,
                       children=0, parallel=0, depth=0, exploration=90),
        max_concurrency=4, spend_share=0.05,
        quality=QualityTarget(verify="labels", role_review=False, sufficiency_min_tool_calls=None),
        interaction=InteractionRules(clarification_rounds=0), default_effort="low", response_form="chat",
    ),
    TierPreset(
        tier=TierId.STANDARD, execution="kernel",
        limits=_budget(models=(30, 60), reserve=1, tools=(30, 60), searches=12,
                       children=1, parallel=1, depth=1, exploration=300),
        max_concurrency=4, spend_share=0.15,
        quality=QualityTarget(verify="labels", role_review=False, sufficiency_min_tool_calls=3),
        interaction=InteractionRules(clarification_rounds=1), default_effort="medium", response_form="auto",
    ),
    TierPreset(
        tier=TierId.GRUENDLICH, execution="kernel",
        limits=_budget(models=(90, 120), reserve=5, tools=(30, 60), searches=40,
                       children=3, parallel=3, depth=1, exploration=900),
        max_concurrency=6, spend_share=0.30,
        quality=QualityTarget(verify="standard", role_review=False, sufficiency_min_tool_calls=3),
        interaction=InteractionRules(clarification_rounds=1), default_effort="medium", response_form="auto",
    ),
    TierPreset(
        tier=TierId.TIEF, execution="kernel",
        limits=_budget(models=(150, 300), reserve=9, tools=(60, 120), searches=120,
                       children=6, parallel=3, depth=2, exploration=1800),
        max_concurrency=8, spend_share=0.60,
        quality=QualityTarget(verify="escalating", role_review=False, sufficiency_min_tool_calls=5),
        interaction=InteractionRules(clarification_rounds=2), default_effort="high", response_form="canvas",
    ),
    TierPreset(
        tier=TierId.ULTRA, execution="kernel",
        limits=_budget(models=(300, 600), reserve=13, tools=(120, 240), searches=300,
                       children=12, parallel=4, depth=2, exploration=2700),
        max_concurrency=8, spend_share=1,
        quality=QualityTarget(verify="escalating", role_review=True, sufficiency_min_tool_calls=5),
        interaction=InteractionRules(clarification_rounds=2), default_effort="high", response_form="canvas",
    ),
)}


def blocked_kernel_tools(preset: TierPreset) -> frozenset[str]:
    """Remove operations that would require unavailable rounds or children."""
    blocked: set[str] = set()
    if not preset.interaction.clarification_rounds:
        blocked.add("ask_user")
    if not preset.limits.limits[BudgetMeter.CHILDREN]:
        blocked.update(("run_web_research", "delegate_batch", "analyze_document"))
    return frozenset(blocked)


def review_required(level: str) -> bool:
    """Whether a run at this report-quality level owes a review pass.

    The one place that spells out what ``labels`` means, so the published
    ``verify`` level stays the enforced one.
    """
    return level != "labels"


def main_effort(tier: str, requested: str) -> str:
    """Resolve the main turn at admission and execution without changing the route of helpers."""
    return requested or TIER_PRESETS[TierId(tier)].default_effort or ""


def tier_unavailable_reason(tier: TierId, maximum: TierId) -> str | None:
    """Admission and the menu must agree, including features that are not enabled yet."""
    preset = TIER_PRESETS[tier]
    if preset.execution == "direct":
        return "direct_session_unavailable"
    if preset.quality.role_review:
        return "ultra_unavailable"
    ladder = list(TierId)
    if ladder.index(tier) > ladder.index(maximum):
        return "operator_disabled"
    return None


def has_higher_tier(tier: TierId, maximum: TierId) -> bool:
    ladder = list(TierId)
    return any(tier_unavailable_reason(value, maximum) is None for value in ladder[ladder.index(tier) + 1:])


def tiers_manifest(
    catalog: PluginRegistry, *, maximum: TierId, token_cap: int, cost_cap: int,
) -> list[dict[str, object]]:
    """Publish the same plans and public allowances used at dispatch."""
    entries = []
    for tier, preset in TIER_PRESETS.items():
        reason = tier_unavailable_reason(tier, maximum)
        budget = resolve_preset(preset, token_cap=token_cap, cost_cap=cost_cap)
        entries.append({
            "id": tier, "available": reason is None, "reason_code": reason,
            "default_effort": preset.default_effort,
            "clarification_rounds": preset.interaction.clarification_rounds,
            "response_form": preset.response_form,
            "verify": preset.quality.verify,
            "limits": budget.model_dump(mode="json", exclude_none=True, exclude={"total_tokens"}),
            "plans": {name: plan.model_dump(mode="json") for name, plan in catalog.plans_for(tier).items()},
        })
    return entries
