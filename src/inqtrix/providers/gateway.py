"""The model resolution and the model calls of a run, over the provider of its bundle (``ModelPort``).

One gateway serves one run: it knows the run's provider and what the run asked for (tier, model,
effort). ``route`` resolves a purpose once: model, tier, effort, verbosity, the deadline of an
attempt and the run's context budgets. ``invoke`` makes the call on the provider's async path and
returns the harness's reply type; ``stream`` delivers the same call in parts while the model writes;
``complete_structured`` returns a structured answer.

A structured answer is judged in one place for every caller: the provider's own structured output
where the model has it, else the JSON body of a plain reply, else the visible fallback with its
marker (``StructuredOutcome``).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Any

from pydantic import BaseModel, ValidationError

from inqtrix.harness.contracts.model import (
    STRUCTURED_MARKER_FALLBACK,
    STRUCTURED_MARKER_NATIVE,
    STRUCTURED_MARKER_PARSED,
    ModelDelta,
    ModelReply,
    ModelRequest,
    ModelRoute,
    ModelToolCall,
    StructuredOutcome,
)
from inqtrix.model_routing import NODE_TIER_ASSIGNMENT, describe_resolution, describe_unresolved_resolution
from inqtrix.observability.context import bind_purpose
from inqtrix.providers.attempts import count_attempts, output_limit
from inqtrix.providers.base import (
    ChatTurn, LLMResponse, StructuredLLMResponse, ToolCallRequest, async_call, provider_attempt_timeout, verbosity_kwargs,
)
from inqtrix.harness.contracts.model import counted_input_tokens

CONTEXT_TRIGGER_FLOOR_TOKENS = 128_000
"""The smallest compaction trigger for a model with a large window."""

log = logging.getLogger(__name__)

_JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)


def _usage(response: Any) -> dict[str, int]:
    return {
        "prompt_tokens": counted_input_tokens(response),
        "completion_tokens": getattr(response, "completion_tokens", 0) or 0,
    }


def _native_outcome(response: Any, schema: type[BaseModel], purpose: str) -> StructuredOutcome:
    """The answer of the provider's own structured output; a value off the schema is the fallback."""
    usage = _usage(response)
    finish = getattr(response, "finish_reason", "") or ""
    try:
        return StructuredOutcome(schema.model_validate(response.parsed), usage, STRUCTURED_MARKER_NATIVE, finish)
    except ValidationError:
        log.warning(
            "Structured response (%s) violates schema %s; visibly discarding it (marker %s).",
            purpose,
            schema.__name__,
            STRUCTURED_MARKER_FALLBACK,
        )
        return StructuredOutcome(None, usage, STRUCTURED_MARKER_FALLBACK, finish)


def _parsed_outcome(response: Any, schema: type[BaseModel], purpose: str) -> StructuredOutcome:
    """The answer in the JSON body of a plain reply; a reply without a valid one is the fallback."""
    usage = _usage(response)
    finish = getattr(response, "finish_reason", "") or ""
    match = _JSON_BLOCK.search(getattr(response, "content", "") or "")
    if match is not None:
        try:
            return StructuredOutcome(
                schema.model_validate(json.loads(match.group(0))), usage, STRUCTURED_MARKER_PARSED, finish
            )
        except (ValueError, TypeError, ValidationError):
            pass
    log.warning(
        "Response (%s) could not be parsed as %s; visible fallback (marker %s).",
        purpose,
        schema.__name__,
        STRUCTURED_MARKER_FALLBACK,
    )
    return StructuredOutcome(None, usage, STRUCTURED_MARKER_FALLBACK, finish)


def _context_trigger_tokens(platform: Any, model_id: str | None) -> int:
    """The compaction trigger of a run: an explicit pin, else the model card's window share, else the floor.

    A model whose whole window lies at or below the floor uses the plain share, so it still compacts
    before the provider refuses the input.
    """
    pinned = int(getattr(platform, "kernel_context_trigger_tokens", 0) or 0)
    if pinned > 0:
        return pinned
    fraction = float(getattr(platform, "kernel_context_trigger_fraction", 0.75) or 0.75)
    from inqtrix.model_cards import resolve_model_card

    card = resolve_model_card(model_id) if model_id else None
    window = int(getattr(card, "context_window_tokens", 0) or 0)
    if window <= 0:
        return CONTEXT_TRIGGER_FLOOR_TOKENS
    if window <= CONTEXT_TRIGGER_FLOOR_TOKENS:
        return int(window * fraction)
    return max(CONTEXT_TRIGGER_FLOOR_TOKENS, int(window * fraction))


def _capped_context_trigger(trigger: int, input_budget: int) -> int:
    """The compaction trigger, never above the model's input budget.

    Above the budget the input check of the model call would act first and compaction would never
    run. Without a model card the budget is 0 (not known), and the trigger stays as it is.
    """
    if input_budget <= 0 or trigger <= input_budget:
        return trigger
    return input_budget


