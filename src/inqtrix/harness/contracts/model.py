"""The one way a run reaches a model: the route, the request, the reply, the structured answer and the port.

``ModelPort`` is what the kernel calls; ``providers.gateway.ModelGateway`` implements it over the
provider of the run's bundle. ``route`` resolves model, tier, effort, verbosity and the context
budgets of one purpose in one place.

The request carries its messages in the form the provider adapters take today (role and content
dicts with tool calls); typed message blocks arrive with the first reader that needs them. The
reply is the harness's own type, so nothing above the providers imports their classes.

A turn can also stream: ``ModelPort.stream`` delivers it as :class:`ModelDelta` parts while the
model writes, and :class:`ReplyAssembler` adds the parts up to the reply the block path gives for
the same turn. Thinking reaches the stream only as a finished block of the provider's state, never
as text.

A structured answer says how it was obtained: the provider's own structured output, the JSON body
of a plain reply, or neither, when nothing validated. The caller sees the last one as an empty
value with its marker and decides how to degrade; nothing is asked again.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel

from inqtrix.harness.contracts.errors import AgentToolArgumentsError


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
        max_output_tokens: Requested output ceiling before provider reasoning rules, if bounded.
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
    max_output_tokens: int | None = None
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


@dataclass(frozen=True)
class ProviderStateBlock:
    """One finished block of the provider's opaque continuation, as a stream delivers it.

    The blocks of a turn, in their order, are the ``content`` of its :attr:`ModelReply.provider_state`.
    The adapter puts a block together from all its parts (thinking, its signature, an encrypted
    reasoning item) before it delivers it, once.

    Attributes:
        provider: The provider that wrote the block.
        model: The model that wrote the block.
        content: The block itself, JSON-plain; it goes back only to the same model and never into
            events, logs, spans or archives.
    """

    provider: str
    model: str
    content: Any = field(repr=False)


@dataclass(frozen=True)
class UsageBlock:
    """What the provider counted for a streamed turn, in the terms of :class:`ModelReply`."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int | None = None
    cache_creation_tokens: int | None = None
    reasoning_tokens: int | None = None


DeltaKind = Literal["text", "tool_call", "block_end", "usage", "finish"]


@dataclass(frozen=True)
class ModelDelta:
    """One part of a streamed model turn.

    ``kind`` says which fields it fills:

    - ``text``: ``text``, public answer text of a text block, never thinking;
    - ``tool_call``: ``call_id`` (never empty, on every part of the call), ``name`` (at least on the
      first part) and ``arguments_fragment``, the next piece of the call's JSON arguments; for the
      caller that builds the turn, never for a reader;
    - ``block_end``: ``block``, a finished block of the provider's state;
    - ``usage``: ``usage``; a later one replaces an earlier one;
    - ``finish``: ``finish_reason`` and the ``model`` that answered; the last part of a complete turn.
    """

    kind: DeltaKind
    text: str = ""
    call_id: str = ""
    name: str = ""
    arguments_fragment: str = ""
    block: ProviderStateBlock | None = None
    usage: UsageBlock | None = None
    finish_reason: str = ""
    model: str = ""

    @property
    def carries_content(self) -> bool:
        """Whether the part is content of the answer: text, a tool call or a finished block.

        A model's time to its first content counts from such a part, never from an empty one.
        """
        if self.kind == "text":
            return bool(self.text)
        return self.kind in ("tool_call", "block_end")


def tool_arguments(raw: str) -> dict[str, Any]:
    """The arguments of one tool call from the JSON text the model wrote; empty text is a call without any.

    Raises:
        ValueError: The text is no JSON object. The message says why, in the words the model reads
            back; a text that does not parse carries its ``JSONDecodeError`` as the cause.
    """
    if not raw.strip():
        return {}
    try:
        arguments = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("Arguments are not valid JSON.") from exc
    if not isinstance(arguments, dict):
        raise ValueError(f"Arguments are {type(arguments).__name__}; expected a JSON object.")
    return arguments


