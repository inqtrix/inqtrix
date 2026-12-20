"""The Azure adapter streams a chat turn over the Responses API while the model writes.

Answer text and the arguments of each tool call arrive as the model writes them. Reasoning, its
summaries included, never becomes text: it comes back once as a block of the provider's state, in
the order of the answer's output items. The closing event says how the answer ended; a stream that
ends without one is incomplete. A model on Chat Completions answers in one block. Every answer here
goes through the SDK's own ``httpx2`` stack (``tests/providers/_sdk_transport.py``) and adds up to
the turn of the block path (``tests/providers/_stream_contract.py``).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx
import httpx2
import openai
import pytest

from inqtrix.exceptions import AzureOpenAIAPIError
from inqtrix.harness.contracts.errors import StreamInterrupted
from inqtrix.harness.contracts.model import PROVIDER_STATE_FIELD, ModelDelta, UsageBlock
from inqtrix.providers import _openai_rules
from inqtrix.providers import base as provider_base
from inqtrix.providers.attempts import IncompleteStreamError, bind_attempt_observer, observe_retries
from inqtrix.providers.azure import AzureOpenAILLM
from inqtrix.providers.gateway import reply_from_turn
from tests.providers._sdk_transport import sdk_async_client
from tests.providers._stream_contract import (
    AttemptRecorder,
    assembled,
    assert_the_stream_assembles_to_the_block_reply,
    collect,
)

pytestmark = pytest.mark.usefixtures("standalone_provider_calls")


_MODEL = "gpt-6.1-terra"
_LIMIT_SECONDS = 5.0
_MESSAGES = ({"role": "user", "content": "Wie ist das Wetter in Berlin?"},)
_TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Return the current weather for a city.",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
    },
}
_SECRET = "SUMMARY-SENTINEL-4417"
_USAGE = {
    "input_tokens": 12,
    "input_tokens_details": {"cached_tokens": 2},
    "output_tokens": 7,
    "output_tokens_details": {"reasoning_tokens": 4},
    "total_tokens": 19,
}
_REASONING = {"id": "rs_1", "type": "reasoning", "summary": [], "encrypted_content": "enc-1"}


def _message(text: str, *, item_id: str = "msg_1", phase: str | None = None) -> dict[str, Any]:
    message: dict[str, Any] = {
        "id": item_id,
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }
    if phase is not None:
        message["phase"] = phase
    return message


def _call(arguments: str = '{"city": "Berlin"}') -> dict[str, Any]:
    return {
        "id": "fc_1",
        "type": "function_call",
        "status": "completed",
        "call_id": "call_1",
        "name": "get_weather",
        "arguments": arguments,
    }


def _response(
    *output: dict[str, Any],
    status: str = "completed",
    reason: str | None = None,
    error: dict[str, Any] | None = None,
    usage: dict[str, Any] | None = _USAGE,
) -> dict[str, Any]:
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 1,
        "model": "gpt-6.1-terra-2026-10-26",
        "status": status,
        "output": list(output),
        "usage": usage,
        "incomplete_details": {"reason": reason} if reason else None,
        "error": error,
    }


def _failed(code: str, message: str) -> dict[str, Any]:
    return _response(status="failed", error={"code": code, "message": message}, usage=None)


def _created() -> dict[str, Any]:
    return {"type": "response.created", "response": _response(status="in_progress", usage=None)}


def _added(index: int, item: dict[str, Any]) -> dict[str, Any]:
    """An output item as it opens: reasoning without its content, a message without its text, a call without
    its arguments."""
    opened = {**item, "status": "in_progress"}
    if item["type"] == "reasoning":
        opened = {"id": item["id"], "type": "reasoning", "summary": []}
    elif item["type"] == "message":
        opened["content"] = []
    elif item["type"] == "function_call":
        opened["arguments"] = ""
    return {"type": "response.output_item.added", "output_index": index, "item": opened}


def _done(index: int, item: dict[str, Any]) -> dict[str, Any]:
    return {"type": "response.output_item.done", "output_index": index, "item": item}


def _text(index: int, delta: str, *, item_id: str = "msg_1") -> dict[str, Any]:
    return {
        "type": "response.output_text.delta",
        "item_id": item_id,
        "output_index": index,
        "content_index": 0,
        "delta": delta,
        "logprobs": [],
    }


def _arguments(index: int, delta: str) -> dict[str, Any]:
    return {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "output_index": index, "delta": delta}


def _closing(kind: str, response: dict[str, Any]) -> dict[str, Any]:
    return {"type": kind, "response": response}


def _error(code: str, message: str) -> dict[str, Any]:
    return {"type": "error", "code": code, "message": message, "param": None}


def _answer(text: str) -> list[dict[str, Any]]:
    """The events of an answer of one message, its text in one delta."""
    message = _message(text)
    return [_created(), _added(0, message), _text(0, text), _done(0, message), _closing("response.completed", _response(message))]


def _sse(*events: dict[str, Any]) -> list[bytes]:
    """The server-sent events of a streamed answer, one chunk each, numbered in order."""
    return [
        f"event: {event['type']}\ndata: {json.dumps({**event, 'sequence_number': number})}\n\n".encode()
        for number, event in enumerate(events)
    ]


class _Body(httpx2.AsyncByteStream):
    """A streamed answer on ``httpx2``: chunks go out in order, an exception breaks the transport there, ``None``
    stalls it. ``closed`` says whether the client closed it."""

    def __init__(self, parts: Sequence[bytes | BaseException | None]) -> None:
        self.parts = parts
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for part in self.parts:
            if part is None:
                await asyncio.Event().wait()
            elif isinstance(part, BaseException):
                raise part
            else:
                yield part

    async def aclose(self) -> None:
        self.closed = True


class _Server:
    """Answers the requests of one test in order and keeps the body of each: a ``_Body`` streams, a dict is a
    whole answer. A request whose form does not fit its answer gets a 400 that says so."""

    def __init__(self, *answers: _Body | dict[str, Any]) -> None:
        self.answers = list(answers)
        self.sent: list[dict[str, Any]] = []

    def __call__(self, request: Any) -> Any:
        body = json.loads(request.content)
        self.sent.append(body)
        answer = self.answers.pop(0)
        if isinstance(answer, _Body) is not bool(body.get("stream")):
            return httpx.Response(
                400, json={"error": {"code": "unexpected_form", "message": f"stream={body.get('stream')!r} for this answer"}}
            )
        if isinstance(answer, _Body):
            return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=answer)
        return httpx.Response(200, json=answer)


def _azure(server: _Server) -> AzureOpenAILLM:
    llm = AzureOpenAILLM(api_key="k", base_url="http://gateway.test/openai/v1/", default_model=_MODEL)
    llm._client_kwargs["http_client"] = sdk_async_client(server)
    return llm


async def _stream(llm: AzureOpenAILLM, messages: Sequence[dict[str, Any]] = _MESSAGES, **options: Any) -> list[ModelDelta]:
    async with asyncio.timeout(_LIMIT_SECONDS):
        return await collect(llm.astream_chat(list(messages), **{"model": _MODEL, **options}))


@pytest.fixture
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(provider_base, "_retry_delay_seconds", lambda *_args: 0.0)


_TURN = (_REASONING, _message("Ich prüfe das Wetter.", phase="commentary"), _call())


@pytest.mark.asyncio
async def test_responses_streams_events_and_keeps_reasoning_as_state() -> None:
    """Text and the arguments of a call arrive as the model writes them, the call's first part with its name.
    The reasoning comes once as a block of the provider's state, the message and the call after it in their
    order, then the usage of ``response.completed`` and the finish. The parts add up to the turn of the block
    path, and the next turn gives the reasoning back as the model wrote it."""
    reasoning, commentary, call = _TURN
    events = [
        _created(),
        _added(0, reasoning),
        _done(0, reasoning),
        _added(1, commentary),
        _text(1, "Ich prüfe "),
        _text(1, "das Wetter."),
        _done(1, commentary),
        _added(2, call),
        _arguments(2, '{"city":'),
        _arguments(2, ' "Ber'),
        _arguments(2, 'lin"}'),
        _done(2, call),
        _closing("response.completed", _response(*_TURN)),
    ]
    server = _Server(_Body(_sse(*events)), _response(*_TURN), _Body(_sse(*_answer("Sonnig."))))
    llm = _azure(server)

    deltas = await _stream(llm, tools=[_TOOL])
    async with asyncio.timeout(_LIMIT_SECONDS):
        block = reply_from_turn(await llm.achat(list(_MESSAGES), tools=[_TOOL], model=_MODEL))

    assert server.sent[0]["stream"] is True
    assert [
        (delta.kind, delta.text, delta.call_id, delta.name, delta.arguments_fragment)
        for delta in deltas
        if delta.kind in ("text", "tool_call")
    ] == [
        ("text", "Ich prüfe ", "", "", ""),
        ("text", "das Wetter.", "", "", ""),
        ("tool_call", "", "call_1", "get_weather", ""),
        ("tool_call", "", "call_1", "", '{"city":'),
        ("tool_call", "", "call_1", "", ' "Ber'),
        ("tool_call", "", "call_1", "", 'lin"}'),
    ]
    blocks = [delta.block for delta in deltas if delta.kind == "block_end"]
    assert [(block.provider, block.model) for block in blocks] == [("azure", _MODEL)] * 3
    assert [block.content["type"] for block in blocks] == ["reasoning", "message", "function_call"]
    assert blocks[0].content == _REASONING
    assert deltas[-2:] == [
        ModelDelta(kind="usage", usage=UsageBlock(input_tokens=12, output_tokens=7, cache_read_tokens=2, reasoning_tokens=4)),
        ModelDelta(kind="finish", finish_reason="tool_calls", model=_MODEL),
    ]
    reply = assembled(deltas)
    assert reply == block

    follow_up = [
        *_MESSAGES,
        {
            "role": "assistant",
            "content": reply.text,
            "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": "get_weather", "arguments": json.dumps({"city": "Berlin"})}}
            ],
            PROVIDER_STATE_FIELD: dict(reply.provider_state or {}),
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "Sonnig"},
    ]
    await _stream(llm, follow_up, tools=[_TOOL])

    assert server.sent[2]["input"][1] == _REASONING
    assert server.sent[2]["input"][1:4] == [block.content for block in blocks]


@pytest.mark.asyncio
async def test_reasoning_summaries_never_become_text() -> None:
    """A summary of the reasoning streams with the turn when the request asks for one, as summary deltas and as
    reasoning text: none of it reaches the answer text. The texts of two messages join as on the block path."""
    reasoning = {**_REASONING, "summary": [{"type": "summary_text", "text": _SECRET}]}
    first = _message("Es ist sonnig.", phase="commentary")
    second = _message("Morgen auch.", item_id="msg_2", phase="final_answer")
    summary = {"item_id": "rs_1", "output_index": 0, "summary_index": 0}
    events = [
        _created(),
        _added(0, reasoning),
        {"type": "response.reasoning_summary_part.added", **summary, "part": {"type": "summary_text", "text": ""}},
        {"type": "response.reasoning_summary_text.delta", **summary, "delta": _SECRET},
        {"type": "response.reasoning_summary_text.done", **summary, "text": _SECRET},
        {"type": "response.reasoning_text.delta", "item_id": "rs_1", "output_index": 0, "content_index": 0, "delta": _SECRET},
        _done(0, reasoning),
        _added(1, first),
        _text(1, "Es ist "),
        _text(1, "sonnig."),
        _done(1, first),
        _added(2, second),
        _text(2, "Morgen auch.", item_id="msg_2"),
        _done(2, second),
        _closing("response.completed", _response(reasoning, first, second)),
    ]
    llm = _azure(_Server(_Body(_sse(*events)), _response(reasoning, first, second)))

    async with asyncio.timeout(_LIMIT_SECONDS):
        reply = await assert_the_stream_assembles_to_the_block_reply(llm, list(_MESSAGES), model=_MODEL)

    assert reply.text == "Es ist sonnig.\n\nMorgen auch."


@pytest.mark.asyncio
async def test_an_error_event_after_200_is_the_status_error_with_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    """After its 200 the Responses API reports a failure as an event, ``response.failed`` or ``error``: each is
    the status error of its code, with the wait its message names as ``Retry-After``. Before a part it is sent
    again like the same failure over HTTP, after one it interrupts the turn, and one that is not transient is
    the adapter's error. None is taken for text or for the end of the answer."""
    waits: list[str | None] = []

    def wait(_attempt: int, retry_after: str | None = None) -> float:
        waits.append(retry_after)
        return 0.0

    monkeypatch.setattr(provider_base, "_retry_delay_seconds", wait)
    limited = _Body(_sse(_created(), _closing("response.failed", _failed("rate_limit_exceeded", "Rate limit reached. Please try again in 7s."))))
    broken = _Body(_sse(_created(), _error("server_error", "The server had an error. Please retry after 2 seconds.")))
    attempts = AttemptRecorder()
    with bind_attempt_observer(attempts), observe_retries("model") as retries:
        reply = assembled(await _stream(_azure(_Server(limited, broken, _Body(_sse(*_answer("Sonnig.")))))))

    assert reply.text == "Sonnig."
    assert [notice["status_code"] for notice in retries.notices()] == [429, 500]
    assert [item.sent for item in attempts.outcomes] == [True, True, True]
    assert attempts.outcomes[-1].usage.input_tokens is not None
    assert waits == ["7", "2"]

    message = _message("Halb")
    cut = _Body(_sse(_created(), _added(0, message), _text(0, "Halb"), _error("server_error", "The server had an error.")))
    with pytest.raises(StreamInterrupted) as interrupted:
        await _stream(_azure(_Server(cut)))

    assert isinstance(interrupted.value.__cause__, openai.InternalServerError)
    assert interrupted.value.__cause__.status_code == 500

    refused = _Body(_sse(_created(), _closing("response.failed", _failed("invalid_prompt", "The prompt was refused."))))
    with pytest.raises(AzureOpenAIAPIError) as caught:
        await _stream(_azure(_Server(refused)))

    assert caught.value.status_code == 400


