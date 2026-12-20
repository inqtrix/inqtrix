"""Bedrock streams a chat turn over ConverseStream: read on the provider lane, delivered as the parts of the turn.

A ``bedrock-runtime`` client validates each request against the botocore service model. Each
scripted event is validated against the shape of the stream's events (``_StreamWire`` in
``tests/providers/test_native_tool_calls_bedrock.py``). The shared cases of the stream contract come from
``tests/providers/_stream_contract.py``.
"""

from __future__ import annotations

import base64
import threading
import time
from contextlib import aclosing
from typing import Any

import pytest

from inqtrix import aio
from inqtrix.exceptions import AgentRateLimited, BedrockAPIError
from inqtrix.harness.contracts.errors import (
    AgentRequiredToolCallMissing,
    AgentStructuredOutputError,
    StreamInterrupted,
)
from inqtrix.harness.contracts.model import ModelDelta
from inqtrix.providers import base as provider_base
from inqtrix.providers.attempts import IncompleteStreamError, bind_attempt_observer
from tests._process_loop import run_on_configured_loop
from tests.providers._stream_contract import (
    AttemptRecorder,
    assemble,
    assert_the_stream_assembles_to_the_block_reply,
    collect,
)
from tests.providers.test_native_tool_calls_bedrock import (
    OPUS_5_5,
    REASONING,
    REDACTED,
    TOOLS,
    _conversation,
    _converse_events,
    _Events,
    _llm,
    _response,
    _stream_exception,
    _StreamWire,
    _text,
    _tool_use,
    _Wire,
)

pytestmark = pytest.mark.usefixtures("standalone_provider_calls")


_CACHED_USAGE = {
    "inputTokens": 120,
    "outputTokens": 30,
    "totalTokens": 240,
    "cacheReadInputTokens": 80,
    "cacheWriteInputTokens": 10,
}


@pytest.fixture()
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(provider_base, "_retry_delay_seconds", lambda *_args: 0.0)


@pytest.mark.parametrize(
    "content",
    [
        pytest.param((_text("Die Haftung folgt aus § 280 BGB."),), id="text"),
        pytest.param(
            (_text("Ich prüfe "), REASONING, _text("die Quelle."), _tool_use(arguments={"q": "Haftung für Mängel"})),
            id="reasoning_between_texts_before_a_call",
        ),
        pytest.param(
            (REDACTED, _tool_use(), _tool_use("tooluse_02", arguments={"q": "Vertrag"})),
            id="redacted_reasoning_before_two_calls",
        ),
    ],
)
@pytest.mark.asyncio
async def test_a_stream_assembles_to_the_reply_of_converse(
    monkeypatch: pytest.MonkeyPatch, content: tuple[dict[str, Any], ...]
) -> None:
    """Text around a reasoning block, a call whose input came in three parts, redacted reasoning, the cache
    usage: the stream adds up to the reply Converse gives for the same answer, and both send one request."""
    calls = any("toolUse" in block for block in content)
    response = {**_response(*content, stop_reason="tool_use" if calls else "end_turn"), "usage": _CACHED_USAGE}
    llm = _llm()
    wire = _StreamWire(monkeypatch, llm, streams=[_Events(*_converse_events(response))], answers=[response])

    await assert_the_stream_assembles_to_the_block_reply(llm, _conversation(), tools=TOOLS, reasoning_effort="high")

    [(streamed, stream_request), (answered, request)] = wire.requests
    assert (streamed, answered, stream_request) == ("ConverseStream", "Converse", request)
    assert llm.supports_streaming() is True