def resolution_event(route: ModelRoute) -> dict[str, str]:
    """The payload of ``inqtrix.node.model_resolution`` for *route*, in the shape the event always had."""
    return {
        "node": route.purpose,
        "model": route.model,
        "tier": route.tier,
        "effort": route.effort,
        "verbosity": route.verbosity,
        "model_source": route.model_source,
        "effort_source": route.effort_source,
        "requested_tier": route.requested_tier,
    }


def reply_from_turn(turn: ChatTurn) -> ModelReply:
    """The harness's reply for a provider turn."""
    return ModelReply(
        text=turn.text,
        tool_calls=tuple(ModelToolCall(call.id, call.name, call.arguments) for call in turn.tool_calls),
        finish_reason=turn.finish_reason,
        model=turn.model,
        input_tokens=turn.prompt_tokens,
        output_tokens=turn.completion_tokens,
        cache_read_tokens=turn.cache_read_tokens,
        cache_creation_tokens=turn.cache_creation_tokens,
        reasoning_tokens=turn.reasoning_tokens,
        provider_state=turn.provider_state,
    )


def turn_from_reply(reply: ModelReply) -> ChatTurn:
    """The provider turn of *reply*: the shape the kernel's bridge model reads once it awaited the gateway."""
    return ChatTurn(
        text=reply.text,
        tool_calls=tuple(ToolCallRequest(id=call.call_id, name=call.name, arguments=dict(call.arguments)) for call in reply.tool_calls),
        finish_reason=reply.finish_reason,
        model=reply.model,
        prompt_tokens=reply.input_tokens,
        completion_tokens=reply.output_tokens,
        cache_read_tokens=reply.cache_read_tokens,
        cache_creation_tokens=reply.cache_creation_tokens,
        reasoning_tokens=reply.reasoning_tokens,
        provider_state=dict(reply.provider_state) if reply.provider_state is not None else None,
    )