@pytest.mark.asyncio
async def test_a_stream_without_its_closing_event_is_incomplete(no_backoff: None) -> None:
    """A Responses stream that ends before ``response.completed``, ``response.incomplete``, ``response.failed``
    or an ``error`` is incomplete: sent again while no part reached the caller, the turn interrupted after one,
    either way with an unknown receipt. ``response.incomplete`` itself ends the turn complete, with its reason."""
    cut = _Body(_sse(_created(), _added(0, _REASONING)))
    server = _Server(cut, _Body(_sse(*_answer("Sonnig."))))
    seen = AttemptRecorder()
    with bind_attempt_observer(seen):
        reply = assembled(await _stream(_azure(server)))

    assert (reply.text, seen.statuses, len(server.sent)) == ("Sonnig.", ["unknown", "ok"], 2)

    message = _message("Halb")
    late = _Body(_sse(_created(), _added(0, message), _text(0, "Halb")))
    server = _Server(late, _Body(_sse(*_answer("Neu."))))
    seen = AttemptRecorder()
    with bind_attempt_observer(seen), pytest.raises(StreamInterrupted) as interrupted:
        await _stream(_azure(server))

    assert (seen.statuses, len(server.sent)) == (["unknown"], 1)
    assert isinstance(interrupted.value.__cause__, IncompleteStreamError)

    message = _message("Bis hier")
    limited = _Body(_sse(
        _created(),
        _added(0, message),
        _text(0, "Bis hier"),
        _closing("response.incomplete", _response(message, status="incomplete", reason="max_output_tokens")),
    ))
    seen = AttemptRecorder()
    with bind_attempt_observer(seen):
        reply = assembled(await _stream(_azure(_Server(limited))))

    assert (reply.text, reply.finish_reason, seen.statuses) == ("Bis hier", "length", ["ok"])


