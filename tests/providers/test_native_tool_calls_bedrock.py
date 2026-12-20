"""Bedrock tool calling through a real Converse client and botocore's own checks.

Every request goes through a ``bedrock-runtime`` client, so botocore
validates it against the Converse service model before the ``Stubber`` answers;
the ``Stubber`` validates each scripted answer against the same model. A streamed
turn goes through the same client (``_StreamWire``): its request is validated
the same way, and each scripted event against the shape of the stream's events.
"""

from __future__ import annotations

import base64
import copy
import json
import logging
import threading
from collections.abc import Callable, Iterator, Sequence
from typing import Any

import pytest
from botocore.awsrequest import AWSResponse
from botocore.exceptions import EventStreamError
from botocore.stub import Stubber
from botocore.validate import validate_parameters

from inqtrix.harness.contracts.errors import (
    AgentRequiredToolCallMissing,
    AgentStructuredOutputError,
    AgentToolArgumentsError,
)
from inqtrix.providers import _claude
from inqtrix.harness.contracts.model import PROVIDER_STATE_FIELD
from inqtrix.providers.bedrock import BedrockLLM
from inqtrix.providers.gateway import turn_from_reply
from tests._process_loop import run_on_configured_loop
from tests.providers._stream_contract import assemble

pytestmark = pytest.mark.usefixtures("standalone_provider_calls")


OPUS_4_6 = "eu.anthropic.claude-opus-4-6-v1:0"
OPUS_5_5 = "eu.anthropic.claude-opus-5-5-v1:0"
TOOLS = [
    {"type": "function", "function": {
        "name": "lookup",
        "description": "Look something up.",
        "parameters": {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]},
    }},
    {"type": "function", "function": {
        "name": "submit_result",
        "description": "Return the result.",
        "parameters": {"type": "object", "properties": {"answer": {"type": "string"}}},
    }},
]
REASONING = {"reasoningContent": {"reasoningText": {"text": "Erst die Quelle.", "signature": "EqQBCkYIBRgCKkBsig=="}}}
REDACTED = {"reasoningContent": {"redactedContent": b"\x01\x02verdeckt"}}


@pytest.fixture(autouse=True)
def _fresh_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_claude, "_warned", set())


def _response(*content: dict[str, Any], stop_reason: str = "tool_use") -> dict[str, Any]:
    return {
        "output": {"message": {"role": "assistant", "content": list(content)}},
        "stopReason": stop_reason,
        "usage": {"inputTokens": 120, "outputTokens": 30, "totalTokens": 150},
        "metrics": {"latencyMs": 400},
    }


def _tool_use(call_id: str = "tooluse_01", name: str = "lookup", arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"toolUse": {"toolUseId": call_id, "name": name, "input": arguments or {"q": "Haftung"}}}


def _text(text: str) -> dict[str, Any]:
    return {"text": text}