class ModelGateway:
    """The ``ModelPort`` of one run.

    Args:
        spi: The provider of the run's bundle.
        models: The model settings of the bundle (``None`` where the provider names no models).
        platform: The agent platform settings (context pins and fractions).
        timeout_seconds: The deadline of one provider attempt.
        requested_tier: The tier the run asked for; empty for none.
        requested_model: The model the run asked for; empty for none.
        requested_effort: The effort the run asked for; empty for none.
    """

    def __init__(
        self,
        spi: Any,
        *,
        models: Any = None,
        platform: Any = None,
        timeout_seconds: float,
        requested_tier: str = "",
        requested_model: str = "",
        requested_effort: str = "",
    ) -> None:
        self.spi = spi
        self._models = models
        self._platform = platform
        self._timeout_seconds = timeout_seconds
        self._requested_tier = requested_tier
        self._requested_model = requested_model
        self._requested_effort = requested_effort

    def route(self, purpose: str, *, effort: str = "") -> ModelRoute:
        """The route of *purpose* for this run.

        *effort* asks for an effort in place of the run's own for this route only (the kernel's deep
        mode raises its own node, never a role's).

        Raises:
            ValueError: *purpose* has no entry in the routing table; it would otherwise run on a tier
                nobody chose.
        """
        return self._route(
            purpose,
            requested_tier=self._requested_tier,
            requested_model=self._requested_model,
            requested_effort=effort or self._requested_effort,
        )

    def tier_route(self, purpose: str) -> ModelRoute:
        """The route of *purpose* on the tier the routing table gives it, without the run's choice.

        A call the server makes for itself, such as the check before a skill applies, runs on its own
        tier: the tier, model and effort the run asked for choose the model of the run's answer, never
        the model of such a call.

        Raises:
            ValueError: *purpose* has no entry in the routing table.
        """
        return self._route(purpose, requested_tier="", requested_model="", requested_effort="")

    def _route(self, purpose: str, *, requested_tier: str, requested_model: str, requested_effort: str) -> ModelRoute:
        if purpose not in NODE_TIER_ASSIGNMENT:
            raise ValueError(f"No model route for purpose {purpose!r}.")
        if self._models is None and not requested_model:
            desc = describe_unresolved_resolution(purpose, requested_tier or None)
        else:
            desc = describe_resolution(
                purpose,
                self._models,
                requested_tier or None,
                requested_model=requested_model,
                requested_effort=requested_effort,
            )
        model = str(desc.get("model") or "")
        from inqtrix.model_cards import card_input_budget, resolve_model_card

        card = resolve_model_card(model) if model else None
        input_budget = card_input_budget(card) if card is not None and card.context_window_tokens else None
        trigger = _context_trigger_tokens(self._platform, model or None)
        capped = _capped_context_trigger(trigger, input_budget or 0)
        if capped != trigger:
            log.warning(
                "Compaction trigger %d lies above the input budget of model %s; the run compacts at %d.",
                trigger, model, capped,
            )
        return ModelRoute(
            purpose=purpose,
            model=model,
            tier=str(desc.get("tier") or ""),
            effort=str(desc.get("effort") or ""),
            verbosity=str(desc.get("verbosity") or ""),
            timeout_seconds=self._timeout_seconds,
            max_output_tokens=output_limit(purpose),
            input_budget=input_budget,
            context_trigger=capped,
            model_source=str(desc.get("model_source") or ""),
            effort_source=str(desc.get("effort_source") or ""),
            requested_tier=str(desc.get("requested_tier") or ""),
        )

    async def invoke(self, request: ModelRequest) -> ModelReply:
        """Run one model call on the provider's async path.

        A refused turn (``AgentToolArgumentsError``, ``AgentRequiredToolCallMissing``) passes through
        unchanged with its ``turn``, so the caller can still bill it.
        """
        turn = await self.spi.achat(list(request.messages), **self._chat_options(request))
        return reply_from_turn(turn)

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelDelta]:
        """Run one model call on the provider's stream and deliver its turn in parts.

        The parts add up to the reply of :meth:`invoke` for the same request, which goes to the
        provider the same way. Closing this stream closes the provider's.
        """
        async with aclosing(self.spi.astream_chat(list(request.messages), **self._chat_options(request))) as deltas:
            async for delta in deltas:
                yield delta

    def _chat_options(self, request: ModelRequest) -> dict[str, Any]:
        """The keyword arguments of a chat turn on *request*'s route, for a whole turn and a stream alike."""
        route = request.route
        return {
            "tools": list(request.tools) or None,
            "model": route.model or None,
            "timeout": provider_attempt_timeout(route.timeout_seconds),
            "reasoning_effort": route.effort or None,
            **({"max_output_tokens": route.max_output_tokens} if route.max_output_tokens else {}),
            "tool_choice": request.tool_choice,
            **verbosity_kwargs(self.spi, route.verbosity or None, model=route.model or None),
        }

    async def complete_text(
        self,
        route: ModelRoute | str,
        prompt: str,
        *,
        system: str | None = None,
        max_output_tokens: int | None = None,
        deadline: float | None = None,
        schema: dict[str, Any] | None = None,
        schema_name: str = "",
        schema_description: str = "",
        text_only: bool = False,
        verbosity: str | None = None,
    ) -> LLMResponse | StructuredLLMResponse:
        """Return the full receipt, including stop reason and any native JSON.

        Callers with a dynamic schema validate its content themselves. A typed
        request uses the same transport through complete_structured.
        """
        if isinstance(route, str):
            route = self.route(route)
        options: dict[str, Any] = {
            "model": route.model or None,
            "timeout": provider_attempt_timeout(route.timeout_seconds),
        }
        if system is not None:
            options["system"] = system
        if route.effort:
            options["reasoning_effort"] = route.effort
        ceiling = max_output_tokens if max_output_tokens is not None else route.max_output_tokens
        if ceiling is not None:
            options["max_output_tokens"] = ceiling
        if deadline is not None:
            options["deadline"] = deadline
        with bind_purpose(route.purpose):
            if schema is not None:
                if schema_description:
                    options["schema_description"] = schema_description
                return await async_call(self.spi, "complete_structured")(
                    prompt, schema=schema, schema_name=schema_name, **options
                )
            if verbosity:
                options.update(verbosity_kwargs(self.spi, verbosity, model=route.model or None))
            if text_only and not getattr(self.spi, "complete_uses_metadata", False):
                # A custom provider may implement a distinct text-only operation.
                with count_attempts() as attempts:
                    content = await async_call(self.spi, "complete")(prompt, **options)
                return LLMResponse(content=content, model=route.model, **attempts.text_usage())
            return await async_call(self.spi, "complete_with_metadata")(prompt, **options)

    async def complete_structured(
        self,
        route: ModelRoute,
        prompt: str,
        *,
        schema: type[BaseModel],
        system: str | None = None,
        max_output_tokens: int | None = None,
        deadline: float | None = None,
    ) -> StructuredOutcome:
        """One structured answer on *route*, on the provider's async path.

        The provider's own structured output where the route's model has it, else a plain reply whose
        JSON body is validated; a reply that never validates is the visible fallback and is never asked
        again. Bind the route inside the caller's retry observation. An outer deadline can
        shorten the run of the whole call, including retries.
        """
        native = self.spi.supports_structured_output(model=route.model or None)
        response = await self.complete_text(
            route, prompt, system=system, max_output_tokens=max_output_tokens, deadline=deadline,
            schema=schema.model_json_schema() if native else None, schema_name=schema.__name__,
        )
        return _native_outcome(response, schema, route.purpose) if native else _parsed_outcome(response, schema, route.purpose)