@pytest.mark.asyncio
async def test_a_cancel_closes_the_httpx2_stream() -> None:
    """The caller stops reading in the middle of the answer and closes the stream: the SDK's response on
    ``httpx2`` is closed at once, and the attempt's receipt is unknown."""
    message = _message("Erst dann")
    body = _Body([*_sse(_created(), _added(0, message), _text(0, "Erst "), _text(0, "dann")), None])
    seen = AttemptRecorder()
    with bind_attempt_observer(seen):
        async with asyncio.timeout(_LIMIT_SECONDS):
            stream = _azure(_Server(body)).astream_chat(list(_MESSAGES), model=_MODEL)
            received = [await anext(stream), await anext(stream)]
            await stream.aclose()

    assert [delta.text for delta in received] == ["Erst ", "dann"]
    assert (body.closed, seen.statuses) == (True, ["unknown"])


@pytest.mark.asyncio
async def test_a_model_on_chat_completions_answers_its_stream_in_one_block(caplog: pytest.LogCaptureFixture) -> None:
    """Chat Completions has no answer stream here: the turn of a model without a card comes as one block once
    the model has finished, from a request that does not stream, and a warning names the model once. Only a
    model on the Responses API streams."""
    completion = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": "gpt-4o-2024-08-06",
        "choices": [{
            "index": 0,
            "finish_reason": "tool_calls",
            "message": {
                "role": "assistant",
                "content": "Ich prüfe das Wetter.",
                "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": "Berlin"}'}}],
            },
        }],
        "usage": {"prompt_tokens": 9, "completion_tokens": 5, "total_tokens": 14},
    }
    server = _Server(completion, completion, completion)
    llm = _azure(server)
    _openai_rules._warned.clear()
    with caplog.at_level(logging.WARNING):
        first = await _stream(llm, tools=[_TOOL], model="gpt-4o")
        second = await _stream(llm, tools=[_TOOL], model="gpt-4o")
    async with asyncio.timeout(_LIMIT_SECONDS):
        block = reply_from_turn(await llm.achat(list(_MESSAGES), tools=[_TOOL], model="gpt-4o"))
    _openai_rules._warned.clear()

    assert [delta.kind for delta in first] == ["text", "tool_call", "usage", "finish"]
    assert first == second
    assert assembled(first) == block
    assert [body["stream"] for body in server.sent] == [False, False, False]
    assert (llm.supports_streaming(model="gpt-4o"), llm.supports_streaming(model=_MODEL), llm.supports_streaming()) == (
        False,
        True,
        True,
    )
    # The words of the adapter's warning; a reword must be caught here.
    assert sum("arrive as one block" in record.getMessage() for record in caplog.records) == 1
