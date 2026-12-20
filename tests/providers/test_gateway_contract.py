"""The model contract of a run: one route per purpose, and a reply that keeps what the provider said.

A streamed turn adds up to the reply of the same turn on the block path, and the one retry loop sends a
stream again only until its first delta reached the caller. The streams here come from a scripted provider
(``tests/providers/_stream_contract.py``); every adapter proves the same against its own transport.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from contextlib import aclosing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel

import inqtrix
from inqtrix.agents.work_profiles import resolve_work_profile
from inqtrix.exceptions import AgentProviderTimeout
from inqtrix.execution_authority import AuthorizationGuardedLLM
from inqtrix.harness.contracts.errors import StreamInterrupted
from inqtrix.harness.contracts.model import (
    STRUCTURED_MARKER_FALLBACK,
    STRUCTURED_MARKER_NATIVE,
    STRUCTURED_MARKER_PARSED,
    ModelDelta,
    ModelRequest,
    ModelRoute,
)
from inqtrix.harness.contracts.untrusted_content import UNTRUSTED_CONTENT_RULE
from inqtrix.observability.content import ContentCapturePolicy
from inqtrix.providers import base as provider_base
from inqtrix.providers.attempts import IncompleteStreamError, bind_attempt_observer
from inqtrix.providers.base import (
    ChatTurn,
    LLMProvider,
    LLMResponse,
    ProviderAttemptBudget,
    StructuredLLMResponse,
    ToolCallRequest,
    UntrustedContentRuleProvider,
    provider_attempt_scope,
)
from inqtrix.providers.gateway import ModelGateway, reply_from_turn, turn_from_reply
from inqtrix.providers.tracing import TracingLLMProvider
from inqtrix.settings import AgentPlatformSettings
from tests.providers._stream_contract import (
    MODEL,
    PROVIDER,
    AttemptRecorder,
    Request,
    ScriptedStreamProvider,
    assemble,
    assembled,
    call_part,
    collect,
    finish,
    state_block,
    text,
    usage,
)


pytestmark = pytest.mark.usefixtures("standalone_provider_calls")


def _route(purpose: str):
    return ModelGateway(None, models=None, platform=AgentPlatformSettings(), timeout_seconds=1).route(purpose)


def test_an_unknown_purpose_is_refused_rather_than_routed_on_a_default_tier():
    with pytest.raises(ValueError, match="no_such_purpose"):
        _route("no_such_purpose")


def test_every_purpose_a_run_routes_has_its_tier():
    """The kernel, the review and its role, and the memory reflection each have an entry of their own."""
    review = resolve_work_profile("review")
    assert review is not None
    tiers = {purpose: _route(purpose).tier for purpose in ("agent_kernel", review.routing_node, "agent_memory_reflection")}
    assert tiers == {"agent_kernel": "high", review.routing_node: "high", "agent_memory_reflection": "mid"}


def test_only_the_gateway_reckons_the_compaction_trigger_and_the_input_budget():
    """A kernel, role or review call reads trigger and budget from its route; no module reckons them again."""
    root = Path(inqtrix.__file__).parent
    reckoning = re.compile(r"_context_trigger_tokens\b|kernel_context_trigger_fraction|card_input_budget\(")
    readers = sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if reckoning.search(path.read_text(encoding="utf-8"))
    )
    # The card defines the budget, the settings define the pin and the fraction.
    assert readers == ["model_cards.py", "providers/gateway.py", "settings.py"]


def test_a_provider_turn_crosses_the_reply_unchanged():
    """Call ids pair each result with its call; the opaque state goes back with the model that wrote it."""
    turn = ChatTurn(
        text="Searching first.",
        tool_calls=(ToolCallRequest(id="call_7", name="web_search", arguments={"query": "tariffs"}),),
        finish_reason="tool_calls",
        model="gpt-6.1-terra",
        prompt_tokens=11,
        completion_tokens=7,
        cache_read_tokens=3,
        cache_creation_tokens=2,
        reasoning_tokens=5,
        provider_state={"provider": "openai_responses", "model": "gpt-6.1-terra", "content": [{"id": "rs_1"}]},
    )

    reply = reply_from_turn(turn)

    assert [(call.call_id, call.name) for call in reply.tool_calls] == [("call_7", "web_search")]
    assert turn_from_reply(reply) == turn


class _Verdict(BaseModel):
    ok: bool


class _StructuredSpi:
    """A provider that answers each call with what the test gave it and keeps what it was sent."""

    def __init__(self, *, native: bool, parsed: dict[str, Any] | None = None, content: str = "") -> None:
        self.native = native
        self.parsed = parsed or {}
        self.content = content
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def supports_structured_output(self, *, model: str | None = None) -> bool:
        return self.native

    async def acomplete_structured(self, prompt: str, **kwargs: Any) -> StructuredLLMResponse:
        self.calls.append(("complete_structured", kwargs))
        return StructuredLLMResponse(
            parsed=self.parsed, content=json.dumps(self.parsed), prompt_tokens=40, completion_tokens=6, cache_read_tokens=30
        )

    async def acomplete_with_metadata(self, prompt: str, **kwargs: Any) -> LLMResponse:
        self.calls.append(("complete_with_metadata", kwargs))
        return LLMResponse(content=self.content, prompt_tokens=40, completion_tokens=6, cache_read_tokens=30)


_ROUTE = ModelRoute(purpose="agent_file_analysis", model="m-1", effort="low", timeout_seconds=30)


def _structured(spi: _StructuredSpi):
    gateway = ModelGateway(spi, models=None, platform=AgentPlatformSettings(), timeout_seconds=30)
    return asyncio.run(gateway.complete_structured(_ROUTE, "Judge it.", schema=_Verdict, system="Be brief."))


@pytest.mark.parametrize("native", [True, False])
def test_structured_routes_carry_their_own_purpose_and_absolute_deadline(native):
    from inqtrix.observability.context import bind_purpose, current_purpose

    class Recording(_StructuredSpi):
        async def acomplete_structured(self, prompt, **kwargs):
            assert current_purpose().purpose == _ROUTE.purpose
            return await super().acomplete_structured(prompt, **kwargs)

        async def acomplete_with_metadata(self, prompt, **kwargs):
            assert current_purpose().purpose == _ROUTE.purpose
            return await super().acomplete_with_metadata(prompt, **kwargs)

    spi = Recording(native=native, parsed={"ok": True}, content='{"ok": true}')
    gateway = ModelGateway(spi, models=None, platform=None, timeout_seconds=30)
    with bind_purpose("outer"):
        result = asyncio.run(gateway.complete_structured(_ROUTE, "Check.", schema=_Verdict, deadline=123.0))
        assert current_purpose().purpose == "outer"
    assert result.value.ok
    [(_, sent)] = spi.calls
    assert sent["deadline"] == 123.0 and "state" not in sent


@pytest.mark.parametrize("native", [True, False])
def test_dynamic_schemas_and_plain_text_return_the_full_provider_receipt(native):
    spi = _StructuredSpi(native=native, content="plain", parsed={"items": [1]})
    gateway = ModelGateway(spi, timeout_seconds=11, requested_model="my-model", requested_effort="low")
    schema = {"type": "object", "properties": {"items": {"type": "array"}}}
    options = dict(schema=schema, schema_name="chunk", schema_description="Chunk") if native else {}
    result = asyncio.run(gateway.complete_text("knowledge_contextualize", "Text", max_output_tokens=333, **options))
    [(method, sent)] = spi.calls
    assert (result.prompt_tokens, result.completion_tokens, result.cache_read_tokens) == (40, 6, 30)
    assert (sent["model"], sent["reasoning_effort"], sent["timeout"], sent["max_output_tokens"]) == (
        "my-model", "low", 11, 333,
    )
    if native:
        assert method == "complete_structured" and result.parsed == {"items": [1]}
        assert sent["schema"] is schema and sent["schema_name"] == "chunk" and sent["schema_description"] == "Chunk"
    else:
        assert method == "complete_with_metadata" and result.content == "plain" and "schema" not in sent


def test_a_text_only_provider_is_called_once_with_the_editor_purpose():
    from inqtrix.observability.context import current_purpose

    calls = []

    class Text:
        def complete(self, prompt, **kwargs):
            calls.append((prompt, current_purpose().purpose))
            return "Done"

    gateway = ModelGateway(Text(), timeout_seconds=5)
    reply = asyncio.run(gateway.complete_text("editor_assist", "Edit"))
    assert reply.content == "Done"
    assert calls == [("Edit", "editor_assist")]


def test_completions_never_receive_the_callers_mutable_state():
    import inspect

    from inqtrix.providers.attempts import AsyncNativeLLMProvider
    from inqtrix.providers.anthropic import AnthropicLLM
    from inqtrix.providers.azure import AzureOpenAILLM
    from inqtrix.providers.bedrock import BedrockLLM

    for provider in (LLMProvider, AsyncNativeLLMProvider, TracingLLMProvider, AzureOpenAILLM, AnthropicLLM, BedrockLLM):
        for method in ("complete", "complete_with_metadata", "complete_structured"):
            for name in (method, "a" + method):
                assert "state" not in inspect.signature(getattr(provider, name)).parameters


@pytest.mark.usefixtures("standalone_provider_calls")
def test_a_distinct_text_method_keeps_its_answer_and_accounting():
    from tests.test_provider_tracing import MeasuredTextLLM

    gateway = ModelGateway(MeasuredTextLLM(), timeout_seconds=5)
    response = asyncio.run(gateway.complete_text("editor_assist", "Edit", text_only=True))
    assert (response.content, response.prompt_tokens, response.completion_tokens) == ("text-answer", 11, 7)


def test_a_structured_answer_takes_the_providers_own_output_where_the_model_has_it():
    """The schema goes to the provider by name; the route sends model and effort; the input counts what was read anew."""
    spi = _StructuredSpi(native=True, parsed={"ok": True})

    outcome = _structured(spi)

    assert (outcome.value, outcome.marker, outcome.usage) == (
        _Verdict(ok=True), STRUCTURED_MARKER_NATIVE, {"prompt_tokens": 10, "completion_tokens": 6}
    )
    [(operation, sent)] = spi.calls
    assert (operation, sent["schema"], sent["schema_name"], sent["model"], sent["reasoning_effort"], sent["system"]) == (
        "complete_structured", _Verdict.model_json_schema(), "_Verdict", "m-1", "low", "Be brief."
    )


def test_a_model_without_structured_output_answers_in_a_plain_reply_that_is_parsed_and_says_so():
    spi = _StructuredSpi(native=False, content='Here it is: {"ok": false} as asked.')

    outcome = _structured(spi)

    assert (outcome.value, outcome.marker) == (_Verdict(ok=False), STRUCTURED_MARKER_PARSED)
    assert [operation for operation, _sent in spi.calls] == ["complete_with_metadata"]


@pytest.mark.parametrize(
    "spi",
    [
        pytest.param(_StructuredSpi(native=True, parsed={"ok": "perhaps"}), id="native-off-schema"),
        pytest.param(_StructuredSpi(native=False, content="No JSON at all."), id="plain-without-json"),
    ],
)
def test_a_reply_that_never_validates_is_the_visible_fallback_and_is_not_asked_again(spi, caplog):
    """No silent empty object: the value is missing, the marker and a warning say so, and the cost stays booked."""
    with caplog.at_level(logging.WARNING, logger="inqtrix.providers.gateway"):
        outcome = _structured(spi)

    assert (outcome.value, outcome.marker, outcome.usage) == (
        None, STRUCTURED_MARKER_FALLBACK, {"prompt_tokens": 10, "completion_tokens": 6}
    )
    assert len(spi.calls) == 1
    assert any(STRUCTURED_MARKER_FALLBACK in record.getMessage() for record in caplog.records)


_SUMMARY = ContentCapturePolicy(configured_capture=False, max_attr_bytes=32_768)
_MESSAGES = ({"role": "system", "content": "Be brief."}, {"role": "user", "content": "Wie stehen die Zölle?"})
_TOOLS = ({"type": "function", "function": {"name": "web_search", "parameters": {"type": "object"}}},)


def _request(*, timeout: float = 30) -> ModelRequest:
    route = ModelRoute(purpose="agent_kernel", model=MODEL, effort="medium", timeout_seconds=timeout)
    return ModelRequest(route=route, messages=_MESSAGES, tools=_TOOLS)


def _gateway(spi: Any) -> ModelGateway:
    return ModelGateway(spi, models=None, platform=AgentPlatformSettings(), timeout_seconds=30)


@pytest.fixture()
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(provider_base, "_retry_delay_seconds", lambda *_args: 0.0)


_REASONING = {"type": "reasoning", "id": "rs_1", "encrypted_content": "gAAAA-opaque"}
_CALL_ITEM = {"type": "function_call", "call_id": "call_1", "name": "web_search", "arguments": '{"query": "Zölle 2026"}'}


@pytest.mark.asyncio
async def test_a_stream_assembles_to_the_reply_of_invoke() -> None:
    """Text around a thinking block, a call whose arguments came in three parts, the provider's state and the
    usage: the stream adds up to the reply the block path gives for the same request, sent the same way."""
    provider = ScriptedStreamProvider(
        Request(deltas=(
            text("Ich suche "),
            state_block(_REASONING),
            text("zuerst."),
            call_part("call_1", '{"query": ', name="web_search"),
            call_part("call_1", '"Zölle '),
            call_part("call_1", '2026"}'),
            state_block(_CALL_ITEM),
            usage(120, 40, cache_read_tokens=100, reasoning_tokens=12),
            finish("tool_calls"),
        )),
        turn=ChatTurn(
            text="Ich suche zuerst.",
            tool_calls=(ToolCallRequest(id="call_1", name="web_search", arguments={"query": "Zölle 2026"}),),
            finish_reason="tool_calls",
            model=MODEL,
            prompt_tokens=120,
            completion_tokens=40,
            cache_read_tokens=100,
            reasoning_tokens=12,
            provider_state={"provider": PROVIDER, "model": MODEL, "content": [_REASONING, _CALL_ITEM]},
        ),
    )
    gateway = _gateway(provider)

    streamed = await assemble(gateway.stream(_request()))

    assert streamed == await gateway.invoke(_request())
    assert provider.stream_calls == provider.chat_calls


@pytest.mark.asyncio
async def test_a_stream_is_retried_only_before_its_first_delta(no_backoff: None) -> None:
    """A request that breaks before its first delta is sent again, as an attempt of its own. One that
    breaks after a delta reached the caller is not: the turn is interrupted, and no text reaches the caller
    twice."""
    refused = Request(end=httpx.ConnectError("refused"))
    answered = Request(deltas=(text("Zölle "), text("steigen."), usage(10, 4), finish()))
    budget = ProviderAttemptBudget()
    seen = AttemptRecorder()
    with provider_attempt_scope(budget), bind_attempt_observer(seen):
        reply = await assemble(_gateway(ScriptedStreamProvider(refused, answered)).stream(_request()))

    assert (reply.text, budget.used, seen.statuses) == ("Zölle steigen.", 2, ["failed", "ok"])

    dropped = Request(deltas=(text("Zölle "), text("steigen")), end=httpx.ReadError("connection dropped"))
    spare = Request(deltas=(text("Zölle steigen."), finish()))
    provider = ScriptedStreamProvider(dropped, spare)
    seen = AttemptRecorder()
    received: list[ModelDelta] = []
    with bind_attempt_observer(seen), pytest.raises(StreamInterrupted) as interrupted:
        async with aclosing(_gateway(provider).stream(_request())) as deltas:
            async for delta in deltas:
                received.append(delta)

    assert ("".join(delta.text for delta in received), seen.statuses) == ("Zölle steigen", ["unknown"])
    assert provider.requests == [spare]
    assert isinstance(interrupted.value.__cause__, httpx.ReadError)


@pytest.mark.asyncio
async def test_a_cancelled_stream_settles_unknown_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The caller stops reading mid-stream and closes it: the close reaches the provider's request through
    every layer, the attempt's receipt is unknown, and the ledger books the call once, as cancelled."""
    bookings: list[dict[str, Any]] = []
    monkeypatch.setattr("inqtrix.providers.tracing._usage_sink", lambda **data: bookings.append(data))
    request = Request(deltas=(text("Erst "), text("dann"), text(" mehr."), usage(10, 3), finish()))
    traced = TracingLLMProvider(ScriptedStreamProvider(request), provider_name="scripted", policy=_SUMMARY)
    seen = AttemptRecorder()

    with bind_attempt_observer(seen):
        stream = _gateway(traced).stream(_request())
        received = [await anext(stream), await anext(stream)]
        await stream.aclose()

    assert [delta.text for delta in received] == ["Erst ", "dann"]
    assert (request.closed, seen.statuses) == (True, ["unknown"])
    assert [(booking["outcome"], booking["input_tokens"]) for booking in bookings] == [("cancelled", 0)]


