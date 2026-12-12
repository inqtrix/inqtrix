"""The model resolution and the model calls of a run, over the provider of its bundle (``ModelPort``).

One gateway serves one run: it knows the run's provider and what the run asked for (tier, model,
effort). ``route`` resolves a purpose once: model, tier, effort, verbosity, the deadline of an
attempt and the run's context budgets. ``invoke`` makes the call on the provider's async path and
returns the harness's reply type; ``complete_structured`` returns a structured answer.

A structured answer is judged in one place for every caller: the provider's own structured output
where the model has it, else the JSON body of a plain reply, else the visible fallback with its
marker (``StructuredOutcome``). :func:`structured_call` is the synchronous form of the same call
for the callers that do not await the gateway yet.
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from inqtrix.constants import REASONING_TIMEOUT
from inqtrix.harness.contracts.model import (
    STRUCTURED_MARKER_FALLBACK,
    STRUCTURED_MARKER_NATIVE,
    STRUCTURED_MARKER_PARSED,
    ModelReply,
    ModelRequest,
    ModelRoute,
    ModelToolCall,
    StructuredOutcome,
)
from inqtrix.model_routing import NODE_TIER_ASSIGNMENT, describe_resolution, describe_unresolved_resolution
from inqtrix.observability.context import bind_purpose
from inqtrix.providers.attempts import observe_retries
from inqtrix.providers.base import (
    ChatTurn,
    ToolCallRequest,
    counted_input_tokens,
    provider_attempt_timeout,
    verbosity_kwargs,
)

CONTEXT_TRIGGER_FLOOR_TOKENS = 128_000
"""The smallest compaction trigger for a model with a large window."""

log = logging.getLogger(__name__)

_JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)

_ModelT = TypeVar("_ModelT", bound=BaseModel)
_StructuredRetrySink = Callable[[str, dict[str, Any]], None]
_STRUCTURED_RETRY_SINK: contextvars.ContextVar[_StructuredRetrySink | None] = contextvars.ContextVar(
    "inqtrix_structured_retry_sink", default=None
)


@contextmanager
def observe_structured_retries(sink: _StructuredRetrySink | None) -> Iterator[None]:
    """Bind one retry sink across all synchronous structured calls of a segment.

    The kernel segment owns the sink and :func:`structured_call` is the boundary every synchronous
    structured call crosses; the binding lives in a context variable, so the shared compiled graph
    needs no callback parameter on every call.
    """
    token = _STRUCTURED_RETRY_SINK.set(sink)
    try:
        yield
    finally:
        _STRUCTURED_RETRY_SINK.reset(token)


@contextmanager
def observe_bound_model_retries(node: str) -> Iterator[None]:
    """Bind the current retry sink to the model retries of one call.

    Without a sink nothing is bound, so a retry log bound further out keeps taking the retries.
    """
    retry_sink = _STRUCTURED_RETRY_SINK.get()
    if retry_sink is None:
        yield
        return
    with observe_retries("model", lambda notice: retry_sink(node, notice)):
        yield


def _usage(response: Any) -> dict[str, int]:
    return {
        "prompt_tokens": counted_input_tokens(response),
        "completion_tokens": getattr(response, "completion_tokens", 0) or 0,
    }


def _native_outcome(response: Any, schema: type[BaseModel], purpose: str) -> StructuredOutcome:
    """The answer of the provider's own structured output; a value off the schema is the fallback."""
    usage = _usage(response)
    try:
        return StructuredOutcome(schema.model_validate(response.parsed), usage, STRUCTURED_MARKER_NATIVE)
    except ValidationError:
        log.warning(
            "Structured response (%s) violates schema %s; visibly discarding it (marker %s).",
            purpose,
            schema.__name__,
            STRUCTURED_MARKER_FALLBACK,
        )
        return StructuredOutcome(None, usage, STRUCTURED_MARKER_FALLBACK)


