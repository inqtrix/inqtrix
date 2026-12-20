"""Tool-calling bridge from an awaited chat turn to LangChain.

The kernel loop (LangChain's agent loop) drives a ``BaseChatModel`` that
must EMIT ``AIMessage.tool_calls``. This bridge translates LangChain
messages to the OpenAI chat shape, awaits one chat turn (the kernel's goes
through the run's model gateway on the process loop), and maps the returned
:class:`~inqtrix.providers.base.ChatTurn` back — including tool calls,
whose provider ids pass through verbatim (they are frozen into the
checkpointed message, which is what makes the kernel's deterministic
interrupt ids stable across resume). The binding's ``tool_choice`` reaches
the provider too (see :func:`provider_tool_choice`): a typed role result
depends on it.

Given the model's stream, the bridge also streams: LangChain takes it
whenever the run streams its messages. The text arrives as it is written;
the turn's calls, its usage, its finish and the provider's state follow in
one last part, built by the same steps as the block path, so both give the
same message. A stream that breaks after a part went out is never sent
again inside its model run: the parts already stand in the messages stream,
so the turn runs again as a new model run (the recovery's
``stream_interrupted``).

Import guard: LangChain lives behind the optional ``agent`` extra, so
it is imported inside :func:`build_tool_chat_model` — building a bridge
model without the extra raises the loud install hint.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Collection
from contextlib import aclosing
from typing import Any, Callable

from inqtrix.harness.runtime.graph_build import AGENT_EXTRA_HINT
from inqtrix.harness.contracts.errors import (
    AgentModelCapacityError,
    AgentStructuredOutputError,
    ModelCapacityReason,
)
from inqtrix.harness.contracts.model import (
    PROVIDER_STATE_FIELD,
    PROVIDER_STATE_KWARG,
    ModelDelta,
    ModelReply,
    ReplyAssembler,
)

KERNEL_MODEL_IDENTIFIER = "kernel"
"""Model name in error reports when neither the call nor the provider names one."""

ChatCall = Callable[..., Awaitable[Any]]
"""One awaited chat turn: ``(messages, *, tools, tool_choice)``, the messages in the OpenAI chat shape.