@pytest.mark.parametrize(
    ("model", "answer", "options", "refused"),
    [
        (None, _response(_text("Teil"), stop_reason="guardrail_intervened"), {}, AgentStructuredOutputError),
        (
            OPUS_5_5,
            _response(_text("Die Antwort lautet a."), stop_reason="end_turn"),
            {"tool_choice": "required"},
            AgentRequiredToolCallMissing,
        ),
    ],
    ids=["guardrail", "required_call_missing"],
)
@pytest.mark.asyncio
async def test_a_stream_refuses_what_converse_refuses(
    monkeypatch: pytest.MonkeyPatch,
    model: str | None,
    answer: dict[str, Any],
    options: dict[str, Any],
    refused: type[Exception],
) -> None:
    """An answer Converse refuses, the stream refuses with the same error once it has read it whole; its
    usage went out before, so the call is still billed."""
    llm = _llm(model) if model else _llm()
    _StreamWire(monkeypatch, llm, streams=[_Events(*_converse_events(answer))], answers=[answer])
    received: list[ModelDelta] = []

    with pytest.raises(refused) as from_stream:
        async with aclosing(llm.astream_chat(_conversation(), tools=TOOLS, **options)) as deltas:
            async for delta in deltas:
                received.append(delta)
    with pytest.raises(refused) as from_block:
        await llm.achat(_conversation(), tools=TOOLS, **options)

    assert str(from_stream.value) == str(from_block.value)
    assert received[-1].kind == "usage"


@pytest.mark.parametrize(
    ("reasoning_block", "stored"),
    [
        (REASONING, REASONING),
        (REDACTED, {"reasoningContent": {"redactedContent": base64.b64encode(b"\x01\x02verdeckt").decode("ascii")}}),
    ],
    ids=["reasoning_text", "redacted_content"],
)
@pytest.mark.asyncio
async def test_reasoning_content_becomes_one_state_block(
    monkeypatch: pytest.MonkeyPatch, reasoning_block: dict[str, Any], stored: dict[str, Any]
) -> None:
    """Reasoning arrives in parts, its signature after its text, and none of it becomes text. The block goes
    out once, complete, as a block of the provider's state as soon as it ends, before the answer that
    follows it; the usage and the finish come last."""
    llm = _llm()
    answer = _response(reasoning_block, _text("Die Quelle sagt ja."), stop_reason="end_turn")
    _StreamWire(monkeypatch, llm, streams=[_Events(*_converse_events(answer))])

    deltas = await collect(llm.astream_chat(_conversation()))

    kinds = [delta.kind for delta in deltas]
    assert "".join(delta.text for delta in deltas) == "Die Quelle sagt ja."
    assert [delta.block.content for delta in deltas if delta.block is not None] == [
        stored,
        {"text": "Die Quelle sagt ja."},
    ]
    assert kinds.index("block_end") < kinds.index("text")
    assert kinds[-2:] == ["usage", "finish"]


def _status_of(error: BaseException) -> tuple[Any, ...]:
    """What a caller learns of a failed call: the error's type, and the code, message and status behind it."""
    original = error.original  # type: ignore[attr-defined]
    return (
        type(error),
        type(original).__name__,
        original.response.get("Error"),
        original.response.get("ResponseMetadata", {}).get("HTTPStatusCode"),
    )


@pytest.mark.parametrize(
    ("member", "code", "status", "raised"),
    [
        ("validationException", "ValidationException", 400, BedrockAPIError),
        ("throttlingException", "ThrottlingException", 429, AgentRateLimited),
    ],
)
@pytest.mark.asyncio
async def test_a_stream_exception_is_the_status_error(
    monkeypatch: pytest.MonkeyPatch,
    standalone_provider_calls,
    member: str,
    code: str,
    status: int,
    raised: type[Exception],
) -> None:
    """An exception event after HTTP 200 raises what its code raises as an HTTP status: the error of the block
    path for the same failure, after as many requests."""
    from inqtrix.harness import InMemoryCapacityGate

    monkeypatch.setattr(provider_base, "_retry_delay_seconds", lambda attempt, *_args: 0.0 if attempt < 2 else 3600.0)
    message = "Bedrock could not serve the request."
    streamed = _llm()
    stream_wire = _StreamWire(
        monkeypatch,
        streamed,
        streams=[_Events({"messageStart": {"role": "assistant"}}, end=_stream_exception(member, message)) for _ in range(3)],
    )
    block = _llm()
    block_wire = _Wire(monkeypatch, block, [])
    for _ in range(3):
        block_wire.stubber.add_client_error("converse", code, message, status)

    stream_attempts, block_attempts = AttemptRecorder(), AttemptRecorder()
    with bind_attempt_observer(stream_attempts), pytest.raises(raised) as from_stream:
        await collect(streamed.astream_chat(_conversation()))
    # Compare independent deployments. The last stream refusal pauses its deployment.
    standalone_provider_calls.capacity = InMemoryCapacityGate({})
    with bind_attempt_observer(block_attempts), pytest.raises(raised) as from_block:
        await block.achat(_conversation())

    assert [item.sent for item in stream_attempts.outcomes] == [True] * len(stream_wire.requests)
    assert [item.sent for item in block_attempts.outcomes] == [status != 429] * len(block_wire.requests)

    assert _status_of(from_stream.value) == _status_of(from_block.value)
    assert len(stream_wire.requests) == len(block_wire.requests)


