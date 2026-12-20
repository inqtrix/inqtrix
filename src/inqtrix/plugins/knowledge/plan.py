"""Profiles and search limits for one agent assignment."""

from inqtrix.harness.contracts.tiers import TierId, WorkPlan


_PLANS = {
    TierId.DIREKT: WorkPlan(profile="schnell", operation_caps={"knowledge.search": 0}),
    TierId.SCHNELL: WorkPlan(profile="schnell", operation_caps={"knowledge.search": 1}),
    TierId.STANDARD: WorkPlan(profile="standard", operation_caps={"knowledge.search": 3}),
    TierId.GRUENDLICH: WorkPlan(profile="standard"),
    TierId.TIEF: WorkPlan(profile="gruendlich"),
    TierId.ULTRA: WorkPlan(profile="tief"),
}


def resolve_plan(tier: TierId) -> WorkPlan:
    return _PLANS[tier]
