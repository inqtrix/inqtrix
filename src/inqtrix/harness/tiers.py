"""Resolve an immutable tier budget before opening the root account."""

from decimal import Decimal
from typing import Literal

from inqtrix.harness.contracts.budget import BudgetLimits, BudgetMeter
from inqtrix.harness.contracts.tiers import TierPreset


def resolve_preset(
    preset: TierPreset, *, token_cap: int = 0, cost_cap: int = 0, remaining_tokens: int | None = None,
    checkpoint: tuple[Literal[BudgetMeter.MODEL_CALLS, BudgetMeter.TOOL_CALLS, BudgetMeter.COST_MICROS], int] | None = None,
    price_known: bool = False,
) -> BudgetLimits:
    """Apply the tier share to cost. The whole task shares one token ceiling."""
    budget = preset.limits
    limits = dict(budget.limits)
    ceilings = dict(budget.ceilings)
    if cost_cap:
        limits[BudgetMeter.COST_MICROS] = max(1, int(Decimal(str(preset.spend_share)) * cost_cap))
        ceilings[BudgetMeter.COST_MICROS] = cost_cap
    if checkpoint is not None:
        meter, point = checkpoint
        if point <= 0:
            raise ValueError("A budget checkpoint must be positive.")
        current = limits.get(meter)
        if current is not None and (meter != BudgetMeter.COST_MICROS or price_known):
            limits[meter] = min(current, point)
    public = token_cap or None
    total = public
    if remaining_tokens is not None:
        total = remaining_tokens if public is None else min(public, remaining_tokens)
    return BudgetLimits.model_validate({
        **dict(budget), "limits": limits, "ceilings": ceilings,
        "total_tokens": total, "run_token_ceiling": public,
    })