class _Wire:
    """Records each validated request; the Stubber answers with the next scripted response."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, llm: BedrockLLM, responses: list[dict[str, Any]]) -> None:
        self.requests: list[dict[str, Any]] = []
        # One client for every deadline rung, so no call leaves the stub.
        monkeypatch.setattr(llm, "_build_client", lambda read_timeout: llm._client)
        llm._clients_by_read_timeout.clear()
        llm._client.meta.events.register(
            "before-parameter-build.bedrock-runtime.Converse",
            lambda params, **_: self.requests.append(copy.deepcopy(params)),
        )
        self.stubber = Stubber(llm._client)
        for response in responses:
            self.stubber.add_response("converse", response)
        self.stubber.activate()


class _Events:
    """A scripted ConverseStream answer: its events in order, then the failure that ends it, if any.

    *before* runs on the reading thread before each event, with its index. The answer notes the
    thread that read each event and whether it was closed.
    """

    def __init__(
        self,
        *events: dict[str, Any],
        end: BaseException | None = None,
        before: Callable[[int], object] = lambda _index: None,
    ) -> None:
        self.events = list(events)
        self.end = end
        self.before = before
        self.threads: list[str] = []
        self.closed = threading.Event()

    def __iter__(self) -> Iterator[dict[str, Any]]:
        for index, event in enumerate(self.events):
            self.before(index)
            self.threads.append(threading.current_thread().name)
            yield event
        if self.end is not None:
            raise self.end

    def close(self) -> None:
        self.closed.set()


class _StreamWire:
    """Records each validated Converse and ConverseStream request; each gets the next scripted answer.

    The Stubber cannot script a stream: it validates an answer as one structure, and a stream is a
    sequence of them. Here a Converse answer is validated as the Stubber validates it, each event of a
    stream against the shape of the stream's events, and an exception event must name an exception of
    that shape.
    """

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        llm: BedrockLLM,
        *,
        streams: Sequence[_Events] = (),
        answers: Sequence[dict[str, Any]] = (),
    ) -> None:
        self.requests: list[tuple[str, dict[str, Any]]] = []
        client = llm._client
        # One client for every deadline rung, so no call leaves the wire.
        monkeypatch.setattr(llm, "_build_client", lambda read_timeout: client)
        llm._clients_by_read_timeout.clear()
        service = client.meta.service_model
        for answer in answers:
            validate_parameters(answer, service.operation_model("Converse").output_shape)
        shape = service.operation_model("ConverseStream").output_shape.members["stream"]
        for stream in streams:
            for event in stream.events:
                validate_parameters(event, shape)
            if isinstance(stream.end, EventStreamError):
                assert shape.members[stream.end.response["Error"]["Code"]].metadata.get("exception")
        self._answers: dict[str, list[Any]] = {"Converse": list(answers), "ConverseStream": list(streams)}
        for operation in self._answers:
            client.meta.events.register(f"before-parameter-build.bedrock-runtime.{operation}", self._record)
            client.meta.events.register(f"before-call.bedrock-runtime.{operation}", self._answer)

    def _record(self, params: dict[str, Any], model: Any, **_: Any) -> None:
        self.requests.append((model.name, copy.deepcopy(params)))

    def _answer(self, model: Any, **_: Any) -> tuple[AWSResponse, dict[str, Any]]:
        scripted = self._answers[model.name]
        assert scripted, f"No {model.name} answer was scripted."
        answer = scripted.pop(0)
        return AWSResponse(None, 200, {}, None), ({"stream": answer} if model.name == "ConverseStream" else answer)


def _parts(value: str) -> list[str]:
    """*value* in three parts, as a stream cuts it; a short one in fewer."""
    size = -(-len(value) // 3)
    return [value[start:start + size] for start in range(0, len(value), size)]


def _converse_events(response: dict[str, Any]) -> list[dict[str, Any]]:
    """The ConverseStream events Bedrock sends for *response*.

    Each block in parts between its start and its stop, a reasoning block's signature after its text,
    then the stop reason, and the usage last.
    """
    events: list[dict[str, Any]] = [{"messageStart": {"role": "assistant"}}]
    for index, block in enumerate(response["output"]["message"]["content"]):
        if "toolUse" in block:
            use = block["toolUse"]
            events.append({"contentBlockStart": {
                "start": {"toolUse": {"toolUseId": use["toolUseId"], "name": use["name"]}},
                "contentBlockIndex": index,
            }})
            deltas = [{"toolUse": {"input": part}} for part in _parts(json.dumps(use["input"], ensure_ascii=False))]
        elif "text" in block:
            deltas = [{"text": part} for part in _parts(block["text"])]
        elif "redactedContent" in block["reasoningContent"]:
            deltas = [{"reasoningContent": {"redactedContent": block["reasoningContent"]["redactedContent"]}}]
        else:
            reasoning = block["reasoningContent"]["reasoningText"]
            deltas = [{"reasoningContent": {"text": part}} for part in _parts(reasoning["text"])]
            deltas.append({"reasoningContent": {"signature": reasoning["signature"]}})
        events += [{"contentBlockDelta": {"delta": delta, "contentBlockIndex": index}} for delta in deltas]
        events.append({"contentBlockStop": {"contentBlockIndex": index}})
    events.append({"messageStop": {"stopReason": response["stopReason"]}})
    events.append({"metadata": {"usage": response["usage"], "metrics": {"latencyMs": response["metrics"]["latencyMs"]}}})
    return events


def _stream_exception(member: str, message: str) -> EventStreamError:
    """What botocore raises for an exception event of a stream: the event's member of the stream is its code."""
    return EventStreamError({"Error": {"Code": member, "Message": message}}, "ConverseStream")