@pytest.mark.asyncio
async def test_the_deadline_bounds_the_whole_stream() -> None:
    """A stream that keeps sending runs to its end within the deadline; one that falls silent after its first
    delta ends as the provider timeout at the deadline, not a wait later."""
    lively = Request(deltas=(*(text(".") for _ in range(8)), usage(1, 8), finish()), pause=0.04)
    reply = await assemble(_gateway(ScriptedStreamProvider(lively)).stream(_request(timeout=1.5)))

    assert reply.text == "." * 8

    silent = Request(deltas=(text("Erst"),), pause=0.3, silent=True)
    seen = AttemptRecorder()
    started = time.monotonic()
    with bind_attempt_observer(seen), pytest.raises(AgentProviderTimeout):
        # Bounded here too: a stream the deadline no longer reached would wait for ever.
        await asyncio.wait_for(collect(_gateway(ScriptedStreamProvider(silent)).stream(_request(timeout=0.5))), 3)

    assert time.monotonic() - started < 0.75
    assert (silent.closed, seen.statuses) == (True, ["unknown"])


@pytest.mark.asyncio
async def test_a_stream_without_its_end_is_incomplete(no_backoff: None) -> None:
    """A request that ends without its closing event is incomplete: before a delta it is sent again, after one
    the turn is interrupted, either way with an unknown receipt. A response that ended for its reason, the
    output limit included, is complete."""
    cut = Request(end=IncompleteStreamError("The stream ended without its closing event."))
    whole = Request(deltas=(text("Antwort."), usage(5, 2), finish()))
    seen = AttemptRecorder()
    with bind_attempt_observer(seen):
        reply = await assemble(_gateway(ScriptedStreamProvider(cut, whole)).stream(_request()))

    assert (reply.text, seen.statuses) == ("Antwort.", ["unknown", "ok"])

    late = Request(deltas=(text("Halb"),), end=IncompleteStreamError("The stream ended without its closing event."))
    spare = Request(deltas=(text("Neu."), finish()))
    provider = ScriptedStreamProvider(late, spare)
    seen = AttemptRecorder()
    with bind_attempt_observer(seen), pytest.raises(StreamInterrupted) as interrupted:
        await collect(_gateway(provider).stream(_request()))

    assert (seen.statuses, provider.requests) == (["unknown"], [spare])
    assert isinstance(interrupted.value.__cause__, IncompleteStreamError)

    limited = Request(deltas=(text("Bis hier"), usage(5, 50), finish("length")))
    seen = AttemptRecorder()
    with bind_attempt_observer(seen):
        reply = await assemble(_gateway(ScriptedStreamProvider(limited)).stream(_request()))

    assert (reply.finish_reason, seen.statuses) == ("length", ["ok"])


