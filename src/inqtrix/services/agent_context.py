"""Per-request resolution of stack, overrides, and execution mode.

Moved from the monolithic route factory: this is where one HTTP body
turns into the provider/strategy/settings bundle an algorithm runs
against. The mode/skip_search conflict rules live here — they moved
with the code and are contract-locked (HTTP 400 with the exact German
messages) by ``tests/contract/test_chat_contract.py``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from inqtrix.agents.presets import main_effort, tier_unavailable_reason
from inqtrix.harness.contracts.budget import BudgetCheckpoint, BudgetMeter
from inqtrix.model_cards import resolve_model_card
from inqtrix.harness.contracts.tiers import TierId
from inqtrix.execution_authority import requested_knowledge_scope
from inqtrix.harness.contracts.binding import RETIRED_WORKFLOWS
from inqtrix.knowledge.profiles import EVIDENCE_K_MAX, parse_knowledge_profile
from inqtrix.services.overrides import (
    AgentOverridesRequest,
    apply_overrides,
    parse_overrides_payload,
)
from inqtrix.settings import AgentSettings, Settings

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from inqtrix.harness.contracts.workflows import WorkflowRegistry
    from inqtrix.providers.base import ProviderContext
    from inqtrix.strategies import StrategyContext


class StackResolutionError(Exception):
    """Raised when the multi-stack registry cannot resolve ``body['stack']``."""

    def __init__(self, message: str, available: list[str] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.available = available or []


@dataclass(frozen=True)
class ResolvedAgentContext:
    """Stack, settings, run-mode, and filters resolved from one request."""

    stack_name: str
    providers: "ProviderContext"
    strategies: "StrategyContext"
    agent_settings: AgentSettings
    agent_overrides: dict[str, Any]
    mode: str
    knowledge_filters: dict[str, Any]
    budget_checkpoint: BudgetCheckpoint | None = None

    def followup_choices(self) -> dict[str, Any]:
        """Resolve the same default model and tier when accepting and starting an order."""
        from inqtrix.model_routing import describe_resolution

        agent = self.agent_settings
        models = getattr(getattr(self.providers, "llm", None), "models", None)
        route = describe_resolution(
            self.mode, models, agent.model_tier or None, requested_model=agent.model,
            requested_effort=main_effort(agent.tier, agent.effort),
        ) if models is not None or agent.model else {}
        return {"tier": agent.tier, "model": route.get("model", ""),
                "effort": route.get("effort", ""), "model_tier": agent.model_tier}


def check_run_choices(question: str, max_length: int, autonomy: str | None, allow_autonomous: bool) -> None:
    """Apply the effective question limit and the operator's permission switch."""
    if len(question) > max_length:
        raise HTTPException(400, detail={"error": {
            "message": f"Question too long ({len(question)} characters, max. {max_length})",
            "type": "invalid_request_error",
        }})
    if autonomy == "autonomous" and not allow_autonomous:
        raise HTTPException(403, detail={"error": {
            "message": "The autonomous permission mode is turned off on this server.", "type": "autonomy_not_allowed",
        }})


def _validate_int_knowledge_filter(
    filters: dict[str, Any], name: str, lo: int, hi: int
) -> None:
    """Validate an optional integer ``knowledge_filters`` override in place.

    Rejects non-integers, ``bool`` (``isinstance(True, int)`` is True, but a
    boolean is never a valid count), and out-of-range values with HTTP 400 — so
    a bad ``top_k``/``final_k`` fails loudly on every execution path (chat,
    native runs, worker replay) instead of silently coercing to a surprising
    retrieval width. Absent keys are left untouched (server default applies).
    """
    raw = filters.get(name)
    if raw is None:
        return
    if isinstance(raw, bool) or not isinstance(raw, int) or not (lo <= raw <= hi):
        raise HTTPException(
            status_code=400,
            detail={
                "error": {
                    "message": (
                        f'knowledge_filters.{name} must be an integer between {lo} and {hi}'
                    ),
                    "type": "invalid_request_error",
                }
            },
        )


