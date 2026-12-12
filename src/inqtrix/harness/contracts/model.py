"""The one way a run reaches a model: the route, the request, the reply, the structured answer and the port.

``ModelPort`` is what the kernel calls; ``providers.gateway.ModelGateway`` implements it over the
provider of the run's bundle. ``route`` resolves model, tier, effort, verbosity and the context
budgets of one purpose in one place.

The request carries its messages in the form the provider adapters take today (role and content
dicts with tool calls); typed message blocks arrive with the first reader that needs them. The
reply is the harness's own type, so nothing above the providers imports their classes.

A structured answer says how it was obtained: the provider's own structured output, the JSON body
of a plain reply, or neither, when nothing validated. The caller sees the last one as an empty
value with its marker and decides how to degrade; nothing is asked again.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel


@dataclass(frozen=True)
class ModelRoute:
    """Where one model call goes and with which settings, resolved once for its purpose.

    Attributes:
        purpose: What the call is for, such as ``agent_kernel`` or a role's routing node; it names
            the call in traces and bills it.
        model: The model id the provider is asked for.
        tier: The tier the model was resolved from.
        effort: The reasoning effort sent with the call; empty sends none.
        verbosity: The output verbosity sent with the call; empty sends none.
        timeout_seconds: The deadline of one provider attempt.
        input_budget: The input the model may take, in tokens; ``None`` where its card names none.
        context_trigger: The input size, in tokens, from which the run compacts; ``None`` where unknown.
        model_source: Where the model came from (a pin, an override, the tier).
        effort_source: Where the effort came from.
        requested_tier: The tier the caller asked for; empty when none.
    """

    purpose: str
    model: str
    tier: str = ""
    effort: str = ""
    verbosity: str = ""
    timeout_seconds: float = 0.0
    input_budget: int | None = None
    context_trigger: int | None = None
    model_source: str = ""
    effort_source: str = ""
    requested_tier: str = ""


@dataclass(frozen=True)
class ModelRequest:
    """One model call.

    Attributes:
        route: Where the call goes.
        messages: The conversation, in the provider message form.
        tools: The tool schemas offered, in the provider form.
        tool_choice: ``required`` forces a tool call, ``none`` forbids one; ``None`` leaves it to the model.
    """

    route: ModelRoute
    messages: Sequence[Mapping[str, Any]]
    tools: Sequence[Mapping[str, Any]] = ()
    tool_choice: Literal["required", "none"] | None = None


@dataclass(frozen=True)
class ModelToolCall:
    """One tool call the model asked for.

    Attributes:
        call_id: The provider's id of the call; never empty, the kernel derives interrupt ids from it.
        name: The tool the model wants.
        arguments: The parsed arguments.
    """

    call_id: str
    name: str
    arguments: Mapping[str, Any]


@dataclass(frozen=True)
class ModelReply:
    """What came back from one model call.

    Attributes:
        text: The answer text; empty when the model only called tools.
        tool_calls: The tool calls, in the model's order.
        finish_reason: Why the model stopped, as the provider names it.
        model: The model that answered.
        input_tokens: Tokens read, as the provider measured them.
        output_tokens: Tokens written.
        cache_read_tokens: Input tokens served from the provider's cache, when it reports them.
        cache_creation_tokens: Input tokens written to the provider's cache, when it reports them.
        reasoning_tokens: Output tokens spent on reasoning, when it reports them.
        provider_state: The provider's opaque continuation (``provider``, ``model``, ``content``); it goes
            back only to the same model and never into events, logs, spans or archives.
    """

    text: str
    tool_calls: tuple[ModelToolCall, ...] = ()
    finish_reason: str = ""
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int | None = None
    cache_creation_tokens: int | None = None
    reasoning_tokens: int | None = None
    provider_state: Mapping[str, Any] | None = field(default=None, repr=False)


STRUCTURED_MARKER_NATIVE = "_structured_native"
"""The provider's own structured output produced the value."""
STRUCTURED_MARKER_PARSED = "_structured_prompt_parsed"
"""The JSON body of a plain reply produced the value: the model has no structured output."""
STRUCTURED_MARKER_FALLBACK = "_structured_fallback"
"""No reply validated: the value is ``None``."""


@dataclass(frozen=True)
class StructuredOutcome:
    """A structured answer: the validated value, what it cost and how it was obtained.

    Attributes:
        value: The validated model, or ``None`` when no reply validated: the visible fallback, whose
            degraded behaviour the caller decides.
        usage: ``{"prompt_tokens", "completion_tokens"}`` of the call; the input counts what the model
            read anew.
        marker: One of the ``STRUCTURED_MARKER_*`` values.
    """

    value: BaseModel | None
    usage: dict[str, int]
    marker: str


class ModelPort(Protocol):
    """The model calls of a run: one route resolution, one async call, one structured answer."""

    def route(self, purpose: str) -> ModelRoute:
        """The route of *purpose* for the run; an unknown purpose is refused with ``ValueError``."""
        ...

    async def invoke(self, request: ModelRequest) -> ModelReply:
        """Run one model call and return its reply."""
        ...

    async def complete_structured(
        self,
        route: ModelRoute,
        prompt: str,
        *,
        schema: type[BaseModel],
        system: str | None = None,
        max_output_tokens: int | None = None,
    ) -> StructuredOutcome:
        """One answer of *schema* on *route*; a reply that never validates is the visible fallback."""
        ...