@pytest.mark.asyncio
async def test_a_provider_without_streaming_yields_one_block(caplog: pytest.LogCaptureFixture) -> None:
    """A provider of an integrator answers a whole turn at a time: its stream is that turn as one block at
    the end, with no parts made up, and a warning names its class once."""

    class WholeTurnProvider(LLMProvider):
        def complete(self, prompt: str, **_options: Any) -> str:
            return ""

        def is_available(self) -> bool:
            return True

        def supports_tool_calls(self, *, model: str | None = None) -> bool:
            return True

        async def achat(self, messages: list[dict[str, Any]], **_options: Any) -> ChatTurn:
            return ChatTurn(
                text="Die Zölle steigen.",
                tool_calls=(ToolCallRequest(id="call_1", name="web_search", arguments={"query": "Zölle"}),),
                finish_reason="tool_calls",
                model="own-1",
                prompt_tokens=9,
                completion_tokens=4,
            )

    gateway = _gateway(WholeTurnProvider())
    with caplog.at_level(logging.WARNING, logger="inqtrix.providers.base"):
        first = await collect(gateway.stream(_request()))
        second = await collect(gateway.stream(_request()))

    assert [(delta.kind, delta.text) for delta in first] == [
        ("text", "Die Zölle steigen."), ("tool_call", ""), ("usage", ""), ("finish", ""),
    ]
    assert first == second
    assert assembled(first) == await gateway.invoke(_request())
    # The words of the default's warning; a reword must be caught here.
    assert sum("has no astream_chat" in record.getMessage() for record in caplog.records) == 1


