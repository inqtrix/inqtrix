"""Claude's turn in parts over the Messages API stream, held to the stream contract of every adapter.

The events follow the Messages API documentation on streaming (``message_start``, the content blocks
with their deltas, ``message_delta``, ``message_stop``, ``ping`` and ``error``). An ``httpx`` mock transport
serves the adapter's requests.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

import httpx
import pytest

from inqtrix.exceptions import AnthropicAPIError
from inqtrix.harness.contracts.errors import (
    AgentModelCapacityError,
    AgentToolArgumentsError,
    ModelCapacityReason,
    StreamInterrupted,
)
from inqtrix.providers import base as provider_base
from inqtrix.providers.anthropic import AnthropicLLM
from inqtrix.providers.attempts import IncompleteStreamError, bind_attempt_observer
from tests.providers._stream_contract import (
    AttemptRecorder,
    assemble,
    assert_the_stream_assembles_to_the_block_reply,
    collect,
)

pytestmark = pytest.mark.usefixtures("standalone_provider_calls")


MODEL = "claude-opus-4-6"
_SSE_HEADERS = {"content-type": "text/event-stream", "request-id": "req_stream"}
_MESSAGES = [
    {"role": "system", "content": "You are the research kernel."},
    {"role": "user", "content": "Wie stehen die Zölle?"},
]
_TOOLS = [{"type": "function", "function": {
    "name": "lookup",
    "description": "Look something up.",
    "parameters": {"type": "object", "properties": {"q": {"type": "string"}}},
}}]


def _sse(*events: dict[str, Any]) -> bytes:
    """The events as the Messages API sends them: each named, its JSON as data, then a blank line."""
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()


def _streamed(*events: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, headers=_SSE_HEADERS, content=_sse(*events))


def _message_start(**usage: int) -> dict[str, Any]:
    return {"type": "message_start", "message": {
        "id": "msg_01", "type": "message", "role": "assistant", "model": MODEL, "content": [],
        "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 12, "output_tokens": 1, **usage},
    }}


def _start(index: int, block: dict[str, Any]) -> dict[str, Any]:
    return {"type": "content_block_start", "index": index, "content_block": block}


def _delta(index: int, delta: dict[str, Any]) -> dict[str, Any]:
    return {"type": "content_block_delta", "index": index, "delta": delta}


def _stop(index: int) -> dict[str, Any]:
    return {"type": "content_block_stop", "index": index}


def _text(index: int, *parts: str) -> list[dict[str, Any]]:
    return [
        _start(index, {"type": "text", "text": ""}),
        *(_delta(index, {"type": "text_delta", "text": part}) for part in parts),
        _stop(index),
    ]


def _thinking(index: int, parts: Sequence[str], signature: str) -> list[dict[str, Any]]:
    return [
        _start(index, {"type": "thinking", "thinking": ""}),
        *(_delta(index, {"type": "thinking_delta", "thinking": part}) for part in parts),
        _delta(index, {"type": "signature_delta", "signature": signature}),
        _stop(index),
    ]


def _redacted(index: int, data: str) -> list[dict[str, Any]]:
    return [_start(index, {"type": "redacted_thinking", "data": data}), _stop(index)]


def _tool_use(index: int, call_id: str, name: str, *parts: str) -> list[dict[str, Any]]:
    return [
        _start(index, {"type": "tool_use", "id": call_id, "name": name, "input": {}}),
        *(_delta(index, {"type": "input_json_delta", "partial_json": part}) for part in parts),
        _stop(index),
    ]


def _end(stop_reason: str = "end_turn", output_tokens: int = 9) -> list[dict[str, Any]]:
    return [
        {"type": "message_delta", "delta": {"stop_reason": stop_reason, "stop_sequence": None}, "usage": {"output_tokens": output_tokens}},
        {"type": "message_stop"},
    ]


def _error(kind: str, message: str) -> dict[str, Any]:
    return {"type": "error", "error": {"type": kind, "message": message}}


class _Script:
    """Answers each request with the next scripted response and keeps the body each request sent."""

    def __init__(self, *answers: httpx.Response) -> None:
        self.answers = list(answers)
        self.sent: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(json.loads(request.content))
        return self.answers.pop(0)


def _llm(handler: Callable[[httpx.Request], httpx.Response]) -> AnthropicLLM:
    llm = AnthropicLLM(api_key="k", default_model=MODEL)
    llm._client_kwargs["transport"] = httpx.MockTransport(handler)
    return llm


@pytest.fixture()
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(provider_base, "_retry_delay_seconds", lambda *_args: 0.0)


_THOUGHT = {"type": "thinking", "thinking": "Erst die Zölle, dann die Frist.", "signature": "EqQBCkYIBRgCKkBsig=="}
_REDACTED = {"type": "redacted_thinking", "data": "EmwKAhgBEgy3va3pzix/LafPsn4aDFIT"}
_TURN_EVENTS = [
    _message_start(cache_read_input_tokens=100, cache_creation_input_tokens=8),
    *_text(0, "Ich suche "),
    {"type": "ping"},
    *_thinking(1, ["Erst die Zölle, ", "dann die Frist."], _THOUGHT["signature"]),
    *_redacted(2, _REDACTED["data"]),
    *_text(3, "zu", "erst."),
    *_tool_use(4, "toolu_01", "lookup", "", '{"q": ', '"Zölle ', '2026"}'),
    *_end("tool_use", 40),
]
_TURN = {
    "id": "msg_01", "type": "message", "role": "assistant", "model": MODEL,
    "content": [
        {"type": "text", "text": "Ich suche "},
        _THOUGHT,
        _REDACTED,
        {"type": "text", "text": "zuerst."},
        {"type": "tool_use", "id": "toolu_01", "name": "lookup", "input": {"q": "Zölle 2026"}},
    ],
    "stop_reason": "tool_use", "stop_sequence": None,
    "usage": {"input_tokens": 12, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 8, "output_tokens": 40},
}


@pytest.mark.asyncio
async def test_a_stream_assembles_to_the_reply_of_the_block_path() -> None:
    """Text on both sides of the thinking, redacted thinking, a call whose input came in parts, the cache in
    the usage: the stream adds up to the reply the block path gives, and the request is the block path's
    request with ``stream`` set."""
    sent: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        sent.append(payload)
        return _streamed(*_TURN_EVENTS) if payload.get("stream") else httpx.Response(200, json=_TURN)

    llm = _llm(answer)
    streamed = await assert_the_stream_assembles_to_the_block_reply(llm, _MESSAGES, tools=_TOOLS, reasoning_effort="high")

    assert streamed.provider_state["content"] == _TURN["content"]
    assert sent[0] == {**sent[1], "stream": True}
    assert llm.supports_streaming() is True


@pytest.mark.asyncio
async def test_thinking_and_signature_deltas_become_one_state_block() -> None:
    """Thinking, its signature and redacted thinking never reach the text: each goes on once, as a finished
    block, and the text keeps its own parts."""
    llm = _llm(_Script(_streamed(
        _message_start(),
        *_thinking(0, ["Erst die ", "Haftung."], "c2lnbmF0dXI="),
        *_redacted(1, "EmwKAhgB"),
        *_text(2, "Die ", "Antwort."),
        *_end(),
    )))

    deltas = await collect(llm.astream_chat(_MESSAGES, reasoning_effort="high"))

    assert [(delta.kind, delta.text, delta.block and delta.block.content) for delta in deltas] == [
        ("block_end", "", {"type": "thinking", "thinking": "Erst die Haftung.", "signature": "c2lnbmF0dXI="}),
        ("block_end", "", {"type": "redacted_thinking", "data": "EmwKAhgB"}),
        ("text", "Die ", None),
        ("text", "Antwort.", None),
        ("block_end", "", {"type": "text", "text": "Die Antwort."}),
        ("usage", "", None),
        ("finish", "", None),
    ]


@pytest.mark.asyncio
async def test_a_stream_without_message_stop_is_incomplete(no_backoff: None) -> None:
    """A stream that ends without ``message_stop`` is incomplete: cut while the model still thinks, nothing
    went on and the request is sent again; cut after text, the turn is interrupted. Either way the receipt
    is unknown. A turn that stopped at its output limit is complete."""
    thinking = _Script(
        _streamed(_message_start(), _start(0, {"type": "thinking", "thinking": ""}), _delta(0, {"type": "thinking_delta", "thinking": "Erst"})),
        _streamed(_message_start(), *_text(0, "Antwort."), *_end()),
    )
    seen = AttemptRecorder()
    with bind_attempt_observer(seen):
        reply = await assemble(_llm(thinking).astream_chat(_MESSAGES))

    assert (reply.text, seen.statuses, len(thinking.sent)) == ("Antwort.", ["unknown", "ok"], 2)

    cut = _Script(_streamed(_message_start(), _start(0, {"type": "text", "text": ""}), _delta(0, {"type": "text_delta", "text": "Halb"})))
    seen = AttemptRecorder()
    with bind_attempt_observer(seen), pytest.raises(StreamInterrupted) as interrupted:
        await collect(_llm(cut).astream_chat(_MESSAGES))

    assert (seen.statuses, len(cut.sent)) == (["unknown"], 1)
    assert isinstance(interrupted.value.__cause__, IncompleteStreamError)

    limited = _Script(_streamed(_message_start(), *_text(0, "Bis hier"), *_end("max_tokens")))
    seen = AttemptRecorder()
    with bind_attempt_observer(seen):
        reply = await assemble(_llm(limited).astream_chat(_MESSAGES))

    assert (reply.finish_reason, seen.statuses) == ("length", ["ok"])


@pytest.mark.asyncio
async def test_a_call_whose_streamed_input_does_not_parse_runs_no_call() -> None:
    """The output limit cut a call's JSON off while it streamed: as on the block path, the turn is refused
    with the hint to write less, never failed as a broken answer. Input that does not parse is refused
    too, never run as a call without arguments."""
    cut = _Script(_streamed(_message_start(), *_tool_use(0, "toolu_01", "lookup", '{"q": "Zöl'), *_end("max_tokens")))
    with pytest.raises(AgentToolArgumentsError) as refused:
        await collect(_llm(cut).astream_chat(_MESSAGES, tools=_TOOLS))

    assert "output limit" in refused.value.validation_errors[0]

    unreadable = _Script(_streamed(_message_start(), *_tool_use(0, "toolu_01", "lookup", '{"q": "Zöl'), *_end("tool_use")))
    with pytest.raises(AgentToolArgumentsError) as refused:
        await collect(_llm(unreadable).astream_chat(_MESSAGES, tools=_TOOLS))

    assert refused.value.validation_errors == ("The input of tool call toolu_01 is str; expected a JSON object.",)


class _OpenBody(httpx.AsyncByteStream):
    """A response body that sends its events and then stays open until its reader closes it."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self._data
        await asyncio.Event().wait()

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_a_cancel_closes_the_httpx_stream() -> None:
    """The reader stops after two parts and closes the stream: the close reaches the response, which would
    stay open otherwise, and the attempt's receipt is unknown."""
    body = _OpenBody(_sse(_message_start(), *_text(0, "Erst ", "dann")))
    llm = _llm(lambda request: httpx.Response(200, headers=_SSE_HEADERS, stream=body))
    seen = AttemptRecorder()

    with bind_attempt_observer(seen):
        stream = llm.astream_chat(_MESSAGES)
        async with asyncio.timeout(2):
            received = [await anext(stream), await anext(stream)]
        await stream.aclose()

    assert [delta.text for delta in received] == ["Erst ", "dann"]
    assert (body.closed, seen.statuses) == (True, ["unknown"])