class ReplyAssembler:
    """Adds up the parts of one streamed turn, in their order, to the reply the block path gives.

    Text parts join, the parts of a tool call join under its ``call_id`` (calls in the order they
    began), the finished blocks become the provider's state, and the last usage and the finish
    stand for the turn.
    """

    def __init__(self) -> None:
        self._text: list[str] = []
        self._calls: dict[str, tuple[list[str], list[str]]] = {}
        self._blocks: list[ProviderStateBlock] = []
        self.usage: UsageBlock | None = None
        self.finish_reason = ""
        self.model = ""

    def add(self, delta: ModelDelta) -> None:
        """Take the next part of the turn."""
        if delta.kind == "text":
            self._text.append(delta.text)
        elif delta.kind == "tool_call":
            names, fragments = self._calls.setdefault(delta.call_id, ([], []))
            if delta.name:
                names.append(delta.name)
            fragments.append(delta.arguments_fragment)
        elif delta.kind == "block_end" and delta.block is not None:
            self._blocks.append(delta.block)
        elif delta.kind == "usage":
            self.usage = delta.usage
        elif delta.kind == "finish":
            self.finish_reason = delta.finish_reason
            self.model = delta.model

    @property
    def text(self) -> str:
        return "".join(self._text)

    def raw_tool_calls(self) -> tuple[dict[str, Any], ...]:
        """The tool calls as the model wrote them, arguments unparsed, in the OpenAI function shape."""
        return tuple(
            {
                "id": call_id,
                "type": "function",
                "function": {"name": names[0] if names else "", "arguments": "".join(fragments)},
            }
            for call_id, (names, fragments) in self._calls.items()
        )

    def provider_state(self) -> dict[str, Any] | None:
        """The provider's continuation: its finished blocks in order, ``None`` without any."""
        if not self._blocks:
            return None
        first = self._blocks[0]
        return {"provider": first.provider, "model": first.model, "content": [block.content for block in self._blocks]}

    def reply(self) -> ModelReply:
        """The turn as the block path returns it.

        Raises:
            AgentToolArgumentsError: The arguments of a tool call are no JSON object; as on the block
                path, no call of the turn may run, and the error carries the turn (with its usable
                calls) and every call as written.
        """
        calls: list[ModelToolCall] = []
        problems: list[str] = []
        cause: BaseException | None = None
        raw = self.raw_tool_calls()
        for call in raw:
            function = call["function"]
            try:
                arguments = tool_arguments(function["arguments"])
            except ValueError as exc:
                problems.append(str(exc))
                cause = cause or exc.__cause__
                continue
            calls.append(ModelToolCall(call["id"], function["name"], arguments))
        usage = self.usage or UsageBlock()
        reply = ModelReply(
            text=self.text,
            tool_calls=tuple(calls),
            finish_reason=self.finish_reason,
            model=self.model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=usage.cache_read_tokens,
            cache_creation_tokens=usage.cache_creation_tokens,
            reasoning_tokens=usage.reasoning_tokens,
            provider_state=self.provider_state(),
        )
        if problems:
            raise AgentToolArgumentsError(
                self.model,
                turn=reply,
                raw_tool_calls=raw,
                validation_errors=tuple(problems),
                original=cause if isinstance(cause, Exception) else None,
            ) from cause
        return reply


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
        finish_reason: The provider's stop signal, empty when none was reported.
    """

    value: BaseModel | None
    usage: dict[str, int]
    marker: str
    finish_reason: str = ""


class ModelPort(Protocol):
    """The model calls of a run: one route resolution, one async call, its stream, one structured answer."""

    def route(self, purpose: str) -> ModelRoute:
        """The route of *purpose* for the run; an unknown purpose is refused with ``ValueError``."""
        ...

    async def invoke(self, request: ModelRequest) -> ModelReply:
        """Run one model call and return its reply."""
        ...

    def stream(self, request: ModelRequest) -> AsyncIterator[ModelDelta]:
        """Run one model call and deliver its turn in parts while the model writes.

        The parts add up to the reply :meth:`invoke` gives (:class:`ReplyAssembler`). A stream that
        breaks after a part reached the caller ends with
        :class:`~inqtrix.harness.contracts.errors.StreamInterrupted`; nothing sends it again by itself.
        The caller closes the stream when it stops reading.
        """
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


INCOMPLETE_FINISH_REASONS: frozenset[str] = frozenset(
    {
        "content_filter",
        "length",
        "max_tokens",
        "max_tokens_reached",
        "model_length",
        "token_limit",
    }
)
"""Provider stop signals that mean the backend stopped BEFORE the completion
was finished: the output budget ran out, or the backend's content filter cut
the response.  A caller that needs a whole completion (a structured batch, a
grounded answer) treats these as an incomplete delivery, never as model output
to parse — the visible text, often empty, is not what the model was asked
for.  One definition for every consumer (contextualisation, claim extraction,
the knowledge answer)."""


def counted_input_tokens(response: Any) -> int:
    """Input tokens a limit or a quota counts: what the model read anew.

    The backend reports cache reads inside the input. They cost a fraction of it,
    and a long run sends the same text with every call, so counting them measures
    repetition instead of work. Cache writes stay counted: they are billed in full.
    """
    prompt_tokens = int(getattr(response, "prompt_tokens", 0) or 0)
    cache_read_tokens = int(getattr(response, "cache_read_tokens", 0) or 0)
    return max(0, prompt_tokens - cache_read_tokens)


PROVIDER_STATE_FIELD = "provider_state"
"""Key of the provider's opaque continuation (:attr:`ModelReply.provider_state`) in an assistant message
dict handed back to the provider. An adapter that cannot use it drops it before sending."""

PROVIDER_STATE_KWARG = "inqtrix_provider_state"
"""Where an assistant message of the thread keeps the provider's state for the next turn
(``ChatTurn.provider_state``): in ``additional_kwargs``, so ``content`` stays text
for every reader, and out of every transcript and archive (:func:`public_message_dump`)."""


def public_message_dump(message: Any) -> dict[str, Any]:
    """One message of a thread as JSON for a transcript or an archive, without the provider's state.

    The provider's state (Claude's thinking blocks) belongs to the next model call
    only; a transcript or an archive that kept it would hand it to readers and
    summaries. The one serialization of whole messages: the product's transcript
    archive and the runtime's compaction archive both write through it.
    """
    data = message.model_dump(mode="json")
    kwargs = data.get("additional_kwargs")
    if isinstance(kwargs, dict) and PROVIDER_STATE_KWARG in kwargs:
        data["additional_kwargs"] = {
            key: value for key, value in kwargs.items() if key != PROVIDER_STATE_KWARG
        }
    return data
