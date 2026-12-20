"""Profiles and search limits for one agent assignment."""

from inqtrix.harness.contracts.tiers import TierId, WorkPlan


_PLANS = {
    TierId.DIREKT: WorkPlan(profile=None, operation_caps={"web.search.instant": 0}),
    TierId.SCHNELL: WorkPlan(profile=None, operation_caps={"web.search.instant": 1}),
    TierId.STANDARD: WorkPlan(profile="schnell", operation_caps={"web.search.instant": 3}),
    TierId.GRUENDLICH: WorkPlan(profile="compact"),
    TierId.TIEF: WorkPlan(profile="deep"),
    TierId.ULTRA: WorkPlan(profile="deep"),
}


def resolve_plan(tier: TierId) -> WorkPlan:
    return _PLANS[tier]