It answers with the provider's chat turn: its text, tool calls, finish reason, model, token counts and
opaque state (:class:`~inqtrix.providers.base.ChatTurn`)."""

StreamCall = Callable[..., AsyncIterator[ModelDelta]]
"""The same turn as a stream: ``(messages, *, tools, tool_choice)``, delivering the turn in parts
(:class:`~inqtrix.harness.contracts.model.ModelDelta`) while the model writes."""

REJECTED_TOOL_ARGUMENTS_FLAG = "inqtrix_rejected_tool_arguments"
"""Server-authored reply metadata: this is model feedback, not a tool execution."""

def turn_tokens(turn: Any) -> tuple[int, int, int]:
    """What a generated turn read, what it wrote, and how much of what it read came from the provider's cache.

    The block path hands the provider's turn, which names them ``prompt_tokens`` and
    ``completion_tokens``; a stream adds up to the harness's reply, which names them
    ``input_tokens`` and ``output_tokens``. Both name the cache reads alike.
    """
    if isinstance(turn, ModelReply):
        return turn.input_tokens, turn.output_tokens, int(turn.cache_read_tokens or 0)
    return int(turn.prompt_tokens or 0), int(turn.completion_tokens or 0), int(turn.cache_read_tokens or 0)


def turn_usage_metadata(turn: Any) -> dict[str, Any]:
    """The usage a checkpointed message keeps: the whole input, as a framework reads it.

    Compaction needs the full size of the input, including cache reads.
    """
    input_tokens, output_tokens, cache_read_tokens = turn_tokens(turn)
    usage: dict[str, Any] = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }
    if cache_read_tokens:
        usage["input_token_details"] = {"cache_read": cache_read_tokens}
    return usage


_FORCED_TOOL_CHOICES = frozenset({"any", "required"})
"""The framework's and the OpenAI-compatible names of ONE obligation: the
turn must call a tool."""


def provider_tool_choice(bound: Any) -> str | None:
    """The provider's ``tool_choice`` for the framework's binding.

    A typed role result (``ToolStrategy``) binds ``"any"`` so the role
    cannot end with prose instead of its result call; the OpenAI-compatible
    wire names the same obligation ``"required"``. ``"none"`` asks for an
    answer without a tool call. No binding sends none, so the
    conversational kernel's turns stay free to answer in text. Any other
    value is refused before the call, never dropped: a dropped obligation
    is exactly how a role could end with its result as text.

    Raises:
        ValueError: The binding is neither absent, nor the obligation to
            call a tool, nor ``"none"``.
    """
    if bound is None:
        return None
    if isinstance(bound, str) and bound in _FORCED_TOOL_CHOICES:
        return "required"
    if bound == "none":
        return "none"
    raise ValueError(f"The kernel bridge cannot send tool_choice={bound!r}.")


def messages_to_openai(messages: list[Any]) -> list[dict[str, Any]]:
    """Translate LangChain messages to the OpenAI chat-message shape.

    Pure and import-free (works on duck-typed messages) so the mapping
    rules are unit-testable without LangChain: system/human map to their
    roles, an AI message carries its tool calls re-serialized to the
    OpenAI function shape, and a tool message carries its
    ``tool_call_id``. Unknown message types map to ``user`` — visible in
    the transcript rather than silently dropped.
    """
    payload: list[dict[str, Any]] = []
    for message in messages:
        role = getattr(message, "type", "human")
        text = _message_text(message)
        if role == "system":
            payload.append({"role": "system", "content": text})
        elif role == "ai":
            entry: dict[str, Any] = {
                "role": "assistant",
                "content": text or None,
            }
            tool_calls = getattr(message, "tool_calls", None) or []
            if tool_calls:
                entry["tool_calls"] = [
                    {
                        "id": str(call.get("id", "")),
                        "type": "function",
                        "function": {
                            "name": str(call.get("name", "")),
                            "arguments": json.dumps(
                                call.get("args", {}) or {},
                                ensure_ascii=False,
                            ),
                        },
                    }
                    for call in tool_calls
                ]
            invalid_calls = getattr(message, "invalid_tool_calls", None) or []
            if invalid_calls:
                entry.setdefault("tool_calls", []).extend(
                    {
                        "id": str(call.get("id") or ""),
                        "type": "function",
                        "function": {
                            "name": str(call.get("name") or ""),
                            "arguments": str(call.get("args") or ""),
                        },
                    }
                    for call in invalid_calls
                )
            state = (getattr(message, "additional_kwargs", None) or {}).get(PROVIDER_STATE_KWARG)
            if state:
                entry[PROVIDER_STATE_FIELD] = state
            payload.append(entry)
        elif role == "tool":
            payload.append(
                {
                    "role": "tool",
                    "tool_call_id": str(
                        getattr(message, "tool_call_id", "") or ""
                    ),
                    "content": text,
                }
            )
        else:
            payload.append({"role": "user", "content": text})
    return payload


# The key under which a kernel model turn hands the bridge the tool-call ids of
# the whole thread (``request.model_settings``); the model's view may hold fewer.
THREAD_CALL_IDS = "inqtrix_thread_call_ids"


def used_call_ids(messages: list[Any]) -> set[str]:
    """The tool-call ids the given messages carry."""
    used: set[str] = set()
    for message in messages:
        for call in getattr(message, "tool_calls", None) or []:
            used.add(str(call.get("id") or ""))
        tool_call_id = getattr(message, "tool_call_id", None)
        if tool_call_id:
            used.add(str(tool_call_id))
    used.discard("")
    return used


def unique_call_ids(ids: list[str], *, used: set[str]) -> list[str]:
    """The ids of one turn's tool calls, each one new to the run's thread.

    Derived ids (questions to the user, canvas writes, interrupts) key on the
    tool-call id, so a provider that repeats an id (``call_0`` in two turns)
    would make the second call answer as the first. A repeated id gets the
    first free numeric suffix; a new id stays as the provider wrote it.
    *used* must hold the ids of the whole thread, also those a compaction
    moved out of the model's view.
    """
    taken = set(used)
    result: list[str] = []
    for call_id in ids:
        candidate = call_id
        suffix = 1
        while candidate in taken:
            candidate = f"{call_id}_{suffix}"
            suffix += 1
        taken.add(candidate)
        result.append(candidate)
    return result


def _message_text(message: Any) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            part.get("text", "") if isinstance(part, dict) else str(part)
            for part in content
        )
    return str(content)


def build_tool_chat_model(
    chat: ChatCall,
    *,
    stream: StreamCall | None = None,
    document_tools: Collection[str] = (),
) -> Any:
    """Wrap the awaited chat turn *chat* as a tool-calling LangChain ``BaseChatModel``.

    The model runs only awaited (``ainvoke``, ``astream``): the kernel's graph
    runs on the process loop.

    Args:
        chat: Sends one turn; a provider without native tool calls raises its
            loud ``NotImplementedError``, never an empty answer.
        stream: Sends the same turn as a stream; with it the model streams
            whenever LangChain asks for a stream, without it never.
        document_tools: The tools whose call writes a document: from the first
            part of such a call the turn's progress says that the model writes a
            document (stage ``writing_document``), never which tool.

    Raises:
        RuntimeError: LangChain is not installed (missing ``agent``
            extra).
    """
    try:
        from langchain_core.language_models.chat_models import BaseChatModel
        from langchain_core.exceptions import ContextOverflowError
        from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
        from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
        from langchain_core.utils.function_calling import (
            convert_to_openai_tool,
        )
    except ImportError as exc:  # pragma: no cover - env-dependent
        raise RuntimeError(AGENT_EXTRA_HINT) from exc
    from inqtrix.harness.progress import current_progress
    from inqtrix.harness.runtime.middleware.model_turn import WRITING_DOCUMENT_STAGE

    def context_overflow(exc: Exception) -> AgentModelCapacityError:
        return AgentModelCapacityError(
            KERNEL_MODEL_IDENTIFIER,
            "llm_chat",
            "Provider rejected the input context size.",
            reason=ModelCapacityReason.CONTEXT_WINDOW,
            original=exc,
        )

    def empty_turn(model: str) -> AgentStructuredOutputError:
        return AgentStructuredOutputError(
            model or KERNEL_MODEL_IDENTIFIER,
            "chat_turn",
            "Provider returned neither text nor tool calls.",
        )

    def thread_call_ids(messages: list[BaseMessage], kwargs: dict[str, Any]) -> set[str]:
        return used_call_ids(messages) | frozenset(kwargs.get(THREAD_CALL_IDS) or ())

    class _InqtrixToolChatModel(BaseChatModel):
        """Tool-calling LangChain adapter over one ``LLMProvider``."""

        @property
        def _llm_type(self) -> str:
            return "inqtrix-kernel-tool-bridge"

        def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
            formatted = [convert_to_openai_tool(tool) for tool in tools]
            return self.bind(tools=formatted, **kwargs)

        def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
            raise NotImplementedError("The kernel's model runs only awaited, on the process loop.")

        async def _agenerate(
            self,
            messages: list[BaseMessage],
            stop: list[str] | None = None,
            run_manager: Any = None,
            **kwargs: Any,
        ) -> ChatResult:
            tool_choice = provider_tool_choice(kwargs.get("tool_choice"))
            try:
                turn = await chat(
                    messages_to_openai(list(messages)),
                    tools=kwargs.get("tools") or None,
                    tool_choice=tool_choice,
                )
            except ContextOverflowError as exc:
                raise context_overflow(exc) from exc
            if not turn.text.strip() and not turn.tool_calls:
                raise empty_turn(turn.model)
            call_ids = unique_call_ids(
                [call.id for call in turn.tool_calls], used=thread_call_ids(messages, kwargs)
            )
            message = AIMessage(
                content=turn.text,
                tool_calls=[
                    {
                        "id": call_id,
                        "name": call.name,
                        "args": dict(call.arguments),
                        "type": "tool_call",
                    }
                    for call_id, call in zip(call_ids, turn.tool_calls)
                ],
                response_metadata={
                    "finish_reason": turn.finish_reason,
                    "model_name": turn.model,
                },
                usage_metadata=turn_usage_metadata(turn),
                additional_kwargs=(
                    {PROVIDER_STATE_KWARG: turn.provider_state} if turn.provider_state else {}
                ),
            )
            return ChatResult(
                generations=[ChatGeneration(message=message)]
            )

    if stream is None:
        return _InqtrixToolChatModel()

    class _InqtrixStreamingToolChatModel(_InqtrixToolChatModel):
        """The same bridge over the model's stream: the turn's text as it is written, the rest in one last part."""

        async def _astream(
            self,
            messages: list[BaseMessage],
            stop: list[str] | None = None,
            run_manager: Any = None,
            **kwargs: Any,
        ) -> AsyncIterator[ChatGenerationChunk]:
            tool_choice = provider_tool_choice(kwargs.get("tool_choice"))
            assembler = ReplyAssembler()
            begun: set[str] = set()
            try:
                async with aclosing(
                    stream(messages_to_openai(list(messages)), tools=kwargs.get("tools") or None, tool_choice=tool_choice)
                ) as deltas:
                    async for delta in deltas:
                        assembler.add(delta)
                        if delta.kind == "text" and delta.text:
                            yield ChatGenerationChunk(message=AIMessageChunk(content=delta.text))
                        elif delta.kind == "tool_call" and delta.call_id not in begun:
                            begun.add(delta.call_id)
                            reporter = current_progress()
                            if delta.name in document_tools and reporter is not None:
                                # The turn writes a document: its progress says so, the tool stays unnamed.
                                reporter.update(stage=WRITING_DOCUMENT_STAGE)
                reply = assembler.reply()
            except ContextOverflowError as exc:
                raise context_overflow(exc) from exc
            if not reply.text.strip() and not reply.tool_calls:
                raise empty_turn(reply.model)
            call_ids = unique_call_ids(
                [call.call_id for call in reply.tool_calls], used=thread_call_ids(messages, kwargs)
            )
            # The turn's calls, its usage, its finish and the provider's state go in the last part only:
            # LangChain adds up every part, and a usage or a state in two parts would count twice.
            yield ChatGenerationChunk(
                message=AIMessageChunk(
                    content="",
                    tool_call_chunks=[
                        {
                            "name": call.name,
                            "args": json.dumps(dict(call.arguments), ensure_ascii=False),
                            "id": call_id,
                            "index": index,
                            "type": "tool_call_chunk",
                        }
                        for index, (call_id, call) in enumerate(zip(call_ids, reply.tool_calls))
                    ],
                    response_metadata={"finish_reason": reply.finish_reason, "model_name": reply.model},
                    usage_metadata=turn_usage_metadata(reply),
                    additional_kwargs=(
                        {PROVIDER_STATE_KWARG: dict(reply.provider_state)} if reply.provider_state else {}
                    ),
                    chunk_position="last",
                )
            )

    return _InqtrixStreamingToolChatModel()
