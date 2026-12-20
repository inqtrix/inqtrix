"""Shared cases of the model stream contract, for the gateway's tests and for every adapter's stream file.

A streamed chat turn adds up to the reply of the same turn on the block path
(:func:`assert_the_stream_assembles_to_the_block_reply`). :class:`ScriptedStreamProvider`
answers each request as a test scripted it (:class:`Request`) and sends it through the one
retry loop of the built-in adapters (:func:`~inqtrix.providers.attempts.stream_with_retries`),
so a gateway test exercises the loop the adapters use.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any

from inqtrix.constants import REASONING_TIMEOUT
from inqtrix.harness.contracts.model import (
    ModelDelta,
    ModelReply,
    ProviderStateBlock,
    ReplyAssembler,
    UsageBlock,
)
from inqtrix.providers.attempts import AttemptInfo, AttemptOutcome, stream_with_retries
from inqtrix.providers.base import ChatTurn, LLMProvider, _operation_deadline
from inqtrix.providers.gateway import reply_from_turn

MODEL = "gpt-6.1-terra"
PROVIDER = "scripted"


def text(value: str) -> ModelDelta:
    return ModelDelta(kind="text", text=value)


def call_part(call_id: str, fragment: str, *, name: str = "") -> ModelDelta:
    return ModelDelta(kind="tool_call", call_id=call_id, name=name, arguments_fragment=fragment)


def state_block(content: Any) -> ModelDelta:
    return ModelDelta(kind="block_end", block=ProviderStateBlock(provider=PROVIDER, model=MODEL, content=content))


def usage(input_tokens: int, output_tokens: int, **details: int) -> ModelDelta:
    return ModelDelta(kind="usage", usage=UsageBlock(input_tokens=input_tokens, output_tokens=output_tokens, **details))


def finish(reason: str = "stop") -> ModelDelta:
    return ModelDelta(kind="finish", finish_reason=reason, model=MODEL)


async def collect(stream: AsyncIterator[ModelDelta]) -> list[ModelDelta]:
    """Every delta of *stream*; the stream is closed afterwards, however it ended."""
    async with aclosing(stream) as deltas:
        return [delta async for delta in deltas]


def assembled(deltas: Iterable[ModelDelta]) -> ModelReply:
    assembler = ReplyAssembler()
    for delta in deltas:
        assembler.add(delta)
    return assembler.reply()


async def assemble(stream: AsyncIterator[ModelDelta]) -> ModelReply:
    return assembled(await collect(stream))


async def assert_the_stream_assembles_to_the_block_reply(llm: Any, messages: list[dict[str, Any]], **options: Any) -> ModelReply:
    """The stream of a turn adds up to the reply of the same turn on the block path: text, tool calls with
    their ids and arguments, the provider's state and the usage."""
    streamed = await assemble(llm.astream_chat(messages, **options))
    assert streamed == reply_from_turn(await llm.achat(messages, **options))
    return streamed


class AttemptRecorder:
    """An attempt observer that writes down how each attempt ended."""

    def __init__(self) -> None:
        self.outcomes: list[AttemptOutcome] = []

    def before_attempt(self, info: AttemptInfo) -> object:
        return None

    def after_attempt(self, ticket: object, outcome: AttemptOutcome) -> None:
        self.outcomes.append(outcome)

    @property
    def statuses(self) -> list[str]:
        return [outcome.status for outcome in self.outcomes]


@dataclass(eq=False)
class Request:
    """What the scripted provider answers to one request: its deltas, then how the request ends.

    Attributes:
        deltas: The deltas the request sends, in order.
        end: Raised once the deltas are sent; ``None`` ends the request complete.
        silent: Once the deltas are sent, the request says nothing more until it is stopped.
        pause: Seconds the request waits before each delta and before its end.
        sent_ns: When each delta left, as ``time.time_ns()``.
        closed: Whether the request's stream has ended, however it ended.
    """

    deltas: Sequence[ModelDelta] = ()
    end: BaseException | None = None
    silent: bool = False
    pause: float = 0.0
    sent_ns: list[int] = field(default_factory=list)
    closed: bool = False


class ScriptedStreamProvider(LLMProvider):
    """A provider whose requests answer as the test scripted them, sent through the one retry loop.

    *turn* is its answer on the block path (:meth:`achat`). Every stream it was asked for is kept in
    ``stream_calls`` as ``(messages, options)``, the model among the options.
    """

    manages_provider_attempts = True

    def __init__(self, *requests: Request, turn: ChatTurn | None = None) -> None:
        self.requests = list(requests)
        self.turn = turn
        self.stream_calls: list[tuple[list[dict[str, Any]], dict[str, Any]]] = []
        self.chat_calls: list[tuple[list[dict[str, Any]], dict[str, Any]]] = []

    def complete(self, prompt: str, **_options: Any) -> str:
        raise NotImplementedError("The scripted provider only chats.")

    def is_available(self) -> bool:
        return True

    def supports_tool_calls(self, *, model: str | None = None) -> bool:
        return True

    def supports_streaming(self, *, model: str | None = None) -> bool:
        return True

    async def achat(self, messages: list[dict[str, Any]], **options: Any) -> ChatTurn:
        self.chat_calls.append((messages, options))
        assert self.turn is not None, "the test scripted no block answer"
        return self.turn

    def astream_chat(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        timeout: float = REASONING_TIMEOUT,
        deadline: float | None = None,
        **options: Any,
    ) -> AsyncIterator[ModelDelta]:
        self.stream_calls.append((messages, {"model": model, "timeout": timeout, **options}))
        return stream_with_retries(
            self._request,
            provider_label="Scripted",
            model=model or MODEL,
            operation="chat",
            deadline=_operation_deadline(timeout, deadline),
            outer_deadline=deadline,
            timeout_label="Scripted call (chat)",
        )

    async def _request(self, _settlement: object) -> AsyncIterator[ModelDelta]:
        request = self.requests.pop(0)
        try:
            for delta in request.deltas:
                if request.pause:
                    await asyncio.sleep(request.pause)
                request.sent_ns.append(time.time_ns())
                yield delta
            if request.pause:
                await asyncio.sleep(request.pause)
            if request.silent:
                await asyncio.Event().wait()
            if request.end is not None:
                raise request.end
        finally:
            request.closed = True
