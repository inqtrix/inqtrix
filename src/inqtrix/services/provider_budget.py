"""Bind provider work to the account of the accepted request."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any, TypeVar
from uuid import uuid4

from inqtrix import aio
from inqtrix.agents.presets import TIER_PRESETS
from inqtrix.auth.principal import Principal
from inqtrix.harness import AccountGuard, InMemoryBudgetLedger, resolve_preset
from inqtrix.harness.contracts.budget import (
    BudgetCheckpoint,
    BudgetContextMissing, BudgetLimits, BudgetMeter, BudgetPurpose, RootBudget, bind_budget_guard, bind_budget_purpose,
    BudgetAccount, BudgetView, MeterReading, current_budget_guard, current_budget_purpose, current_budget_report,
    current_capacity_subject,
)
from inqtrix.harness.contracts.events import BUDGET_UPDATED_EVENT
from inqtrix.harness.contracts.tiers import TierId
from inqtrix.settings import AgentSettings, Settings
from inqtrix.usage.models import attempt_price_micros

T = TypeVar("T")


def warn_unpriced_models(providers: Any, stacks: Any) -> None:
    """Warn once per stack about configured routes without a list price."""
    import logging

    from inqtrix.model_cards import resolve_model_card
    from inqtrix.model_routing import describe_node_resolutions

    logger = logging.getLogger(__name__)
    routes = {name: stack.providers for name, stack in (stacks or {}).items()} or {"default": providers}
    for name, stack in routes.items():
        llm = stack.llm
        plans = describe_node_resolutions(getattr(llm, "models", None))
        models = {route["model"] for route in plans.values()}
        models.update(getattr(llm, "selectable_models", None) or ())
        missing = {model for model in models if not model or resolve_model_card(model) is None}
        if missing:
            logger.warning(
                "CONFIG: the cost limit is active and stack %s has no list price for %s. "
                "Model requests with unknown prices will be refused before dispatch.",
                name, ", ".join(sorted(model or "(unresolved)" for model in missing)),
            )


def _cost_limit(settings: Settings | None) -> dict[BudgetMeter, int]:
    amount = settings.agent_platform.max_cost_micros_per_run if settings is not None else 0
    return {BudgetMeter.COST_MICROS: amount} if amount else {}


def chat_budget_limits(mode: str, *, token_limit: int, settings: Settings | None) -> BudgetLimits:
    """Only direct completion is a single answer. Other workflows own their profiles."""
    limits = {}
    reserve = {}
    if mode == "direct_llm":
        direct = TIER_PRESETS[TierId.DIREKT].limits
        limits = {meter: direct.limits[meter] for meter in (BudgetMeter.MODEL_CALLS, BudgetMeter.SEARCHES)}
        reserve = direct.reserve
    limits.update(_cost_limit(settings))
    return BudgetLimits(limits=limits, ceilings=limits, reserve=reserve, total_tokens=token_limit or None)


def initial_wall_seconds(ceiling: int) -> int:
    """The first allowance is at most two hours of active work."""
    return min(2 * 60 * 60, ceiling)


def root_budget(
    mode: str, agent: AgentSettings, settings: Settings, *, token_limit: int, run_token_ceiling: int,
    checkpoint: BudgetCheckpoint | None = None,
) -> RootBudget:
    """Resolve the profile once, before the run can enter a worker queue."""
    ceiling = settings.agent_platform.max_wall_seconds_per_run
    initial = initial_wall_seconds(ceiling)
    if mode == "agent_kernel":
        tier = TierId(agent.tier)
        budget = resolve_preset(
            TIER_PRESETS[tier], token_cap=run_token_ceiling, remaining_tokens=token_limit or None,
            cost_cap=settings.agent_platform.max_cost_micros_per_run,
            checkpoint=(checkpoint.meter, checkpoint.value) if checkpoint else None,
            price_known=bool(checkpoint and checkpoint.meter == BudgetMeter.COST_MICROS),
        )
    else:
        # A new execution would repeat the workflow from the start.
        ceiling = initial
        tier = mode
        budget = chat_budget_limits(mode, token_limit=token_limit, settings=settings)
        budget = budget.model_copy(update={"run_token_ceiling": run_token_ceiling or None})
    return RootBudget(tier=tier, limits=BudgetLimits.model_validate({
        **dict(budget), "limits": {**budget.limits, BudgetMeter.WALL_SECONDS: initial},
        "hard_wall_seconds": ceiling,
    }))


async def ephemeral_guard(mode: str, limits: BudgetLimits) -> AccountGuard:
    """Create one private account on the same loop that runs provider attempts."""
    ledger = InMemoryBudgetLedger()
    key = uuid4().hex
    await ledger.open_root(key, mode, limits)
    return await aio.on_process_loop(AccountGuard.start(ledger, key, key, 1, price_fn=attempt_price_micros))


async def standalone_budget(subject: object, purpose: BudgetPurpose, *, indexing: bool = False) -> AbstractContextManager[None]:
    """Only explicit standalone entry points can start unbounded work.

    Library calls nested inside a run retain its account, actor and purpose.
    A standalone worker has no persistent balance to fold. Its caller owns
    quota admission and accounting independently of the HTTP deadline.
    """
    report = current_budget_report()
    try:
        guard = current_budget_guard()
    except BudgetContextMissing:
        guard = await ephemeral_guard(purpose.value, BudgetLimits())
        guard.indexing = indexing
    else:
        subject = current_capacity_subject()
        purpose = current_budget_purpose()

    @contextmanager
    def scope() -> Iterator[None]:
        with bind_budget_guard(guard, subject=subject, report=report), bind_budget_purpose(purpose):
            yield

    return scope()


async def standalone_call(
    fn: Callable[[], T], *, subject: Principal, purpose: BudgetPurpose = BudgetPurpose.ANSWER,
) -> Callable[[], T]:
    """Carry the binding into an executor that does not copy context variables."""
    scope = await standalone_budget(subject, purpose)

    def run() -> T:
        with scope:
            return fn()

    return run


class SegmentBudgetReport:
    """Publish absolute readings at segment boundaries and when usage crosses a threshold."""

    def __init__(
        self, guard: AccountGuard, emit: Callable[[str, dict[str, Any]], None], *, previous: dict[str, Any] | None = None,
    ) -> None:
        self._guard = guard
        self._emit = emit
        prior = BudgetView.model_validate(previous) if previous else None
        self._tools = prior.meters.get(BudgetMeter.TOOL_CALLS) if prior else None
        self._previous = guard.view(self._tools)
        self._notice = bool(prior and (prior.notice_pending or 80 in self._previous.crossed(prior)))
        self._publish(self._previous)

    def _publish(self, view: BudgetView) -> None:
        payload = view.model_dump(mode="json")
        payload["notice_pending"] = self._notice
        self._emit(BUDGET_UPDATED_EVENT, payload)

    def finish(self, account: BudgetAccount) -> None:
        self._observe(BudgetView.from_account(account, now=time.time(), tools=self._tools), final=True)

    def tools(self, used: int, limit: int) -> None:
        self._tools = MeterReading(limit=limit, committed=used)
        self._observe(self._guard.view(self._tools))

    @property
    def latest(self) -> BudgetView:
        """A new scope starts with the measured total even when the previous scope closed before a tick."""
        return self._previous

    def after_attempt(self) -> BudgetView:
        return self._observe(self._guard.view(self._tools))

    def _observe(self, view: BudgetView, *, final: bool = False) -> BudgetView:
        crossed = view.crossed(self._previous)
        self._notice |= 80 in crossed
        self._previous = view
        if crossed or final:
            self._publish(view)
        return view

    def take_notice(self) -> str:
        """Only the next model turn sees the remaining exploration capacity."""
        if not self._notice:
            return ""
        self._notice = False
        remaining = []
        for meter, reading in self._previous.meters.items():
            if meter is BudgetMeter.TOOL_CALLS:
                left = (reading.limit or 0) - reading.committed
            elif meter in (BudgetMeter.MODEL_CALLS, BudgetMeter.SEARCHES):
                available = self._guard.headroom(meter)
                if available is None:
                    continue
                left = available - self._guard.limits.reserve.get(meter, 0)
            else:
                continue
            remaining.append(f"{meter.value}={max(0, left)}")
        deadline = self._guard.finalize_at()
        if deadline is not None:
            remaining.append(f"seconds before finalization={max(0, int(deadline - time.time()))}")
        return (
            "A run budget reached 80%. Prioritize the answer and avoid repeating work. "
            + ("Remaining for exploration: " + ", ".join(remaining) + "." if remaining else "")
        )