def _llm(model: str = OPUS_4_6, **kwargs: Any) -> BedrockLLM:
    return BedrockLLM(region_name="eu-central-1", default_model=model, **kwargs)


def _conversation() -> list[dict[str, Any]]:
    return [
        {"role": "system", "content": "You are the research kernel."},
        {"role": "user", "content": "Was gilt für die Haftung?"},
    ]


def _assistant_from(turn: Any) -> dict[str, Any]:
    """The assistant message the kernel bridge builds from a turn."""
    message: dict[str, Any] = {
        "role": "assistant",
        "content": turn.text or None,
        "tool_calls": [
            {"id": call.id, "type": "function", "function": {"name": call.name, "arguments": json.dumps(call.arguments)}}
            for call in turn.tool_calls
        ],
    }
    if turn.provider_state:
        message[PROVIDER_STATE_FIELD] = turn.provider_state
    return message


def _after_lookup(first: Any) -> list[dict[str, Any]]:
    return [*_conversation(), _assistant_from(first), {"role": "tool", "tool_call_id": "tooluse_01", "content": "Ergebnis"}]


def test_the_conversation_takes_the_converse_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _llm()
    wire = _Wire(monkeypatch, llm, [_response(_tool_use(), _tool_use("tooluse_02", arguments={"q": "Vertrag"}))])

    turn = llm.chat(_conversation(), tools=TOOLS)

    request = wire.requests[0]
    assert request["system"] == [{"text": "You are the research kernel."}]
    assert request["messages"] == [{"role": "user", "content": [{"text": "Was gilt für die Haftung?"}]}]
    assert request["toolConfig"] == {"tools": [
        {"toolSpec": {
            "name": "lookup",
            "inputSchema": {"json": {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}},
            "description": "Look something up.",
        }},
        {"toolSpec": {
            "name": "submit_result",
            "inputSchema": {"json": {"type": "object", "properties": {"answer": {"type": "string"}}}},
            "description": "Return the result.",
        }},
    ]}
    assert [call.id for call in turn.tool_calls] == ["tooluse_01", "tooluse_02"]
    assert turn.tool_calls[1].arguments == {"q": "Vertrag"}
    assert turn.finish_reason == "tool_calls"
    assert (turn.prompt_tokens, turn.completion_tokens) == (120, 30)
    assert turn.provider_state is None