def _parsed_outcome(response: Any, schema: type[BaseModel], purpose: str) -> StructuredOutcome:
    """The answer in the JSON body of a plain reply; a reply without a valid one is the fallback."""
    usage = _usage(response)
    match = _JSON_BLOCK.search(getattr(response, "content", "") or "")
    if match is not None:
        try:
            return StructuredOutcome(
                schema.model_validate(json.loads(match.group(0))), usage, STRUCTURED_MARKER_PARSED
            )
        except (ValueError, TypeError, ValidationError):
            pass
    log.warning(
        "Response (%s) could not be parsed as %s; visible fallback (marker %s).",
        purpose,
        schema.__name__,
        STRUCTURED_MARKER_FALLBACK,
    )
    return StructuredOutcome(None, usage, STRUCTURED_MARKER_FALLBACK)


def structured_call(
    llm: Any,
    *,
    prompt: str,
    model_cls: type[_ModelT],
    node: str,
    system: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    timeout: float = REASONING_TIMEOUT,
    deadline: float | None = None,
    state: dict[str, Any] | None = None,
    max_output_tokens: int | None = None,
) -> StructuredOutcome:
    """One structured answer on the synchronous provider path, judged like :meth:`ModelGateway.complete_structured`.

    Args:
        llm: The :class:`~inqtrix.providers.base.LLMProvider`.
        prompt: English instructions with the answer-language directive.
        model_cls: The Pydantic model the reply must validate into.
        node: The routing call site; the call's purpose on its span and in its retries.
        system: Optional system instruction.
        model: Resolved model id (``None`` inherits the provider default).
        reasoning_effort: Resolved effort token (``""``/``None`` = default).
        timeout: Per-call timeout budget in seconds.
        deadline: Optional absolute monotonic deadline.
        state: Optional provider accounting accumulator, also retained when native JSON parsing
            raises after a response consumed tokens.
        max_output_tokens: Optional small output budget for bounded tasks.
    """
    options: dict[str, Any] = {
        "system": system,
        "model": model,
        "timeout": timeout,
        "deadline": deadline,
        "reasoning_effort": reasoning_effort,
    }
    if state is not None:
        options["state"] = state
    if max_output_tokens is not None:
        options["max_output_tokens"] = max_output_tokens
    native = llm.supports_structured_output(model=model)
    with observe_bound_model_retries(node), bind_purpose(node):
        if native:
            response = llm.complete_structured(
                prompt, schema=model_cls.model_json_schema(), schema_name=model_cls.__name__, **options
            )
        else:
            response = llm.complete_with_metadata(prompt, **options)
    return _native_outcome(response, model_cls, node) if native else _parsed_outcome(response, model_cls, node)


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
        models: Any,
        platform: Any,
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
        route = request.route
        turn = await self.spi.achat(
            list(request.messages),
            tools=list(request.tools) or None,
            model=route.model or None,
            timeout=provider_attempt_timeout(route.timeout_seconds),
            reasoning_effort=route.effort or None,
            tool_choice=request.tool_choice,
            **verbosity_kwargs(self.spi, route.verbosity or None, model=route.model or None),
        )
        return reply_from_turn(turn)

    async def complete_structured(
        self,
        route: ModelRoute,
        prompt: str,
        *,
        schema: type[BaseModel],
        system: str | None = None,
        max_output_tokens: int | None = None,
    ) -> StructuredOutcome:
        """One structured answer on *route*, on the provider's async path.

        The provider's own structured output where the route's model has it, else a plain reply whose
        JSON body is validated; a reply that never validates is the visible fallback and is never asked
        again. As for :meth:`invoke`, the caller binds the purpose and observes the retries.
        """
        model = route.model or None
        options: dict[str, Any] = {
            "system": system,
            "model": model,
            "timeout": provider_attempt_timeout(route.timeout_seconds),
            "reasoning_effort": route.effort or None,
        }
        if max_output_tokens is not None:
            options["max_output_tokens"] = max_output_tokens
        if self.spi.supports_structured_output(model=model):
            response = await self.spi.acomplete_structured(
                prompt, schema=schema.model_json_schema(), schema_name=schema.__name__, **options
            )
            return _native_outcome(response, schema, route.purpose)
        response = await self.spi.acomplete_with_metadata(prompt, **options)
        return _parsed_outcome(response, schema, route.purpose)