@pytest.mark.asyncio
async def test_a_stream_without_message_stop_is_incomplete(monkeypatch: pytest.MonkeyPatch, no_backoff: None) -> None:
    """A stream that ends before its messageStop, at its end or because a read broke, is incomplete: sent again
    before a part reached the caller, interrupted after one, either way with an unknown receipt. A turn that
    stopped at its output limit is complete."""
    answer = _converse_events(_response(_text("Antwort."), stop_reason="end_turn"))
    llm = _llm()
    _StreamWire(
        monkeypatch,
        llm,
        streams=[
            _Events(*answer[:1]),
            _Events(*answer),
            _Events(*answer[:3]),
            _Events(*answer[:2], end=ConnectionResetError("Connection reset by peer")),
            _Events(*_converse_events(_response(_text("Bis hier"), stop_reason="max_tokens"))),
        ],
    )

    seen = AttemptRecorder()
    with bind_attempt_observer(seen):
        reply = await assemble(llm.astream_chat(_conversation()))
    assert (reply.text, seen.statuses) == ("Antwort.", ["unknown", "ok"])

    interruptions = []
    for _ in range(2):
        seen = AttemptRecorder()
        with bind_attempt_observer(seen), pytest.raises(StreamInterrupted) as interrupted:
            await collect(llm.astream_chat(_conversation()))
        cause = interrupted.value.__cause__
        interruptions.append((seen.statuses, type(cause), type(cause.__cause__)))
    assert interruptions == [
        (["unknown"], IncompleteStreamError, type(None)),
        (["unknown"], IncompleteStreamError, ConnectionResetError),
    ]

    seen = AttemptRecorder()
    with bind_attempt_observer(seen):
        limited = await assemble(llm.astream_chat(_conversation()))
    assert (limited.text, limited.finish_reason, seen.statuses) == ("Bis hier", "length", ["ok"])


@pytest.mark.usefixtures("loop_guard")
def test_events_reach_the_loop_in_order_through_the_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    """boto3 reads a stream on a thread of the provider lane, and a read waits for as long as the model takes;
    each event crosses to the loop through a queue, in order, and the loop never waits for a read (the loop
    guard fails a step that holds it up). Closing the stream ends the wait at once: the thread reads no
    further event and closes the response as soon as its read returns.

    The loop is built under the guard, so the test runs it itself.
    """
    gate = threading.Event()
    slow = _Events(
        *_converse_events(_response(_text("Eins zwei drei."), stop_reason="end_turn")),
        before=lambda _index: time.sleep(0.08),
    )
    held = _Events(
        *_converse_events(_response(_text("Erst dann."), stop_reason="end_turn")),
        before=lambda index: index == 2 and gate.wait(5),
    )
    llm = _llm()
    _StreamWire(monkeypatch, llm, streams=[slow, held])

    async def read_then_close() -> tuple[list[ModelDelta], ModelDelta, float]:
        whole = await collect(llm.astream_chat(_conversation()))
        stream = llm.astream_chat(_conversation())
        first = await anext(stream)
        started = time.monotonic()
        await stream.aclose()
        return whole, first, time.monotonic() - started

    whole, first, closing = run_on_configured_loop(read_then_close())
    closed_while_its_read_waited = held.closed.is_set()
    gate.set()

    assert [delta.text for delta in whole if delta.kind == "text"] == ["Eins ", "zwei ", "drei."]
    assert all(name.startswith(f"inqtrix-{aio.PROVIDER_LANE}") for name in slow.threads)
    assert (first.text, closing < 0.5, closed_while_its_read_waited) == ("Erst", True, False)
    assert held.closed.wait(2)
    assert len(held.threads) == 3