class AgentContextResolver:
    """Resolve one request body into an executable agent context.

    Args:
        providers: Default provider bundle (single-stack identity).
        strategies: Default strategy bundle.
        settings: Root settings carrying the default agent settings.
        registry: Workflow registry; its registration order drives the
            mode-validation error message, so the message stays exact
            as new algorithms register.
        stacks: Optional multi-stack registry
            (``name -> StackBundle``). ``None``/empty keeps the
            single-stack path.
        default_stack: Name of the stack used when the body names none.
    """

    def __init__(
        self,
        *,
        providers: "ProviderContext",
        strategies: "StrategyContext",
        settings: Settings,
        registry: "WorkflowRegistry",
        stacks: dict[str, Any] | None = None,
        default_stack: str = "",
    ) -> None:
        self._providers = providers
        self._strategies = strategies
        self._settings = settings
        self._registry = registry
        self._stacks = stacks or {}
        self._default_stack = default_stack
        self.max_tier = TierId(settings.agent.max_tier)
        self.default_tier = TierId(settings.agent.tier)
        if self.max_tier == TierId.DIREKT:
            raise ValueError("AGENT_MAX_TIER must allow at least one agent tier.")
        reason = tier_unavailable_reason(self.default_tier, self.max_tier)
        if reason == "operator_disabled":
            log.warning("CONFIG: AGENT_TIER=%s exceeds AGENT_MAX_TIER=%s. Using the maximum as default.",
                        self.default_tier, self.max_tier)
            self.default_tier = self.max_tier
        elif reason:
            raise ValueError(f"AGENT_TIER is unavailable: {reason}")

    # -- stack resolution ------------------------------------------------ #

    def resolve_request_stack(self, body: dict[str, Any]) -> tuple[str, Any | None]:
        """Pick the stack bundle for this request.

        Returns:
            ``(stack_name, bundle)`` where ``bundle`` is the
            ``StackBundle`` to use. ``stack_name`` is empty when no
            multi-stack registry was supplied (single-stack mode).

        Raises:
            StackResolutionError: When ``body['stack']`` is not a
                string or names an unknown stack.
        """
        if not self._stacks:
            return "", None
        requested = body.get("stack")
        if requested is None:
            return self._default_stack, self._stacks[self._default_stack]
        if not isinstance(requested, str):
            raise StackResolutionError(
                f"Field 'stack' must be a string, got {type(requested).__name__}"
            )
        if requested not in self._stacks:
            raise StackResolutionError(
                f"Unknown stack {requested!r}",
                available=sorted(self._stacks.keys()),
            )
        return requested, self._stacks[requested]

    # -- mode resolution -------------------------------------------------- #

    def executes(self, mode: str) -> bool:
        """Whether this server can execute runs of *mode*.

        Server code that would start an internal child asks before it
        commits to that route; an optional engine (the kernel) may be absent.
        """
        return mode in self._registry.ids()

    def _assert_mode_registered(self, mode: str) -> None:
        """Reject a resolved mode the registry cannot execute — loudly.

        Explicit body modes are validated in :meth:`_parse_mode_payload`,
        but the INFERRED default (no ``mode`` field) falls back to the
        built-in ids. A custom registry that omits a built-in would
        otherwise surface as a bare 500 at ``registry.workflow(...)`` time —
        an invisible failure. Mapping it to the same 400 envelope keeps
        the error wire-visible and the registry the single execution
        truth.
        """
        if self.executes(mode):
            return
        log.warning(
            "Resolved mode %r is not registered in the registry (available: %s).",
            mode,
            ", ".join(self._registry.ids()),
        )
        listing = " or ".join(f"'{mode_id}'" for mode_id in self._registry.ids())
        raise HTTPException(
            status_code=400,
            detail={"error": {
                "message": f'mode must be {listing}',
                "type": "invalid_request_error",
            }},
        )

    def _parse_mode_payload(self, body: dict[str, Any], *, child: bool) -> str | None:
        """Validate the optional top-level run mode against the registry.

        A retired mode is refused before the registry decides, with the
        reason ``workflow_retired``: the client learns that the mode was
        taken out on purpose, not that this server lacks it. A value that is
        not text names no mode and is refused like an unknown one.
        """
        raw_mode = body.get("mode")
        if raw_mode is None:
            return None
        registered = self._registry.ids(roots_only=not child)
        listing = " or ".join(f"'{mode_id}'" for mode_id in registered)
        if isinstance(raw_mode, str) and raw_mode in RETIRED_WORKFLOWS:
            raise HTTPException(
                status_code=400,
                detail={"error": {
                    "message": f"mode '{raw_mode}' is retired; mode must be {listing}",
                    "type": "invalid_request_error",
                    "reason": "workflow_retired",
                }},
            )
        if raw_mode in registered:
            return raw_mode
        raise HTTPException(
            status_code=400,
            detail={"error": {
                "message": f'mode must be {listing}',
                "type": "invalid_request_error",
            }},
        )

    @staticmethod
    def _resolve_mode_settings(
        *,
        agent_settings: AgentSettings,
        overrides: AgentOverridesRequest | None,
        requested_mode: str | None,
    ) -> tuple[AgentSettings, str]:
        """Apply explicit mode semantics on top of resolved agent settings.

        The research/direct_llm split is carried by ``skip_search``;
        contradictions between an explicit ``mode`` and an explicit
        ``agent_overrides.skip_search`` are client errors and rejected
        with the exact historical messages.
        """
        if requested_mode is None:
            return (
                agent_settings,
                "direct_llm" if agent_settings.skip_search else "research",
            )

        has_skip_override = (
            overrides is not None
            and "skip_search" in getattr(overrides, "model_fields_set", set())
            and overrides.skip_search is not None
        )
        if has_skip_override:
            if requested_mode == "direct_llm" and overrides.skip_search is False:
                raise HTTPException(
                    status_code=400,
                    detail={"error": {
                        "message": (
                            ("mode='direct_llm' conflicts with "
                            "agent_overrides.skip_search=false")
                        ),
                        "type": "invalid_request_error",
                    }},
                )
            if requested_mode == "research" and overrides.skip_search is True:
                raise HTTPException(
                    status_code=400,
                    detail={"error": {
                        "message": (
                            ("mode='research' conflicts with "
                            "agent_overrides.skip_search=true")
                        ),
                        "type": "invalid_request_error",
                    }},
                )

        skip_search = requested_mode == "direct_llm"
        if agent_settings.skip_search is skip_search:
            return agent_settings, requested_mode
        return (
            agent_settings.model_copy(update={"skip_search": skip_search}),
            requested_mode,
        )

    # -- full resolution --------------------------------------------------- #

    def resolve(self, body: dict[str, Any], *, child: bool = False) -> ResolvedAgentContext:
        """Resolve stack, per-request overrides, and explicit run mode."""
        stack_name, stack_bundle = self.resolve_request_stack(body)
        active_providers = (
            stack_bundle.providers if stack_bundle is not None else self._providers
        )
        active_strategies = (
            stack_bundle.strategies if stack_bundle is not None else self._strategies
        )
        base_agent_settings = (
            stack_bundle.agent_settings
            if stack_bundle is not None and stack_bundle.agent_settings is not None
            else self._settings.agent
        )
        overrides = parse_overrides_payload(body.get("agent_overrides"))
        if stack_bundle is not None and overrides is not None and overrides.model:
            offered = _offered_models(active_providers.llm)
            if overrides.model not in offered:
                # The picker offers only the stack's models; a run never runs another provider's model.
                raise HTTPException(
                    status_code=400,
                    detail={"error": {
                        "message": (
                            f"Model {overrides.model!r} is not offered by the provider {stack_name!r}; "
                            f"it offers {', '.join(sorted(offered))}."
                        ),
                        "type": "model_unavailable",
                    }},
                )
        agent_overrides = (
            overrides.model_dump(mode="json", exclude_none=True)
            if overrides is not None
            else {}
        )
        requested_mode = self._parse_mode_payload(body, child=child)
        agent_settings = apply_overrides(base_agent_settings, overrides)
        agent_settings, mode = self._resolve_mode_settings(
            agent_settings=agent_settings,
            overrides=overrides,
            requested_mode=requested_mode,
        )
        if mode == "agent_kernel" or (overrides and overrides.tier is not None):
            tier = overrides.tier if overrides and overrides.tier else self.default_tier
            reason = tier_unavailable_reason(tier, self.max_tier)
            if reason:
                raise HTTPException(status_code=400, detail={"error": {
                    "message": "The selected agent tier is unavailable.",
                    "type": "tier_unavailable", "reason_code": reason,
                }})
            agent_settings = agent_settings.model_copy(update={"tier": tier, "max_tier": self.max_tier})
        self._assert_mode_registered(mode)
        raw_filters = body.get("knowledge_filters")
        if raw_filters is not None and not isinstance(raw_filters, dict):
            raise HTTPException(
                status_code=400,
                detail={"error": {
                    "message": "knowledge_filters must be an object",
                    "type": "invalid_request_error",
                }},
            )
        filters = raw_filters or {}
        raw_profile = filters.get("profile")
        if raw_profile is not None:
            # Validated here so a typo fails with 400 on every
            # execution path (chat, native runs, worker replay)
            # instead of silently running a different profile.
            try:
                parse_knowledge_profile(raw_profile)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail={"error": {
                        "message": str(exc),
                        "type": "invalid_request_error",
                    }},
                ) from exc
        # Retrieval-width overrides validated at the same chokepoint. ``top_k``
        # mirrors the settings bound (``INQTRIX_KNOWLEDGE_TOP_K`` 1..50);
        # ``final_k`` cannot exceed the algorithm's evidence ceiling.
        _validate_int_knowledge_filter(filters, "top_k", 1, 50)
        _validate_int_knowledge_filter(filters, "final_k", 1, EVIDENCE_K_MAX)
        # The knowledge choice (chips or the session switch) is validated
        # here for every execution path, so an unknown scope or a
        # malformed chip list fails with 400 on chat completions exactly
        # as on native runs instead of being read as "no scope".
        try:
            requested_knowledge_scope(filters)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"error": {
                    "message": str(exc),
                    "type": "invalid_request_error",
                }},
            ) from exc
        resolved = ResolvedAgentContext(
            stack_name=stack_name,
            providers=active_providers,
            strategies=active_strategies,
            agent_settings=agent_settings,
            agent_overrides=agent_overrides,
            mode=mode,
            knowledge_filters=dict(raw_filters or {}),
            budget_checkpoint=overrides.budget_checkpoint if overrides else None,
        )
        point = resolved.budget_checkpoint
        if point and (mode != "agent_kernel" or child):
            raise HTTPException(status_code=400, detail={"error": {
                "message": "A budget checkpoint requires a root agent assignment.", "type": "invalid_request_error",
            }})
        if point and point.meter == BudgetMeter.COST_MICROS:
            if not self._settings.agent_platform.max_cost_micros_per_run or not resolve_model_card(
                resolved.followup_choices()["model"]
            ):
                raise HTTPException(status_code=400, detail={"error": {
                    "message": "A cost checkpoint requires a configured cost ceiling and a priced model.",
                    "type": "cost_checkpoint_unavailable",
                }})
        return resolved

    def chat_settings_for_question(
        self,
        agent_settings: AgentSettings,
        question: str,
    ) -> AgentSettings:
        """Return request-local settings for direct chat with large attachments.

        ``max_question_length`` is a character guard for research
        questions. Direct chat already passed the route-level aggregate
        token cap, and the chat composer may inline attached documents
        into the final user message. In that mode, raise only the local
        character guard so the central graph check does not reject
        otherwise accepted payloads.

        Args:
            agent_settings: Resolved settings for this request after
                stack, override, and mode handling.
            question: The normalized current user message that will be
                passed to the agent entry point.

        Returns:
            The original settings for normal research or already-short
            direct chat requests; otherwise a request-local copy with
            ``max_question_length`` raised to the current message
            length.
        """
        if (
            not agent_settings.skip_search
            or len(question) <= agent_settings.max_question_length
        ):
            return agent_settings
        return agent_settings.model_copy(
            update={"max_question_length": len(question)}
        )


def _offered_models(llm: Any) -> set[str]:
    """The models a stack's LLM offers: its tier models, its default, and its picker's models."""
    models = getattr(llm, "models", None)
    named = {
        getattr(models, attr, "")
        for attr in ("tier_high_model", "tier_mid_model", "tier_fast_model", "reasoning_model")
    }
    return {name for name in (*named, *(getattr(llm, "selectable_models", None) or ())) if name}