def test_a_tool_without_description_goes_without_one(monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _llm()
    wire = _Wire(monkeypatch, llm, [_response(_text("ok"), stop_reason="end_turn")])
    bare = {"type": "function", "function": {"name": "ping", "parameters": {"type": "object", "properties": {}}}}

    llm.chat(_conversation(), tools=[bare])

    assert wire.requests[0]["toolConfig"]["tools"] == [
        {"toolSpec": {"name": "ping", "inputSchema": {"json": {"type": "object", "properties": {}}}}}
    ]


def test_all_tool_results_of_a_turn_go_back_in_one_user_message(monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _llm()
    wire = _Wire(monkeypatch, llm, [
        _response(_tool_use(), _tool_use("tooluse_02")),
        _response(_text("Antwort."), stop_reason="end_turn"),
    ])
    first = llm.chat(_conversation(), tools=TOOLS)

    final = llm.chat([
        *_conversation(),
        _assistant_from(first),
        {"role": "tool", "tool_call_id": "tooluse_01", "content": "Ergebnis eins"},
        {"role": "tool", "tool_call_id": "tooluse_02", "content": "Ergebnis zwei"},
    ], tools=TOOLS)

    sent = wire.requests[1]["messages"]
    assert sent[1] == {"role": "assistant", "content": [_tool_use(), _tool_use("tooluse_02")]}
    assert sent[2] == {"role": "user", "content": [
        {"toolResult": {"toolUseId": "tooluse_01", "content": [{"text": "Ergebnis eins"}]}},
        {"toolResult": {"toolUseId": "tooluse_02", "content": [{"text": "Ergebnis zwei"}]}},
    ]}
    assert final.text == "Antwort."
    assert final.finish_reason == "stop"


def test_the_kernel_s_consecutive_user_messages_go_as_one_converse_message(monkeypatch: pytest.MonkeyPatch) -> None:
    """Converse wants user and assistant turns in turn: a skill text after the question and a
    hint after the tool results join the user message before them."""
    llm = _llm()
    wire = _Wire(monkeypatch, llm, [
        _response(_tool_use()),
        _response(_text("Antwort."), stop_reason="end_turn"),
    ])
    first = llm.chat([*_conversation(), {"role": "user", "content": "Skill: Haftung"}], tools=TOOLS)

    llm.chat([
        *_conversation(),
        {"role": "user", "content": "Skill: Haftung"},
        _assistant_from(first),
        {"role": "tool", "tool_call_id": "tooluse_01", "content": "Ergebnis"},
        {"role": "user", "content": "Hinweis: Quelle prüfen."},
    ], tools=TOOLS)

    for request in wire.requests:
        roles = [message["role"] for message in request["messages"]]
        assert all(left != right for left, right in zip(roles, roles[1:])), roles
    sent = wire.requests[1]["messages"]
    assert sent[0]["content"][-1] == {"text": "Skill: Haftung"}
    assert sent[2] == {"role": "user", "content": [
        {"toolResult": {"toolUseId": "tooluse_01", "content": [{"text": "Ergebnis"}]}},
        {"text": "Hinweis: Quelle prüfen."},
    ]}


@pytest.mark.parametrize("reasoning_block", [REASONING, REDACTED], ids=["reasoning_text", "redacted_content"])
def test_a_reasoning_block_goes_back_unchanged_with_its_tool_turn(
    monkeypatch: pytest.MonkeyPatch, reasoning_block: dict[str, Any]
) -> None:
    llm = _llm()
    wire = _Wire(monkeypatch, llm, [
        _response(reasoning_block, _tool_use()),
        _response(_text("Fertig."), stop_reason="end_turn"),
    ])
    first = llm.chat(_conversation(), tools=TOOLS, reasoning_effort="high")
    # A checkpoint holds the state, so it must be plain JSON.
    assert json.loads(json.dumps(first.provider_state)) == first.provider_state

    llm.chat(_after_lookup(first), tools=TOOLS, reasoning_effort="high")

    assert wire.requests[1]["messages"][1]["content"] == [reasoning_block, _tool_use()]


@pytest.mark.parametrize("reasoning_block", [REASONING, REDACTED], ids=["reasoning_text", "redacted_content"])
@pytest.mark.asyncio
async def test_a_streamed_reasoning_block_goes_back_unchanged_with_its_tool_turn(
    monkeypatch: pytest.MonkeyPatch, reasoning_block: dict[str, Any]
) -> None:
    """The stream puts the reasoning of a tool turn together from its parts; the next request sends it
    back byte for byte, in its place before the call."""
    llm = _llm()
    wire = _StreamWire(
        monkeypatch,
        llm,
        streams=[_Events(*_converse_events(_response(reasoning_block, _tool_use())))],
        answers=[_response(_text("Fertig."), stop_reason="end_turn")],
    )
    first = turn_from_reply(await assemble(llm.astream_chat(_conversation(), tools=TOOLS, reasoning_effort="high")))
    # A checkpoint holds the state, so it must be plain JSON.
    assert json.loads(json.dumps(first.provider_state)) == first.provider_state

    await llm.achat(_after_lookup(first), tools=TOOLS, reasoning_effort="high")

    [(streamed, _), (answered, sent)] = wire.requests
    assert (streamed, answered) == ("ConverseStream", "Converse")
    assert sent["messages"][1]["content"] == [reasoning_block, _tool_use()]


def test_redacted_reasoning_is_base64_text_in_the_provider_state(monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _llm()
    _Wire(monkeypatch, llm, [_response(REDACTED, _tool_use())])

    turn = llm.chat(_conversation(), tools=TOOLS)

    stored = turn.provider_state["content"][0]["reasoningContent"]["redactedContent"]
    assert base64.b64decode(stored) == b"\x01\x02verdeckt"


def test_a_turn_the_kernel_changed_keeps_its_reasoning_first(monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _llm()
    wire = _Wire(monkeypatch, llm, [_response(REASONING, _tool_use()), _response(_text("ok"), stop_reason="end_turn")])
    first = llm.chat(_conversation(), tools=TOOLS)
    changed = _assistant_from(first)
    changed["tool_calls"][0]["id"] = "tooluse_01_1"

    llm.chat([*_conversation(), changed, {"role": "tool", "tool_call_id": "tooluse_01_1", "content": "x"}], tools=TOOLS)

    assert wire.requests[1]["messages"][1]["content"] == [REASONING, _tool_use("tooluse_01_1")]


def test_an_interleaved_turn_goes_back_in_the_order_the_model_wrote_it(monkeypatch: pytest.MonkeyPatch) -> None:
    progress = {"reasoningContent": {"reasoningText": {"text": "Dann die Frist.", "signature": "c2lnLTI="}}}
    llm = _llm()
    wire = _Wire(monkeypatch, llm, [
        _response(REASONING, _tool_use(), progress, _tool_use("tooluse_02", arguments={"q": "Frist"})),
        _response(_text("ok"), stop_reason="end_turn"),
    ])
    first = llm.chat(_conversation(), tools=TOOLS)

    llm.chat([
        *_conversation(),
        _assistant_from(first),
        {"role": "tool", "tool_call_id": "tooluse_01", "content": "a"},
        {"role": "tool", "tool_call_id": "tooluse_02", "content": "b"},
    ], tools=TOOLS)

    assert wire.requests[1]["messages"][1]["content"] == [
        REASONING, _tool_use(), progress, _tool_use("tooluse_02", arguments={"q": "Frist"}),
    ]


def test_another_providers_state_never_reaches_bedrock(monkeypatch: pytest.MonkeyPatch) -> None:
    """A state goes back only to the adapter that wrote it, whatever its blocks look like."""
    llm = _llm()
    wire = _Wire(monkeypatch, llm, [_response(_text("ok"), stop_reason="end_turn")])
    foreign = {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": "tooluse_01", "type": "function", "function": {"name": "lookup", "arguments": "{\"q\": \"Haftung\"}"}}],
        PROVIDER_STATE_FIELD: {"provider": "anthropic", "model": "claude-opus-4-6", "content": [REASONING, _tool_use()]},
    }

    llm.chat([*_conversation(), foreign, {"role": "tool", "tool_call_id": "tooluse_01", "content": "x"}], tools=TOOLS)

    assert wire.requests[0]["messages"][1]["content"] == [_tool_use()]


def test_returned_reasoning_on_a_prefix_bound_model_asks_to_drop_a_changed_block(monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _llm(OPUS_5_5)
    wire = _Wire(monkeypatch, llm, [_response(REASONING, _tool_use()), _response(_text("ok"), stop_reason="end_turn")])
    first = llm.chat(_conversation(), tools=TOOLS)

    llm.chat(_after_lookup(first), tools=TOOLS)

    assert "additionalModelRequestFields" not in wire.requests[0]
    assert wire.requests[1]["additionalModelRequestFields"] == {
        "thinking": {"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}},
        "anthropic_beta": ["thinking-binding-controls-2026-08-01"],
    }


def test_returned_reasoning_on_a_model_without_prefix_binding_sends_no_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _llm()
    wire = _Wire(monkeypatch, llm, [_response(REASONING, _tool_use()), _response(_text("ok"), stop_reason="end_turn")])
    first = llm.chat(_conversation(), tools=TOOLS, reasoning_effort="high")

    llm.chat(_after_lookup(first), tools=TOOLS, reasoning_effort="high")

    assert wire.requests[1]["additionalModelRequestFields"] == {
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": "high"},
    }


def test_the_tool_choice_warning_names_configured_models_at_startup(caplog):
    _llm(selectable_models=[OPUS_4_6, OPUS_5_5])
    assert caplog.text.count("Converse has no tool_choice 'none'") == 2
    assert OPUS_4_6 in caplog.text and OPUS_5_5 in caplog.text


def test_tool_choice_none_becomes_auto_with_one_warning_per_model(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    llm = _llm()
    wire = _Wire(monkeypatch, llm, [
        _response(_text("ok"), stop_reason="end_turn"),
        _response(_text("ok"), stop_reason="end_turn"),
    ])

    with caplog.at_level(logging.WARNING):
        llm.chat(_conversation(), tools=TOOLS, tool_choice="none")
        llm.chat(_conversation(), tools=TOOLS, tool_choice="none")

    assert [request["toolConfig"]["toolChoice"] for request in wire.requests] == [{"auto": {}}, {"auto": {}}]
    assert caplog.text.count("Converse has no tool_choice 'none'") == 1


def test_a_required_tool_is_forced_where_the_model_allows_it(monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _llm()
    wire = _Wire(monkeypatch, llm, [_response(_tool_use(name="submit_result", arguments={"answer": "a"}))])

    llm.chat(_conversation(), tools=TOOLS, tool_choice="required", reasoning_effort="high")

    assert wire.requests[0]["toolConfig"]["toolChoice"] == {"any": {}}
    assert wire.requests[0]["system"] == [{"text": "You are the research kernel."}]


def test_a_model_that_rejects_forcing_gets_auto_and_an_instruction(monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _llm(OPUS_5_5)
    wire = _Wire(monkeypatch, llm, [_response(_tool_use(name="submit_result", arguments={"answer": "a"}))])

    turn = llm.chat(_conversation(), tools=TOOLS, tool_choice="required")

    request = wire.requests[0]
    assert request["toolConfig"]["toolChoice"] == {"auto": {}}
    first, instruction = request["system"]
    assert first == {"text": "You are the research kernel."}
    assert "lookup, submit_result" in instruction["text"]
    assert request["messages"] == [{"role": "user", "content": [{"text": "Was gilt für die Haftung?"}]}]
    assert turn.tool_calls[0].name == "submit_result"


def test_a_conversation_under_an_obligation_reaches_bedrock_append_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """The prefix of every returned reasoning block stays as it was in the next request."""
    llm = _llm(OPUS_5_5)
    wire = _Wire(monkeypatch, llm, [
        _response(REASONING, _tool_use()),
        _response(REASONING, _tool_use(name="submit_result", arguments={"answer": "a"})),
    ])
    first = llm.chat(_conversation(), tools=TOOLS, tool_choice="required")

    llm.chat(_after_lookup(first), tools=TOOLS, tool_choice="required")

    earlier, later = wire.requests
    assert later["system"] == earlier["system"]
    assert later["toolConfig"] == earlier["toolConfig"]
    assert later["messages"][: len(earlier["messages"])] == earlier["messages"]


def test_manual_thinking_never_forces_a_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _llm(thinking={"type": "enabled", "budget_tokens": 4000})
    wire = _Wire(monkeypatch, llm, [_response(_tool_use(name="submit_result"))])

    llm.chat(_conversation(), tools=TOOLS, tool_choice="required")

    assert wire.requests[0]["toolConfig"]["toolChoice"] == {"auto": {}}


def test_a_text_answer_where_a_call_was_required_raises_for_the_correction(monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _llm(OPUS_5_5)
    _Wire(monkeypatch, llm, [_response(_text("Die Antwort lautet a."), stop_reason="end_turn")])

    with pytest.raises(AgentRequiredToolCallMissing) as raised:
        llm.chat(_conversation(), tools=TOOLS, tool_choice="required")

    assert raised.value.turn.text == "Die Antwort lautet a."
    assert raised.value.tool_names == ("lookup", "submit_result")


@pytest.mark.parametrize(
    "stop_reason", ["guardrail_intervened", "content_filtered", "malformed_model_output", "malformed_tool_use"]
)
def test_an_answer_bedrock_could_not_use_is_a_visible_error(
    monkeypatch: pytest.MonkeyPatch, stop_reason: str, standalone_provider_calls,
) -> None:
    llm = _llm()
    _Wire(monkeypatch, llm, [_response(_text("Teil"), stop_reason=stop_reason)])

    with pytest.raises(AgentStructuredOutputError, match=stop_reason):
        llm.chat(_conversation(), tools=TOOLS)
    assert standalone_provider_calls.measured == [(120, 30)]


@pytest.mark.parametrize("stop_reason", ["max_tokens", "model_context_window_exceeded"])
def test_a_tool_call_cut_by_the_output_limit_never_runs(monkeypatch: pytest.MonkeyPatch, stop_reason: str) -> None:
    llm = _llm()
    _Wire(monkeypatch, llm, [_response(_tool_use(arguments={"q": "Haft"}), stop_reason=stop_reason)])

    with pytest.raises(AgentToolArgumentsError) as raised:
        llm.chat(_conversation(), tools=TOOLS)

    (call,) = raised.value.raw_tool_calls
    assert call["id"] == "tooluse_01"
    assert json.loads(call["function"]["arguments"]) == {"q": "Haft"}
    assert "output limit" in raised.value.validation_errors[0]


def test_a_text_answer_cut_by_the_output_limit_stays_a_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _llm()
    _Wire(monkeypatch, llm, [_response(_text("Halbe Antw"), stop_reason="max_tokens")])

    turn = llm.chat(_conversation(), tools=TOOLS)

    assert (turn.text, turn.finish_reason) == ("Halbe Antw", "length")


def test_a_conversation_that_ends_with_the_assistant_is_refused_before_the_call(monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _llm()
    wire = _Wire(monkeypatch, llm, [])

    with pytest.raises(ValueError, match="cannot end with an assistant turn"):
        llm.chat([*_conversation(), {"role": "assistant", "content": "Vorweg"}], tools=TOOLS)

    assert wire.requests == []


def test_switching_thinking_off_keeps_the_configured_output_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    llm = _llm("anthropic.claude-opus-5", default_max_tokens=4096)
    wire = _Wire(monkeypatch, llm, [
        _response(_text("ok"), stop_reason="end_turn"),
        _response(_text("ok"), stop_reason="end_turn"),
    ])

    llm.chat(_conversation(), tools=TOOLS, reasoning_effort="none")
    llm.complete("Frage", reasoning_effort="none")

    for request in wire.requests:
        assert request["additionalModelRequestFields"] == {"thinking": {"type": "disabled"}}
        assert request["inferenceConfig"]["maxTokens"] == 4096


def test_the_adapter_offers_tool_calls_for_claude_models_only() -> None:
    llm = _llm()

    assert llm.supports_tool_calls() is True
    assert llm.supports_tool_calls(model="anthropic.claude-haiku-4-5") is True
    assert llm.supports_tool_calls(model="amazon.nova-pro-v1:0") is False


def test_the_kernel_shows_the_missed_obligation_again_and_takes_the_call(
    standalone_provider_calls, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langchain.agents.middleware.types import ModelRequest, ModelResponse
    from langchain_core.messages import HumanMessage

    from inqtrix.harness.runtime.model_bridge import build_tool_chat_model
    from inqtrix.harness.runtime.recovery import KernelModelRecoveryMiddleware

    llm = _llm(OPUS_5_5)
    wire = _Wire(monkeypatch, llm, [
        _response(_text("Die Antwort lautet a."), stop_reason="end_turn"),
        _response(_tool_use(name="submit_result", arguments={"answer": "a"})),
    ])
    model = build_tool_chat_model(llm.achat).bind_tools(
        [TOOLS[1]["function"]], tool_choice="any"
    )
    from langgraph.runtime import Runtime

    from tests._process_loop import test_segment

    request = ModelRequest(
        model=model, messages=[HumanMessage(content="Gib das Ergebnis zurück.")], state={},
        runtime=Runtime(context=test_segment().segment_context()),
    )

    async def answer(current: Any) -> Any:
        return ModelResponse(result=[await model.ainvoke(current.messages)])

    response = run_on_configured_loop(KernelModelRecoveryMiddleware().awrap_model_call(request, answer))

    second = wire.requests[1]["messages"]
    assert second[1] == {"role": "assistant", "content": [{"text": "Die Antwort lautet a."}]}
    assert "must end with a call to one of these tools: submit_result" in json.dumps(second[2])
    assert response.result[-1].tool_calls[0]["name"] == "submit_result"
    assert standalone_provider_calls.measured == [(120, 30), (120, 30)]