@pytest.mark.parametrize("wrapper", ["configured", "untrusted_content_rule", "tracing", "authority"])
@pytest.mark.asyncio
async def test_a_stream_goes_through_each_wrapper(wrapper: str) -> None:
    """Every wrapper of the provider chain does its own part for a stream and hands the deltas on unchanged:
    none lets a stream pass it by."""
    script = (text("Erst "), text("dann."), usage(4, 2), finish())
    request = Request(deltas=script)
    inner = ScriptedStreamProvider(request)
    exporter = InMemorySpanExporter()
    tracer = TracerProvider()
    tracer.add_span_processor(SimpleSpanProcessor(exporter))
    checks: list[int] = []

    async def acheck() -> None:
        checks.append(len(request.sent_ns))

    wrapped = {
        "configured": lambda: inner,
        "untrusted_content_rule": lambda: UntrustedContentRuleProvider(inner),
        "tracing": lambda: TracingLLMProvider(inner, provider_name="scripted", policy=_SUMMARY, tracer_provider=tracer),
        "authority": lambda: AuthorizationGuardedLLM(inner, lambda: None, acheck),
    }[wrapper]()

    if wrapper == "configured":
        gateway = ModelGateway(wrapped, models=SimpleNamespace(reasoning_model="configured-model"), timeout_seconds=30)
        deltas = await collect(gateway.stream(ModelRequest(route=gateway.route("agent_kernel"), messages=_MESSAGES)))
    else:
        deltas = await collect(wrapped.astream_chat(list(_MESSAGES)))
    tracer.shutdown()

    [(messages, options)] = inner.stream_calls
    own_part = {
        "configured": options["model"],
        "untrusted_content_rule": messages[0]["content"].count(UNTRUSTED_CONTENT_RULE),
        "tracing": [span.name for span in exporter.get_finished_spans()],
        "authority": checks,
    }[wrapper]
    expected = {
        "configured": "configured-model",
        "untrusted_content_rule": 1,
        "tracing": ["chat"],
        "authority": [0, len(script)],
    }[wrapper]
    assert (deltas, own_part) == (list(script), expected)