@pytest.mark.asyncio
async def test_an_error_event_after_200_is_the_status_error_of_its_type() -> None:
    """An ``error`` event in a stream that began with 200 is the status error of its type: an overload after
    text interrupts the turn as a transient failure, and an invalid request fails as the API error with the
    stream's request-id, sent once."""
    overloaded = _Script(_streamed(_message_start(), *_text(0, "Halb"), _error("overloaded_error", "Overloaded")))
    with pytest.raises(StreamInterrupted) as interrupted:
        await collect(_llm(overloaded).astream_chat(_MESSAGES))

    cause = interrupted.value.__cause__
    assert isinstance(cause, httpx.HTTPStatusError)
    assert (cause.response.status_code, cause.response.json()["error"]["type"]) == (529, "overloaded_error")

    refused = _Script(_streamed(_message_start(), _error("invalid_request_error", "Bad request")))
    with pytest.raises(AnthropicAPIError) as failed:
        await collect(_llm(refused).astream_chat(_MESSAGES))

    error = failed.value
    assert (error.status_code, error.error_type, error.request_id, len(refused.sent)) == (
        400, "invalid_request_error", "req_stream", 1,
    )


@pytest.mark.asyncio
async def test_a_request_refused_before_its_stream_fails_as_on_the_block_path(no_backoff: None) -> None:
    """A request the API refuses with its status, before any event, fails as on the block path: a prompt
    over the context window is the capacity error the kernel compacts on, sent once."""
    too_long = _error("invalid_request_error", "prompt is too long: 210000 tokens > 200000 maximum")
    refused = _Script(*(httpx.Response(400, json=too_long) for _ in range(3)))
    with pytest.raises(AgentModelCapacityError) as failed:
        await collect(_llm(refused).astream_chat(_MESSAGES))

    assert (failed.value.reason, len(refused.sent)) == (ModelCapacityReason.CONTEXT_WINDOW, 1)


@pytest.mark.asyncio
async def test_an_accepted_stream_keeps_usage_even_before_the_first_text(no_backoff: None) -> None:
    seen = AttemptRecorder()
    limited = _streamed(_message_start(cache_read_input_tokens=5), _error("rate_limit_error", "busy"))
    wire = _Script(limited, _streamed(_message_start(), _error("invalid_request_error", "invalid")))
    with bind_attempt_observer(seen), pytest.raises(AnthropicAPIError):
        await collect(_llm(wire).astream_chat(_MESSAGES))
    first, second = seen.outcomes
    assert first.sent and second.sent
    assert (first.usage.input_tokens, first.usage.cache_read_tokens) == (17, 5)
    assert first.usage.output_tokens == 1 and not first.usage.output_final
    assert second.usage.input_tokens == 12
