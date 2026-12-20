"""Provider tracing wrappers: spans, duration_ms, content policy.

Tests run against their OWN TracerProvider (passed into the wrappers) —
no process-global tracing state is touched.
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

from inqtrix.observability.content import ContentCapturePolicy
from inqtrix.providers.tracing import (
    TracingLLMProvider,
    instrument_embeddings,
    instrument_llm,
    instrument_search,
)
from inqtrix.providers.base import (
    ChatTurn,
    LLMProvider,
    LLMResponse,
    SearchProvider,
    StructuredLLMResponse,
    ToolCallRequest,
)
from inqtrix.providers.embeddings import EmbeddingProvider
from inqtrix.runtime_logging import describe_llm_provider, unwrap_provider
from inqtrix.search_result import CitationSpan, GroundedSearchResult, GroundedSource, ProviderNotice

pytestmark = pytest.mark.usefixtures("standalone_provider_calls")


SUMMARY = ContentCapturePolicy(configured_capture=False, max_attr_bytes=32_768)
FORENSIC = ContentCapturePolicy(configured_capture=True, max_attr_bytes=32_768)


class FakeLLM(LLMProvider):
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def complete(self, prompt, **kwargs) -> str:
        assert "state" not in kwargs
        return "text-answer"

    def complete_with_metadata(self, prompt, **kwargs) -> LLMResponse:
        if self.fail:
            raise RuntimeError("backend down")
        return LLMResponse(
            content="answer https://api.example.com/x?api_key=SECRET123",
            prompt_tokens=11,
            completion_tokens=7,
            model="fake-1",
            finish_reason="stop",
            raw={"api_key": "SECRET123", "usage": {"total": 18}},
            request_max_tokens=256,
        )

    def complete_structured(self, prompt, **kwargs) -> StructuredLLMResponse:
        return StructuredLLMResponse(
            parsed={"ok": True},
            content='{"ok": true}',
            prompt_tokens=3,
            completion_tokens=2,
            model="fake-1",
            finish_reason="stop",
            schema_name=kwargs.get("schema_name", ""),
        )

    def supports_tool_calls(self, *, model=None) -> bool:
        return True

    def supports_structured_output(self, *, model=None) -> bool:
        return True

    def chat(self, messages, **kwargs) -> ChatTurn:
        return ChatTurn(
            text="",
            tool_calls=(
                ToolCallRequest(id="c1", name="web_search", arguments={"q": "x"}),
            ),
            finish_reason="tool_calls",
            model="fake-1",
            prompt_tokens=5,
            completion_tokens=4,
        )

    def is_available(self) -> bool:
        return True


class FakeSearch(SearchProvider):
    def search(self, query, **kwargs) -> GroundedSearchResult:
        return GroundedSearchResult(
            answer="the answer",
            sources=[GroundedSource(url="https://example.com", rank=1)],
            prompt_tokens=9,
            completion_tokens=6,
        )

    def is_available(self) -> bool:
        return True

    @property
    def search_model(self) -> str:
        return "fake-engine"


class TextOnlyLLM(FakeLLM):
    """A custom provider that exposes no native metadata method."""

    complete_with_metadata = LLMProvider.complete_with_metadata


class MeasuredTextLLM(FakeLLM):
    """The provider reports a distinct text call on its own transport attempt."""

    manages_provider_attempts = True

    def complete(self, prompt, **kwargs):
        from tests.contract._app import record_model_attempt

        record_model_attempt()
        return super().complete(prompt, **kwargs)


class MetadataLLM(FakeLLM):
    """A native provider whose text method projects the metadata response."""

    complete_uses_metadata = True

    def complete(self, prompt, **kwargs):
        return self.complete_with_metadata(prompt, **kwargs).content


class SuppliedSearch(FakeSearch):
    def __init__(self, result: GroundedSearchResult) -> None:
        self.result = result
        self.calls: list[tuple[str, dict]] = []

    def search(self, query, **kwargs) -> GroundedSearchResult:
        self.calls.append((query, kwargs))
        return self.result


class FakeEmbeddings(EmbeddingProvider):
    @property
    def default_model(self) -> str:
        return "fake-embed"

    def embed_documents(self, texts, *, model=None):
        return [[0.0] for _ in texts]

    def embed_query(self, text, *, model=None):
        return [0.0]


@pytest.fixture()
def exporter_and_provider():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    yield exporter, provider
    provider.shutdown()


def _wrap_llm(policy, provider, fail: bool = False) -> TracingLLMProvider:
    return TracingLLMProvider(
        FakeLLM(fail=fail),
        provider_name="fake",
        policy=policy,
        tracer_provider=provider,
    )


def test_rejected_tool_json_retains_content_and_billed_usage(exporter_and_provider, monkeypatch):
    from inqtrix.harness.contracts.errors import AgentToolArgumentsError
    from inqtrix.observability import semconv
    from tests.agents.test_kernel_model_recovery import provider, requested, wire

    exporter, tracer = exporter_and_provider
    receipts = []
    monkeypatch.setattr("inqtrix.providers.tracing._usage_sink", lambda **data: receipts.append(data))
    raw = '{"text":"MARKE1"'
    inner = provider(wire(requested("call_bad", "write_todos", raw)))
    wrapped = TracingLLMProvider(inner, provider_name="openai", policy=FORENSIC, tracer_provider=tracer)
    messages = [{"role": "user", "content": "Record the task."}]
    with pytest.raises(AgentToolArgumentsError):
        wrapped.chat(messages)
    span = exporter.get_finished_spans()[-1]
    assert span.status.is_ok is False
    assert span.attributes[semconv.INQTRIX_MODEL_FAILURE_REASON] == "model_tool_arguments"
    assert json.loads(span.attributes[semconv.GEN_AI_INPUT_MESSAGES]) == messages
    output = json.loads(span.attributes[semconv.GEN_AI_OUTPUT_MESSAGES])
    assert output[0]["tool_calls"][0]["arguments"] == raw
    assert span.attributes[semconv.GEN_AI_USAGE_INPUT_TOKENS] == 11
    assert span.attributes[semconv.GEN_AI_USAGE_OUTPUT_TOKENS] == 7
    assert len(receipts) == 1
    assert receipts[0]["input_tokens"] == 11
    assert receipts[0]["output_tokens"] == 7


def test_failed_chat_captures_input_before_the_provider_raises(exporter_and_provider):
    from inqtrix.observability import semconv
    from tests.agents.test_kernel_model_recovery import provider

    exporter, tracer = exporter_and_provider
    inner = provider(RuntimeError("Injected internal provider failure."))
    wrapped = TracingLLMProvider(inner, provider_name="openai", policy=FORENSIC, tracer_provider=tracer)
    messages = [{"role": "user", "content": "MARKE2"}]
    with pytest.raises(RuntimeError, match="Injected internal"):
        wrapped.chat(messages)
    span = exporter.get_finished_spans()[-1]
    assert json.loads(span.attributes[semconv.GEN_AI_INPUT_MESSAGES]) == messages
    assert span.attributes[semconv.INQTRIX_MODEL_FAILURE_REASON] == "server_error"


@pytest.mark.parametrize("operation", ["complete_with_metadata", "complete_structured", "chat"])
def test_usage_breakdown_is_disjoint_without_changing_totals(
    exporter_and_provider, monkeypatch, operation,
):
    exporter, provider = exporter_and_provider
    values = dict(prompt_tokens=11, completion_tokens=7, cache_read_tokens=5,
                  cache_creation_tokens=2, reasoning_tokens=3)
    response = {
        "complete_with_metadata": LLMResponse(content="ok", **values),
        "complete_structured": StructuredLLMResponse(parsed={}, **values),
        "chat": ChatTurn(text="ok", **values),
    }[operation]
    fake = FakeLLM()
    monkeypatch.setattr(fake, operation, lambda *_, **__: response)
    wrapped = TracingLLMProvider(fake, provider_name="fake", policy=SUMMARY, tracer_provider=provider)
    kwargs = {"schema": {}, "schema_name": "test"} if operation == "complete_structured" else {}
    result = getattr(wrapped, operation)([] if operation == "chat" else "test", **kwargs)
    assert (result.cache_read_tokens, result.cache_creation_tokens, result.reasoning_tokens) == (5, 2, 3)
    attrs = dict(exporter.get_finished_spans()[0].attributes)
    assert attrs["gen_ai.usage.input_tokens"] == 11
    assert attrs["gen_ai.usage.output_tokens"] == 7
    assert attrs["gen_ai.usage.cache_read.input_tokens"] == 5
    assert attrs["gen_ai.usage.cache_creation.input_tokens"] == 2
    assert attrs["gen_ai.usage.reasoning.output_tokens"] == 3
    assert json.loads(attrs["langfuse.observation.usage_details"]) == {
        "input": 4, "output": 4, "input_cached_tokens": 5,
        "input_cache_creation": 2, "output_reasoning_tokens": 3, "total": 18,
    }


@pytest.mark.parametrize("details,expected,warning", [
    ({}, None, False),
    ({"cache_read_tokens": 0, "reasoning_tokens": 0},
     {"input": 11, "output": 7, "input_cached_tokens": 0, "output_reasoning_tokens": 0, "total": 18}, False),
    ({"cache_read_tokens": 12, "reasoning_tokens": 8}, None, True),
    ({"cache_read_tokens": -1, "reasoning_tokens": True}, None, True),
])
def test_missing_zero_and_invalid_breakdowns_stay_distinct(
    exporter_and_provider, monkeypatch, caplog, details, expected, warning,
):
    exporter, provider = exporter_and_provider
    fake = FakeLLM()
    monkeypatch.setattr(fake, "complete_with_metadata", lambda *_, **__: LLMResponse(
        content="ok", prompt_tokens=11, completion_tokens=7, **details,
    ))
    wrapped = TracingLLMProvider(fake, provider_name="fake", policy=SUMMARY, tracer_provider=provider)
    wrapped.complete_with_metadata("test")
    attrs = dict(exporter.get_finished_spans()[0].attributes)
    actual = attrs.get("langfuse.observation.usage_details")
    assert (json.loads(actual) if actual else None) == expected
    assert (attrs["gen_ai.usage.input_tokens"], attrs["gen_ai.usage.output_tokens"]) == (11, 7)
    assert bool(caplog.records) == warning


def test_metadata_span_and_duration(exporter_and_provider):
    exporter, provider = exporter_and_provider
    llm = _wrap_llm(SUMMARY, provider)
    response = llm.complete_with_metadata("why?")
    assert response.duration_ms > 0
    (span,) = exporter.get_finished_spans()
    assert span.name == "text_completion"
    attrs = dict(span.attributes)
    assert attrs["gen_ai.operation.name"] == "text_completion"
    assert attrs["gen_ai.provider.name"] == "fake"
    assert attrs["gen_ai.response.model"] == "fake-1"
    assert attrs["gen_ai.usage.input_tokens"] == 11
    assert attrs["gen_ai.usage.output_tokens"] == 7
    assert attrs["gen_ai.request.max_tokens"] == 256
    assert tuple(attrs["gen_ai.response.finish_reasons"]) == ("stop",)
    # Summary policy: no content attributes at all.
    assert "gen_ai.input.messages" not in attrs
    assert "gen_ai.output.messages" not in attrs
    assert "inqtrix.response.raw" not in attrs


def test_forensic_content_is_redacted(exporter_and_provider):
    exporter, provider = exporter_and_provider
    llm = _wrap_llm(FORENSIC, provider)
    llm.complete_with_metadata(
        "check https://api.example.com/x?api_key=SECRET123"
    )
    (span,) = exporter.get_finished_spans()
    attrs = dict(span.attributes)
    assert "SECRET123" not in attrs["gen_ai.input.messages"]
    assert "SECRET123" not in attrs["gen_ai.output.messages"]
    raw = attrs["inqtrix.response.raw"]
    assert "SECRET123" not in raw
    # Non-sensitive structure survives the sanitizer.
    assert "usage" in raw


def test_truncation_emits_visible_event(exporter_and_provider):
    exporter, provider = exporter_and_provider
    tiny = ContentCapturePolicy(configured_capture=True, max_attr_bytes=64)
    llm = TracingLLMProvider(
        FakeLLM(),
        provider_name="fake",
        policy=tiny,
        tracer_provider=provider,
    )
    llm.complete_with_metadata("x" * 500)
    (span,) = exporter.get_finished_spans()
    events = [e for e in span.events if e.name == "inqtrix.truncation"]
    assert events
    attrs = dict(events[0].attributes)
    assert attrs["original_size"] > attrs["capped_size"]
    assert attrs["limit_name"]


def test_error_is_recorded_on_span(exporter_and_provider):
    exporter, provider = exporter_and_provider
    llm = _wrap_llm(SUMMARY, provider, fail=True)
    with pytest.raises(RuntimeError, match="backend down"):
        llm.complete_with_metadata("boom")
    (span,) = exporter.get_finished_spans()
    assert not span.status.is_ok
    assert any(e.name == "exception" for e in span.events)


@pytest.mark.parametrize("stop", ["task", "probe"])
@pytest.mark.parametrize("kind", ["completion", "search"])
def test_a_call_the_runs_stop_cancels_is_booked_and_named_cancelled(exporter_and_provider, monkeypatch, kind, stop):
    """The stop of a run cuts off the call in flight, as a cancel of its task or through the cancel
    probe of a sync wait: the ledger books it, and its generation says why it has no answer, without an error."""
    import asyncio

    from inqtrix.harness.contracts.errors import AgentCancelled
    from inqtrix.observability import semconv

    exporter, provider = exporter_and_provider
    bookings: list[dict] = []
    monkeypatch.setattr("inqtrix.providers.tracing._usage_sink", lambda **data: bookings.append(data))
    entered = asyncio.Event()

    async def cut_off(*_args, **_kwargs):
        if stop == "probe":
            # The wait of a sync face saw the stop through its cancel probe.
            raise AgentCancelled("Provider call cancelled after cancellation was requested.")
        entered.set()
        await asyncio.Event().wait()

    if kind == "completion":
        llm = FakeLLM()
        llm.acomplete_with_metadata = cut_off  # type: ignore[method-assign]
        traced = TracingLLMProvider(llm, provider_name="fake", policy=SUMMARY, tracer_provider=provider)
        call = lambda: traced.acomplete_with_metadata("x")  # noqa: E731
    else:
        search = FakeSearch()
        search.asearch = cut_off  # type: ignore[method-assign]
        traced_search = instrument_search(search, policy=SUMMARY, tracer_provider=provider)
        call = lambda: traced_search.asearch("x")  # noqa: E731

    async def stopped() -> None:
        if stop == "probe":
            with pytest.raises(AgentCancelled):
                await call()
            return
        running = asyncio.ensure_future(call())
        await entered.wait()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

    asyncio.run(stopped())

    (span,) = exporter.get_finished_spans()
    assert span.attributes[semconv.INQTRIX_OUTCOME] == semconv.OUTCOME_CANCELLED
    # A stop is no error: the generation carries neither an error status nor an exception event.
    assert span.status.is_ok
    assert [event.name for event in span.events if event.name == "exception"] == []
    assert [(booking["outcome"], booking["input_tokens"]) for booking in bookings] == [("cancelled", 0)]


@pytest.mark.parametrize("end", ["stop", "failure"])
@pytest.mark.parametrize("face", ["acomplete", "acomplete_with_metadata"])
def test_a_text_call_without_an_answer_still_shows_what_it_was_sent(exporter_and_provider, face, end):
    """A reader of the trace sees the instruction and the input of a text call that the run's stop
    cut off or the provider failed: both are recorded when the call starts, the answer when it arrives."""
    import asyncio

    exporter, provider = exporter_and_provider
    entered = asyncio.Event()

    async def without_answer(*_args, **_kwargs):
        if end == "failure":
            raise RuntimeError("backend down")
        entered.set()
        await asyncio.Event().wait()

    llm = FakeLLM()
    setattr(llm, face, without_answer)
    traced = TracingLLMProvider(llm, provider_name="fake", policy=FORENSIC, tracer_provider=provider)

    async def call() -> None:
        running = asyncio.ensure_future(getattr(traced, face)("the question", system="the instruction"))
        if end == "failure":
            with pytest.raises(RuntimeError, match="backend down"):
                await running
            return
        await entered.wait()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

    asyncio.run(call())

    (span,) = exporter.get_finished_spans()
    attrs = dict(span.attributes)
    assert (
        "the instruction" in attrs.get("gen_ai.system_instructions", ""),
        "the question" in attrs.get("gen_ai.input.messages", ""),
        "gen_ai.output.messages" in attrs,
    ) == (True, True, False)


@pytest.mark.parametrize("policy", [SUMMARY, FORENSIC])
def test_a_failed_provider_call_is_recorded_without_the_error_text(
    exporter_and_provider, policy
):
    """A provider's error text can repeat the prompt or the answer; the span
    records the exception by type and code only, with content capture on or
    off."""
    from tests._tracing_helpers import everything_a_span_exports

    exporter, provider = exporter_and_provider
    llm = _wrap_llm(policy, provider, fail=True)
    with pytest.raises(RuntimeError, match="backend down"):
        llm.complete_with_metadata("boom")
    (span,) = exporter.get_finished_spans()
    assert "backend down" not in everything_a_span_exports(span)
    (event,) = [event for event in span.events if event.name == "exception"]
    assert event.attributes["exception.type"] == "RuntimeError"


@pytest.mark.parametrize("incognito", [True, False])
def test_an_incognito_chat_keeps_its_content_out_of_every_span_of_the_turn(
    exporter_and_provider, incognito, standalone_provider_calls
):
    """With content capture on, an incognito chat records no prompt and no
    answer, also for a call handed to another thread inside the turn; the
    chat span says the content was withheld on purpose, and token usage is
    still recorded. The normal chat is the control that the probe finds
    content where there is some."""
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    from inqtrix.observability.context import bound_thread_call
    from inqtrix.observability.otel import chat_thread_call
    from tests._tracing_helpers import everything_a_span_exports

    exporter, provider = exporter_and_provider
    llm = _wrap_llm(FORENSIC, provider)

    def with_account(fn):
        from inqtrix.harness.contracts.budget import bind_budget_guard

        with bind_budget_guard(standalone_provider_calls, subject=None):
            return fn()

    def turn() -> SimpleNamespace:
        llm.complete_with_metadata("Frage SENTINEL-INCOGNITO-PROMPT")
        hop = bound_thread_call(
            lambda: llm.complete_with_metadata("Nachfrage SENTINEL-INCOGNITO-PROMPT")
        )
        with ThreadPoolExecutor(max_workers=1) as inner:
            inner.submit(with_account, hop).result()
        return SimpleNamespace(raw={})

    runner = chat_thread_call(
        turn,
        mode="direct_llm",
        principal=None,
        incognito=incognito,
        tracer_provider=provider,
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(with_account, runner).result()

    spans = exporter.get_finished_spans()
    (chat,) = [span for span in spans if span.name == "inqtrix.chat"]
    generations = [span for span in spans if span is not chat]
    assert len(generations) == 2
    assert {span.get_span_context().trace_id for span in generations} == {
        chat.get_span_context().trace_id
    }
    assert all(
        span.attributes["gen_ai.usage.input_tokens"] == 11 for span in generations
    )
    exported = [everything_a_span_exports(span) for span in generations]
    marker = dict(chat.attributes)
    if incognito:
        everything = "\n".join([*exported, everything_a_span_exports(chat)])
        assert "SENTINEL-INCOGNITO-PROMPT" not in everything
        assert "api.example.com" not in everything
        assert marker["inqtrix.incognito"] is True
        assert marker["langfuse.trace.metadata.incognito"] is True
    else:
        assert all("SENTINEL-INCOGNITO-PROMPT" in text for text in exported)
        assert all("api.example.com" in text for text in exported)
        assert "inqtrix.incognito" not in marker


@pytest.mark.parametrize("incognito", [True, False])
def test_an_incognito_run_keeps_its_content_out_of_the_run_trace(
    exporter_and_provider, monkeypatch, incognito
):
    """A worker executes a run from its persisted request alone; an
    incognito ask marked there records no prompt and no answer under the
    run span, with content capture on, and the run span says why. The
    ordinary run is the control that the probe finds content."""
    from inqtrix.observability import otel as otel_module
    from tests._tracing_helpers import ProxyTrace, everything_a_span_exports

    exporter, provider = exporter_and_provider
    monkeypatch.setattr(otel_module, "_otel_trace", ProxyTrace(provider))
    llm = _wrap_llm(FORENSIC, provider)
    body = {"mode": "knowledge", **({"incognito": True} if incognito else {})}

    with otel_module.run_execute_span(
        run_id="run_1", tenant_id="default", attempt=1, payload={"body": body}
    ):
        llm.complete_with_metadata("Frage SENTINEL-INCOGNITO-RUN")

    spans = exporter.get_finished_spans()
    (run,) = [span for span in spans if span.name == "inqtrix.run"]
    (generation,) = [span for span in spans if span is not run]
    assert generation.parent.span_id == run.get_span_context().span_id
    assert generation.attributes["gen_ai.usage.input_tokens"] == 11
    exported = everything_a_span_exports(generation)
    marker = dict(run.attributes)
    if incognito:
        assert "SENTINEL-INCOGNITO-RUN" not in exported
        assert "api.example.com" not in exported
        assert marker["inqtrix.incognito"] is True
        assert marker["langfuse.trace.metadata.incognito"] is True
    else:
        assert "SENTINEL-INCOGNITO-RUN" in exported
        assert "inqtrix.incognito" not in marker


def test_chat_span_counts_tool_calls_and_sets_duration(
    exporter_and_provider,
):
    exporter, provider = exporter_and_provider
    llm = _wrap_llm(FORENSIC, provider)
    turn = llm.chat([{"role": "user", "content": "hi"}])
    assert turn.duration_ms > 0
    (span,) = exporter.get_finished_spans()
    attrs = dict(span.attributes)
    assert span.name == "chat"
    assert attrs["gen_ai.operation.name"] == "chat"
    assert attrs["inqtrix.response.tool_call_count"] == 1
    output = json.loads(attrs["gen_ai.output.messages"])
    assert output[0]["tool_calls"][0]["name"] == "web_search"


_TOOLS = [
    {"type": "function", "function": {"name": "web_search", "description": "Search.", "parameters": {"type": "object"}}},
    {"type": "function", "function": {"name": "read_canvas", "description": "Read.", "parameters": {"type": "object"}}},
]


def test_a_generation_is_named_after_its_operation_and_its_purpose(exporter_and_provider):
    """The trace tree says which step a model call is; a call without a bound purpose keeps the operation alone."""
    from inqtrix.observability.context import bind_purpose

    exporter, provider = exporter_and_provider
    llm = _wrap_llm(SUMMARY, provider)
    with bind_purpose("agent_kernel"):
        llm.chat([{"role": "user", "content": "hi"}])
    with bind_purpose("classify"):
        llm.complete_with_metadata("why?")
    llm.complete_with_metadata("why?")

    assert [span.name for span in exporter.get_finished_spans()] == [
        "chat agent_kernel", "text_completion classify", "text_completion",
    ]


def test_a_chat_generation_names_its_tools_and_fingerprints_their_schemas(exporter_and_provider):
    """Which schemas a turn offered is readable without their text; a changed schema changes the fingerprint."""
    exporter, provider = exporter_and_provider
    llm = _wrap_llm(SUMMARY, provider)
    changed = [_TOOLS[0], {**_TOOLS[1], "function": {**_TOOLS[1]["function"], "description": "Read it all."}}]
    for tools in (_TOOLS, _TOOLS, changed, None):
        llm.chat([{"role": "user", "content": "hi"}], tools=tools)

    first, same, other, bare = (dict(span.attributes) for span in exporter.get_finished_spans())
    assert tuple(first["inqtrix.request.tools"]) == ("web_search", "read_canvas")
    assert len(first["inqtrix.request.tools.sha256"]) == 64
    assert same["inqtrix.request.tools.sha256"] == first["inqtrix.request.tools.sha256"]
    assert other["inqtrix.request.tools.sha256"] != first["inqtrix.request.tools.sha256"]
    assert "inqtrix.request.tools" not in bare
    assert "inqtrix.request.tools.sha256" not in bare


def test_chat_trace_keeps_complete_tool_arguments_with_nested_redaction(
    exporter_and_provider,
):
    exporter, provider = exporter_and_provider
    query = "context " * 60 + "https://a.example?api_key=SECRET789"
    title = "source title " * 30
    text = "details " * 3000
    arguments = {
        "query": query,
        "nested": [{"title": title, "password": "nested-secret"}],
        "items": ({"text": text},),
    }

    class ArgumentLLM(FakeLLM):
        def chat(self, messages, **kwargs):
            return ChatTurn(text="", tool_calls=(
                ToolCallRequest(id="call-1", name="lookup", arguments=arguments),
            ), finish_reason="tool_calls", model="fake-1")

    llm = TracingLLMProvider(
        ArgumentLLM(), provider_name="fake", policy=FORENSIC,
        tracer_provider=provider,
    )
    llm.chat([{"role": "user", "content": "question"}])
    (span,) = exporter.get_finished_spans()
    output = json.loads(span.attributes["gen_ai.output.messages"])
    captured = output[0]["tool_calls"][0]["arguments"]
    assert captured["query"] == "context " * 60 + "https://a.example?api_key=[REDACTED]"
    assert captured["nested"] == [{"title": title}]
    assert captured["items"] == [{"text": text}]
    assert arguments["nested"][0]["password"] == "nested-secret"
    assert not any(event.name == "inqtrix.truncation" for event in span.events)


def test_a_structured_generation_names_its_schema_and_fingerprints_it(exporter_and_provider):
    """Which schema a call asked for is readable without its text; a changed schema changes the fingerprint."""
    exporter, provider = exporter_and_provider
    llm = _wrap_llm(SUMMARY, provider)
    schema = {"type": "object", "properties": {"claims": {"type": "array"}}, "required": ["claims"]}
    reordered = {"required": ["claims"], "properties": {"claims": {"type": "array"}}, "type": "object"}
    changed = {**schema, "properties": {"claims": {"type": "string"}}}
    response = llm.complete_structured("extract", schema=schema, schema_name="claims_v1")
    for other in (reordered, changed):
        llm.complete_structured("extract", schema=other, schema_name="claims_v1")
    llm.complete_with_metadata("why?")

    assert response.duration_ms > 0
    first, same, other, plain = (dict(span.attributes) for span in exporter.get_finished_spans())
    assert first["inqtrix.request.schema_name"] == "claims_v1"
    assert len(first["inqtrix.request.schema.sha256"]) == 64
    assert same["inqtrix.request.schema.sha256"] == first["inqtrix.request.schema.sha256"]
    assert other["inqtrix.request.schema.sha256"] != first["inqtrix.request.schema.sha256"]
    assert "inqtrix.request.schema.sha256" not in plain


def test_chat_span_carries_the_obligation_to_call_a_tool(exporter_and_provider):
    """The obligation a role's turn is sent with stays readable in the
    trace, and reaches the wrapped provider; a plain turn carries none."""
    exporter, provider = exporter_and_provider
    llm = _wrap_llm(SUMMARY, provider)
    llm.chat([{"role": "user", "content": "hi"}], tool_choice="required")
    llm.chat([{"role": "user", "content": "hi"}])
    first, second = exporter.get_finished_spans()
    assert dict(first.attributes)["inqtrix.request.tool_choice"] == "required"
    assert "inqtrix.request.tool_choice" not in dict(second.attributes)


@pytest.mark.asyncio
async def test_a_cancelled_search_keeps_reported_usage_in_the_span_and_receipt(
    exporter_and_provider, standalone_provider_calls, monkeypatch,
):
    import asyncio
    import time

    from inqtrix.harness.contracts.budget import BudgetMeter
    from inqtrix.observability import semconv
    from inqtrix.providers.attempts import AttemptInfo, AttemptUsage, provider_attempt

    class MeasuredSearch(FakeSearch):
        manages_provider_attempts = True

        async def asearch(self, query, **kwargs):
            info = AttemptInfo("web_search", "local", "m", "web_search", 1, 7, 9, search_tool="bing_grounding")
            async with provider_attempt(info, label="search", deadline=time.monotonic() + 10) as attempt:
                attempt.usage = AttemptUsage(3, 2, search_tool_calls=1)
                raise asyncio.CancelledError

    exporter, provider = exporter_and_provider
    bookings = []
    monkeypatch.setattr("inqtrix.providers.tracing._usage_sink", lambda **row: bookings.append(row))
    search = instrument_search(MeasuredSearch(), policy=SUMMARY, tracer_provider=provider)
    with pytest.raises(asyncio.CancelledError):
        await search.asearch("query")

    [span] = exporter.get_finished_spans()
    [receipt] = standalone_provider_calls.receipts
    [booking] = bookings
    assert span.attributes[semconv.INQTRIX_OUTCOME] == booking["outcome"] == "cancelled"
    assert span.attributes[semconv.GEN_AI_USAGE_INPUT_TOKENS] == receipt.actual[BudgetMeter.INPUT_TOKENS] == 3
    assert span.attributes[semconv.GEN_AI_USAGE_OUTPUT_TOKENS] == receipt.actual[BudgetMeter.OUTPUT_TOKENS] == 2
    assert span.attributes[semconv.INQTRIX_SEARCH_TOOL_CALL_COUNT] == receipt.search_tool_calls == 1
    assert (booking["input_tokens"], booking["output_tokens"], booking["usage_status"]) == (3, 2, "known")


def test_search_span_metadata_and_content_policy(exporter_and_provider):
    exporter, provider = exporter_and_provider
    search = instrument_search(
        FakeSearch(), policy=SUMMARY, tracer_provider=provider
    )
    result = search.search("find https://x.example?token=SECRET987 things")
    assert result.answer == "the answer"
    (span,) = exporter.get_finished_spans()
    attrs = dict(span.attributes)
    assert span.name == "web_search"
    assert attrs["inqtrix.search.provider"] == "FakeSearch"
    assert attrs["inqtrix.search.engine"] == "fake-engine"
    assert attrs["inqtrix.search.source_count"] == 1
    # A grounded search is a model generation on the provider side: it is
    # exported as a Langfuse generation with the engine as its model and
    # its usage in the standard keys — the only keys Langfuse sums — and
    # never as inqtrix.search.*_tokens duplicates.
    assert attrs["langfuse.observation.type"] == "generation"
    assert attrs["gen_ai.request.model"] == "fake-engine"
    assert attrs["gen_ai.usage.input_tokens"] == 9
    assert attrs["gen_ai.usage.output_tokens"] == 6
    assert "inqtrix.search.input_tokens" not in attrs
    assert "inqtrix.search.output_tokens" not in attrs
    # Summary policy: query and answer are user content and stay out.
    assert "inqtrix.search.query" not in attrs
    assert "inqtrix.search.answer" not in attrs


def test_search_query_is_content_gated_and_redacted(exporter_and_provider):
    exporter, provider = exporter_and_provider
    search = instrument_search(
        FakeSearch(), policy=FORENSIC, tracer_provider=provider
    )
    search.search("find https://x.example?token=SECRET987 things")
    (span,) = exporter.get_finished_spans()
    attrs = dict(span.attributes)
    assert "inqtrix.search.query" in attrs
    assert "SECRET987" not in attrs["inqtrix.search.query"]
    assert "inqtrix.search.answer" in attrs


@pytest.mark.parametrize("text", ["", "null", "true", '{"items": [1, 2]}', '"quoted"', '日本語 🌍\nnext \\ line'])
def test_search_standard_io_preserves_text_and_provider_usage(
    exporter_and_provider, text,
):
    exporter, provider = exporter_and_provider
    supplied = GroundedSearchResult(answer=text, prompt_tokens=23, completion_tokens=7)
    backend = SuppliedSearch(supplied)
    search = instrument_search(backend, policy=FORENSIC, tracer_provider=provider)

    assert search.search(text, language_filter=["en"]) is supplied
    assert len(backend.calls) == 1
    assert backend.calls[0][0] == text
    assert backend.calls[0][1]["language_filter"] == ["en"]
    (span,) = exporter.get_finished_spans()
    attrs = dict(span.attributes)
    assert "langfuse.observation.input" in attrs
    assert "langfuse.observation.output" in attrs
    assert json.loads(attrs["langfuse.observation.input"]) == text
    assert json.loads(attrs["langfuse.observation.output"]) == text
    assert attrs["inqtrix.search.query"] == text
    assert attrs["inqtrix.search.answer"] == text
    assert attrs["gen_ai.usage.input_tokens"] == 23
    assert attrs["gen_ai.usage.output_tokens"] == 7


def test_a_degraded_search_is_a_warning_generation(exporter_and_provider):
    exporter, provider = exporter_and_provider
    notice = ProviderNotice(
        "Azure-Foundry-WebSearch stopped before the answer was finished "
        "(content_filter); the empty result remains a visible evidence gap.",
        code="content_filter",
        http_status=502,
    )
    degraded = GroundedSearchResult(prompt_tokens=8338, completion_tokens=209, notices=(notice,))
    for result in (degraded, GroundedSearchResult(answer="the answer")):
        instrument_search(
            SuppliedSearch(result), policy=SUMMARY, tracer_provider=provider
        ).search("question")
    warned, normal = (dict(span.attributes) for span in exporter.get_finished_spans())
    assert warned["langfuse.observation.level"] == "WARNING"
    assert warned["langfuse.observation.status_message"] == notice.message
    assert "langfuse.observation.level" not in normal


def test_search_standard_io_is_content_gated(exporter_and_provider):
    exporter, provider = exporter_and_provider
    search = instrument_search(FakeSearch(), policy=SUMMARY, tracer_provider=provider)
    search.search("private question")
    (span,) = exporter.get_finished_spans()
    attrs = dict(span.attributes)
    for key in (
        "langfuse.observation.input", "langfuse.observation.output",
        "inqtrix.search.query", "inqtrix.search.answer", "inqtrix.search.sources",
    ):
        assert key not in attrs


def test_search_standard_io_shares_redacted_content(exporter_and_provider):
    exporter, provider = exporter_and_provider
    text = "See https://api.example.com/report?api_key=SECRET987"
    search = instrument_search(
        SuppliedSearch(GroundedSearchResult(answer=text)),
        policy=FORENSIC, tracer_provider=provider,
    )
    search.search(text)
    (span,) = exporter.get_finished_spans()
    attrs = dict(span.attributes)
    for native, existing in (
        ("langfuse.observation.input", "inqtrix.search.query"),
        ("langfuse.observation.output", "inqtrix.search.answer"),
    ):
        assert native in attrs
        assert "SECRET987" not in attrs[native]
        assert json.loads(attrs[native]) == attrs[existing]
        assert "https://api.example.com/report" in attrs[existing]


def test_search_standard_io_truncation_preserves_json_and_shared_text(
    exporter_and_provider,
):
    exporter, provider = exporter_and_provider
    policy = ContentCapturePolicy(configured_capture=True, max_attr_bytes=64)
    text = '日本語 🌍 "quote"\n' * 30
    supplied = GroundedSearchResult(answer=text)
    search = instrument_search(SuppliedSearch(supplied), policy=policy, tracer_provider=provider)
    assert search.search(text) is supplied
    assert supplied.answer == text
    (span,) = exporter.get_finished_spans()
    attrs = dict(span.attributes)
    for native, existing in (
        ("langfuse.observation.input", "inqtrix.search.query"),
        ("langfuse.observation.output", "inqtrix.search.answer"),
    ):
        assert native in attrs
        assert len(attrs[native].encode("utf-8")) <= 64
        assert json.loads(attrs[native]) == attrs[existing]
        assert attrs[existing].endswith("…[truncated]")
        assert text.startswith(attrs[existing].removesuffix("…[truncated]"))
        events = [e for e in span.events if e.name == "inqtrix.truncation" and e.attributes["limit_name"] == native]
        assert len(events) == 1
        event = events[0]
        assert event.attributes["original_size"] > event.attributes["capped_size"]
        assert event.attributes["capped_size"] == len(attrs[native].encode("utf-8"))


def test_search_trace_preserves_source_provenance_and_missing_values(
    exporter_and_provider,
):
    exporter, provider = exporter_and_provider
    supplied = GroundedSearchResult(answer="source statement", sources=[
        GroundedSource(url="https://alpha.example/report", title="Alpha", snippet="passage",
                       date="2026-08-01", last_updated="2026-08-02", rank=1,
                       origin="url_citation", spans=(CitationSpan(0, 8),)),
        GroundedSource(url="https://beta.example/report", rank=2, origin="markdown_link"),
    ])
    search = instrument_search(SuppliedSearch(supplied), policy=FORENSIC, tracer_provider=provider)
    assert search.search("question") is supplied
    (span,) = exporter.get_finished_spans()
    sources = json.loads(span.attributes["inqtrix.search.sources"])
    assert sources == [
        {"url": "https://alpha.example/report", "title": "Alpha", "snippet": "passage",
         "date": "2026-08-01", "last_updated": "2026-08-02", "rank": 1,
         "origin": "url_citation", "spans": [{"start": 0, "end": 8}]},
        {"url": "https://beta.example/report", "title": "", "snippet": "",
         "date": "", "last_updated": "", "rank": 2,
         "origin": "markdown_link", "spans": []},
    ]


def test_embeddings_span(exporter_and_provider):
    exporter, provider = exporter_and_provider
    embeddings = instrument_embeddings(
        FakeEmbeddings(), policy=SUMMARY, tracer_provider=provider
    )
    embeddings.embed_documents(["a", "b", "c"])
    (span,) = exporter.get_finished_spans()
    attrs = dict(span.attributes)
    assert attrs["gen_ai.operation.name"] == "embeddings"
    assert attrs["inqtrix.embeddings.text_count"] == 3
    assert attrs["gen_ai.request.model"] == "fake-embed"


def test_wrapper_is_transparent_for_labels_and_capabilities():
    llm = instrument_llm(FakeLLM(), provider_name="fake", policy=SUMMARY)
    assert type(unwrap_provider(llm)).__name__ == "FakeLLM"
    assert describe_llm_provider(llm)["provider"] == "FakeLLM"
    assert llm.supports_tool_calls() is True
    assert llm.supports_structured_output() is True
    assert llm.is_available() is True
    # Idempotent: instrumenting twice never stacks wrappers.
    assert instrument_llm(llm, provider_name="fake", policy=SUMMARY) is llm


def test_bare_complete_exports_the_same_usage_the_ledger_books(
    exporter_and_provider,
):
    """A bare `complete()` span carries usage, like every other call path.

    Without it the span reaches Langfuse with no usage attribute at all and
    Langfuse infers token counts from the message text — producing numbers
    that silently disagree with the ledger and the quota, because a count
    inferred from text does not reproduce the provider's own count that
    the ledger books for the same call.
    """
    exporter, provider = exporter_and_provider
    llm = TracingLLMProvider(MeasuredTextLLM(), provider_name="fake", policy=SUMMARY, tracer_provider=provider)
    assert llm.complete("why?") == "text-answer"
    (span,) = exporter.get_finished_spans()
    attrs = dict(span.attributes)
    assert attrs["gen_ai.usage.input_tokens"] == 11
    assert attrs["gen_ai.usage.output_tokens"] == 7
    assert "inqtrix.usage_unavailable" not in attrs


@pytest.mark.parametrize("measured", [True, False])
def test_text_wrapped_as_metadata_keeps_the_attempt_measurement(exporter_and_provider, measured):
    exporter, tracer = exporter_and_provider

    class Model(TextOnlyLLM):
        manages_provider_attempts = measured

        def complete(self, prompt, **kwargs):
            if measured:
                from tests.contract._app import record_model_attempt

                record_model_attempt(13, 5)
            return "visible"

    llm = instrument_llm(Model(), provider_name="simple", policy=SUMMARY, tracer_provider=tracer)
    reply = llm.complete_with_metadata("question")
    assert reply.content == "visible"
    span, = exporter.get_finished_spans()
    attrs = span.attributes
    if measured:
        assert (reply.prompt_tokens, reply.completion_tokens) == (13, 5)
        assert (attrs["gen_ai.usage.input_tokens"], attrs["gen_ai.usage.output_tokens"]) == (13, 5)
        assert "inqtrix.usage_unavailable" not in attrs
    else:
        assert attrs["inqtrix.usage_unavailable"] is True
        assert "gen_ai.usage.input_tokens" not in attrs and "gen_ai.usage.output_tokens" not in attrs


def test_unmeasured_text_marks_usage_unavailable(exporter_and_provider):
    """Missing usage stays visible without reporting a zero-token generation."""
    exporter, provider = exporter_and_provider
    backend = TextOnlyLLM()
    llm = TracingLLMProvider(backend, provider_name="fake", policy=SUMMARY, tracer_provider=provider)

    assert llm.complete("why?") == "text-answer"

    (span,) = exporter.get_finished_spans()
    attrs = dict(span.attributes)
    assert attrs["inqtrix.usage_unavailable"] is True
    assert "gen_ai.usage.input_tokens" not in attrs


def test_wrappers_work_without_any_tracer_provider():
    """No global tracing installed: pure duration measurement, no error."""
    llm = instrument_llm(FakeLLM(), provider_name="fake", policy=SUMMARY)
    response = llm.complete_with_metadata("plain")
    assert response.duration_ms > 0
    assert llm.complete("plain") == "text-answer"


@pytest.mark.parametrize("operation", ["complete", "complete_structured", "chat"])
def test_native_calls_keep_one_full_redacted_receipt(exporter_and_provider, monkeypatch, operation):
    exporter, provider = exporter_and_provider
    calls = []
    raw = {"provider_extension": {"rows": list(range(200)), "api_key": "NEVER_TRACE_THIS"}}
    fake = MetadataLLM()

    def metadata(*_, **__):
        calls.append(True)
        common = dict(prompt_tokens=9, completion_tokens=4, reasoning_tokens=2, raw=raw)
        if operation == "chat":
            return ChatTurn(text="visible", **common)
        if operation == "complete_structured":
            return StructuredLLMResponse(parsed={}, content="visible", **common)
        return LLMResponse(content="visible", **common)

    monkeypatch.setattr(fake, "complete_with_metadata" if operation == "complete" else operation, metadata)
    wrapped = TracingLLMProvider(fake, provider_name="fake", policy=FORENSIC, tracer_provider=provider)
    kwargs = {"schema": {}, "schema_name": "test"} if operation == "complete_structured" else {}
    result = getattr(wrapped, operation)([] if operation == "chat" else "question", **kwargs)
    text = result if isinstance(result, str) else result.text if operation == "chat" else result.content
    assert text == "visible"
    assert calls == [True]
    (span,) = exporter.get_finished_spans()
    captured = json.loads(span.attributes["inqtrix.response.raw"])
    assert captured["provider_extension"]["rows"] == list(range(200))
    assert "NEVER_TRACE_THIS" not in span.attributes["inqtrix.response.raw"]
    assert "inqtrix.raw_unavailable" not in span.attributes


def test_missing_chat_and_structured_raw_response_is_explicit(exporter_and_provider):
    exporter, provider = exporter_and_provider
    wrapped = _wrap_llm(FORENSIC, provider)
    wrapped.chat([])
    wrapped.complete_structured("test", schema={}, schema_name="test")
    assert len(exporter.get_finished_spans()) == 2
    assert all(span.attributes["inqtrix.raw_unavailable"] is True for span in exporter.get_finished_spans())


def test_metadata_backed_text_call_preserves_controls_and_counts_once(exporter_and_provider, monkeypatch):
    exporter, provider = exporter_and_provider
    import time

    deadline = time.monotonic() + 30
    fake = MetadataLLM()
    calls = []

    def metadata(prompt, **kwargs):
        calls.append((prompt, kwargs))
        return LLMResponse(content="visible", prompt_tokens=9, completion_tokens=4)

    monkeypatch.setattr(fake, "complete_with_metadata", metadata)
    wrapped = TracingLLMProvider(fake, provider_name="fake", policy=SUMMARY, tracer_provider=provider)
    assert wrapped.complete("question", system="rules", model="chosen", max_output_tokens=32,
                            timeout=12, deadline=deadline, reasoning_effort="low") == "visible"
    assert calls == [("question", {"system": "rules", "model": "chosen", "max_output_tokens": 32,
                                  "timeout": 12, "deadline": deadline, "reasoning_effort": "low"})]
    (span,) = exporter.get_finished_spans()
    assert (span.attributes["gen_ai.usage.input_tokens"], span.attributes["gen_ai.usage.output_tokens"]) == (9, 4)


# ------------------------------------------------------------------ #
# Purpose / run attribution
# ------------------------------------------------------------------ #


def test_bound_purpose_lands_on_llm_search_and_embedding_spans(
    exporter_and_provider,
):
    """Every provider span says which call site made the call.

    The wrappers are the one wrap point and cannot know their caller, so
    the caller binds its purpose; without it a trace is a list of
    anonymous text_completion rows.
    """
    from inqtrix.observability.context import bind_purpose

    exporter, provider = exporter_and_provider
    llm = _wrap_llm(SUMMARY, provider)
    search = instrument_search(
        FakeSearch(), policy=SUMMARY, tracer_provider=provider
    )
    embeddings = instrument_embeddings(
        FakeEmbeddings(), policy=SUMMARY, tracer_provider=provider
    )
    with bind_purpose("agent_kernel"):
        llm.complete_with_metadata("why?")
        search.search("find things")
        embeddings.embed_query("q")
    spans = exporter.get_finished_spans()
    assert len(spans) == 3
    for span in spans:
        attrs = dict(span.attributes)
        assert attrs["inqtrix.purpose"] == "agent_kernel", span.name
        # Mirrored into the filterable Langfuse namespace.
        assert attrs["langfuse.observation.metadata.purpose"] == "agent_kernel"


def test_purpose_is_absent_when_unbound_and_never_leaks(
    exporter_and_provider,
):
    from inqtrix.observability.context import bind_purpose

    exporter, provider = exporter_and_provider
    llm = _wrap_llm(SUMMARY, provider)
    with bind_purpose("agent_plan"):
        pass
    llm.complete_with_metadata("after the block")
    (span,) = exporter.get_finished_spans()
    attrs = dict(span.attributes)
    assert "inqtrix.purpose" not in attrs
    assert "langfuse.observation.metadata.purpose" not in attrs


def test_a_generation_carries_the_count_its_caller_bound_and_no_other(exporter_and_provider):
    """The kernel's own count of a call's input stands on the generation beside the
    input the provider reports; a call outside the bind carries none."""
    from inqtrix.observability.context import bind_counted_input

    exporter, provider = exporter_and_provider
    llm = _wrap_llm(SUMMARY, provider)
    with bind_counted_input(1234):
        llm.chat([{"role": "user", "content": "hi"}])
    llm.chat([{"role": "user", "content": "hi"}])
    counted, unbound = (dict(span.attributes) for span in exporter.get_finished_spans())

    assert counted.get("inqtrix.context.counted_input_tokens") == 1234
    assert "inqtrix.context.counted_input_tokens" not in unbound


def test_nested_bind_narrows_the_purpose(exporter_and_provider):
    """The structured-call helper narrows the purpose of an enclosing bind
    to its node."""
    from inqtrix.observability.context import bind_purpose

    exporter, provider = exporter_and_provider
    llm = _wrap_llm(SUMMARY, provider)
    with bind_purpose("web_instant"):
        with bind_purpose("agent_citation_repair"):
            llm.complete_with_metadata("repair")
    (span,) = exporter.get_finished_spans()
    attrs = dict(span.attributes)
    assert attrs["inqtrix.purpose"] == "agent_citation_repair"


def test_run_id_from_the_log_context_lands_on_provider_spans(
    exporter_and_provider,
):
    from inqtrix.observability.context import (
        bind_log_context,
        reset_log_context,
    )

    exporter, provider = exporter_and_provider
    llm = _wrap_llm(SUMMARY, provider)
    tokens = bind_log_context(run_id="run_abc")
    try:
        llm.complete_with_metadata("why?")
    finally:
        reset_log_context(tokens)
    (span,) = exporter.get_finished_spans()
    assert dict(span.attributes)["inqtrix.run_id"] == "run_abc"


def test_purpose_survives_copy_context_fan_out(exporter_and_provider):
    """Pool work (the windows of a document analysis) is submitted through
    copy_context(); the bound purpose must travel with it or every
    parallel call is anonymous again."""
    import contextvars
    from concurrent.futures import ThreadPoolExecutor

    from inqtrix.observability.context import bind_purpose

    exporter, provider = exporter_and_provider
    llm = _wrap_llm(SUMMARY, provider)
    with bind_purpose("claim_extract"):
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(
                contextvars.copy_context().run,
                llm.complete_with_metadata,
                "in the pool",
            ).result()
    (span,) = exporter.get_finished_spans()
    attrs = dict(span.attributes)
    assert attrs["inqtrix.purpose"] == "claim_extract"


def test_structured_call_binds_its_node_as_the_purpose(exporter_and_provider):
    """The generation records the purpose of the structured request."""
    from pydantic import BaseModel

    from inqtrix.providers.gateway import ModelGateway
    from tests._process_loop import run_on_configured_loop

    class _Verdict(BaseModel):
        ok: bool

    exporter, provider = exporter_and_provider
    llm = _wrap_llm(SUMMARY, provider)
    gateway = ModelGateway(llm, models=None, platform=None, timeout_seconds=30)
    outcome = run_on_configured_loop(gateway.complete_structured(
        gateway.route("agent_deep_review"), "judge", schema=_Verdict,
    ))
    assert outcome.value is not None and outcome.value.ok is True
    (span,) = exporter.get_finished_spans()
    assert dict(span.attributes)["inqtrix.purpose"] == "agent_deep_review"


class IncompleteLLM(FakeLLM):
    """Every response stops with the given finish reason."""

    def __init__(self, finish_reason: str) -> None:
        super().__init__()
        self.finish_reason = finish_reason

    def complete_with_metadata(self, prompt, **kwargs) -> LLMResponse:
        return replace(
            super().complete_with_metadata(prompt, **kwargs),
            finish_reason=self.finish_reason,
        )

    def complete_structured(self, prompt, **kwargs) -> StructuredLLMResponse:
        return replace(
            super().complete_structured(prompt, **kwargs),
            finish_reason=self.finish_reason,
        )

    def chat(self, messages, **kwargs) -> ChatTurn:
        return replace(super().chat(messages, **kwargs), finish_reason=self.finish_reason)


def _call(llm: TracingLLMProvider, call: str) -> None:
    if call == "chat":
        llm.chat([{"role": "user", "content": "x"}])
    elif call == "complete_structured":
        llm.complete_structured("x", schema={"type": "object"}, schema_name="S")
    else:
        llm.complete_with_metadata("x")


def _metered_call(exporter_and_provider, monkeypatch, finish_reason: str, call: str):
    """Run one call; return its span attributes, metric outcomes and ledger outcomes."""
    from prometheus_client import CollectorRegistry

    from inqtrix.observability import metrics_defs

    exporter, tracer = exporter_and_provider
    registry = CollectorRegistry()
    monkeypatch.setattr(metrics_defs, "_active", metrics_defs.build_call_metrics(registry))
    receipts = []
    monkeypatch.setattr(
        "inqtrix.providers.tracing._usage_sink",
        lambda **data: receipts.append(data),
    )
    llm = TracingLLMProvider(
        IncompleteLLM(finish_reason),
        provider_name="fake",
        policy=SUMMARY,
        tracer_provider=tracer,
    )

    _call(llm, call)

    metric_outcomes = [
        sample.labels["outcome"]
        for metric in registry.collect()
        for sample in metric.samples
        if sample.name == "inqtrix_llm_requests_total" and sample.value
    ]
    return (
        exporter.get_finished_spans()[-1].attributes,
        metric_outcomes,
        [receipt["outcome"] for receipt in receipts],
    )


@pytest.mark.parametrize("call", ["complete_with_metadata", "complete_structured", "chat"])
@pytest.mark.parametrize("finish_reason", ["content_filter", "length"])
def test_a_response_the_provider_stopped_early_is_a_warning_not_a_success(
    exporter_and_provider, monkeypatch, call, finish_reason
):
    # The trace marks the generation WARNING and the metric counts it
    # incomplete. The ledger books the billed call as success: its outcome
    # CHECK has no other value for it, and one rejected row would take the
    # tenant's whole flush with it.
    from inqtrix.observability import semconv

    attrs, metric_outcomes, ledger_outcomes = _metered_call(
        exporter_and_provider, monkeypatch, finish_reason, call
    )

    assert attrs[semconv.LANGFUSE_OBSERVATION_LEVEL] == semconv.OBSERVATION_LEVEL_WARNING
    assert finish_reason in attrs[semconv.LANGFUSE_OBSERVATION_STATUS_MESSAGE]
    assert metric_outcomes == ["incomplete"]
    assert ledger_outcomes == ["success"]


@pytest.mark.parametrize("call", ["complete_with_metadata", "complete_structured", "chat"])
def test_a_finished_response_stays_a_plain_success(exporter_and_provider, monkeypatch, call):
    from inqtrix.observability import semconv

    attrs, metric_outcomes, ledger_outcomes = _metered_call(
        exporter_and_provider, monkeypatch, "stop", call
    )

    assert semconv.LANGFUSE_OBSERVATION_LEVEL not in attrs
    assert metric_outcomes == ["success"]
    assert ledger_outcomes == ["success"]


@pytest.mark.parametrize("cap", [4096, 64], ids=["fits", "cut"])
def test_a_structured_value_keeps_both_views_valid_json(cap):
    """A structure with a JSON text view stays JSON in both views, also when the cap cuts it."""
    from inqtrix.observability import semconv
    from inqtrix.providers.tracing import _set_content

    exporter = InMemorySpanExporter()
    tracer = TracerProvider()
    tracer.add_span_processor(SimpleSpanProcessor(exporter))
    policy = ContentCapturePolicy(configured_capture=True, max_attr_bytes=cap)
    value = {"answer": "x" * 500}

    with tracer.get_tracer("test").start_as_current_span("search") as span:
        _set_content(
            span,
            semconv.INQTRIX_SEARCH_ANSWER,
            value,
            policy,
            json_text_key=semconv.LANGFUSE_OBSERVATION_OUTPUT,
        )

    (finished,) = exporter.get_finished_spans()
    native = finished.attributes[semconv.INQTRIX_SEARCH_ANSWER]
    assert json.loads(finished.attributes[semconv.LANGFUSE_OBSERVATION_OUTPUT]) == native
    assert isinstance(native, str)
    cut = [event for event in finished.events if event.name == semconv.TRUNCATION_EVENT]
    assert (json.loads(native) == value) if cap == 4096 else (len(cut) == 1)



class _ReasoningLLM(LLMProvider):
    """Answers each call with the next reasoning-token figure."""

    def __init__(self, *reasoning: int | None, model: str) -> None:
        self._reasoning = list(reasoning)
        self._model = model

    def complete(self, prompt, **kwargs) -> str:
        return "ok"

    def complete_with_metadata(self, prompt, **kwargs) -> LLMResponse:
        return LLMResponse(
            content="ok",
            prompt_tokens=5,
            completion_tokens=3,
            model=self._model,
            finish_reason="stop",
            reasoning_tokens=self._reasoning.pop(0),
        )

    def chat(self, messages, **kwargs) -> ChatTurn:
        return ChatTurn(
            text="ok",
            finish_reason="stop",
            model=self._model,
            prompt_tokens=5,
            completion_tokens=3,
            reasoning_tokens=self._reasoning.pop(0),
        )

    def supports_tool_calls(self, *, model=None) -> bool:
        return True

    def is_available(self) -> bool:
        return True


@pytest.fixture()
def fresh_thinking_watch(monkeypatch):
    from inqtrix.providers import tracing as tracing_module

    monkeypatch.setattr(tracing_module, "_THINKING_WATCH", tracing_module._ThinkingWatch())


def _levels(*reasoning, effort="high", model="gpt-5.4", reported=None, sampler=None, chat=False):
    from inqtrix.observability import semconv

    exporter = InMemorySpanExporter()
    tracer = TracerProvider(sampler=sampler) if sampler is not None else TracerProvider()
    tracer.add_span_processor(SimpleSpanProcessor(exporter))
    wrapped = TracingLLMProvider(
        _ReasoningLLM(*reasoning, model=reported or model),
        provider_name="openai",
        policy=SUMMARY,
        tracer_provider=tracer,
    )
    for _ in reasoning:
        if chat:
            wrapped.chat([{"role": "user", "content": "Frage"}], reasoning_effort=effort, model=model)
        else:
            wrapped.complete_with_metadata("Frage", reasoning_effort=effort, model=model)
    return [span.attributes.get(semconv.LANGFUSE_OBSERVATION_LEVEL) for span in exporter.get_finished_spans()]


def test_kernel_turns_without_reasoning_are_marked_as_well(fresh_thinking_watch):
    """The kernel's turns go through chat(), the main path of an agent run."""
    assert _levels(0, 0, 0, chat=True) == [None, None, "WARNING"]


def test_answers_without_reasoning_are_marked_from_the_third_and_said_once(fresh_thinking_watch, caplog):
    with caplog.at_level(logging.WARNING, logger="inqtrix.providers.tracing"):
        levels = _levels(0, 0, 0, 0)

    assert levels == [None, None, "WARNING", "WARNING"]
    said = [record.getMessage() for record in caplog.records if "reasoning tokens" in record.getMessage()]
    assert len(said) == 1
    assert "gpt-5.4" in said[0] and "high" in said[0]


@pytest.mark.parametrize(
    ("reasoning", "effort", "model"),
    [
        ((None, None, None), "high", "gpt-5.4"),
        ((0, 0, 0), "low", "gpt-5.4"),
        ((0, 0, 0), "high", "my-deployment"),
        ((0, 0, 7, 0, 0), "high", "gpt-5.4"),
    ],
    ids=["no-figure", "low-effort", "no-card", "reset"],
)
def test_no_verdict_without_three_known_misses_in_a_row(fresh_thinking_watch, reasoning, effort, model):
    assert set(_levels(*reasoning, effort=effort, model=model)) == {None}


def test_a_dated_reported_model_is_judged_by_the_requested_one(fresh_thinking_watch):
    """Providers report dated names a card does not know; the requested name finds it."""
    assert _levels(0, 0, 0, model="gpt-5.4", reported="gpt-5.4-2026-03-05") == [None, None, "WARNING"]


def test_the_watch_says_it_with_tracing_off(fresh_thinking_watch, caplog):
    from opentelemetry.sdk.trace.sampling import ALWAYS_OFF

    with caplog.at_level(logging.WARNING, logger="inqtrix.providers.tracing"):
        assert _levels(0, 0, 0, sampler=ALWAYS_OFF) == []

    assert [record for record in caplog.records if "reasoning tokens" in record.getMessage()]


def test_provider_entry_points_count_a_single_attempt_without_a_tracing_sink():
    from inqtrix.providers.attempts import bind_attempt_observer
    from tests.providers._stream_contract import AttemptRecorder

    recorder = AttemptRecorder()
    simple = instrument_llm(TextOnlyLLM(), provider_name="simple", policy=SUMMARY)
    wrapped = instrument_llm(MetadataLLM(), provider_name="custom", policy=SUMMARY)
    search = instrument_search(FakeSearch(), policy=SUMMARY)
    with bind_attempt_observer(recorder):
        assert simple.is_available() and not recorder.outcomes
        assert simple.complete_with_metadata("question").content == "text-answer"
        assert instrument_llm(wrapped, provider_name="same", policy=SUMMARY).complete("question").startswith("answer")
        assert search.search("question").answer == "the answer"
        assert wrapped.complete_structured("question", schema={}, schema_name="s").parsed == {"ok": True}
    assert [entry.usage.input_tokens for entry in recorder.outcomes] == [None, 11, 9, 3]


@pytest.mark.asyncio
async def test_custom_stream_keeps_the_last_measurement_on_close():
    from contextlib import aclosing
    from inqtrix.harness.contracts.model import ModelDelta, UsageBlock
    from inqtrix.providers.attempts import bind_attempt_observer
    from tests.providers._stream_contract import AttemptRecorder

    class Streaming(FakeLLM):
        async def astream_chat(self, messages, **options):
            for count in (3, 5):
                yield ModelDelta(kind="usage", usage=UsageBlock(input_tokens=2, output_tokens=count))
            yield ModelDelta(kind="text", text="text")

    recorder = AttemptRecorder()
    wrapped = instrument_llm(Streaming(), provider_name="custom", policy=SUMMARY)
    with bind_attempt_observer(recorder):
        async with aclosing(wrapped.astream_chat([])) as parts:
            assert (await anext(parts)).usage.output_tokens == 3
            assert (await anext(parts)).usage.output_tokens == 5
    outcome, = recorder.outcomes
    assert outcome.status == "unknown" and outcome.usage.output_tokens == 5
    assert not outcome.usage.output_final


def test_a_successful_sync_attempt_does_not_inherit_the_callers_exception():
    from inqtrix.providers.attempts import bind_attempt_observer
    from tests.providers._stream_contract import AttemptRecorder

    seen = AttemptRecorder()
    wrapped = instrument_llm(FakeLLM(), provider_name="simple", policy=SUMMARY)
    with bind_attempt_observer(seen):
        try:
            raise ValueError("outside the provider")
        except ValueError:
            assert wrapped.complete("question") == "text-answer"
    assert seen.statuses == ["ok"]


def test_measured_custom_text_and_metadata_each_emit_one_usage_receipt():
    from inqtrix.providers.attempts import bind_attempt_observer
    from tests.providers._stream_contract import AttemptRecorder

    seen = AttemptRecorder()
    wrapped = instrument_llm(MeasuredTextLLM(), provider_name="simple", policy=SUMMARY)
    with bind_attempt_observer(seen):
        wrapped.complete("question")
        delegated = instrument_llm(FakeLLM(), provider_name="simple", policy=SUMMARY)
        delegated.complete_with_metadata("question")
    assert [(entry.usage.input_tokens, entry.usage.output_tokens) for entry in seen.outcomes] == [(11, 7), (11, 7)]


@pytest.mark.asyncio
async def test_a_fallback_stream_does_not_invent_zero_usage_but_an_explicit_zero_is_preserved():
    from inqtrix.harness.contracts.model import ModelDelta, UsageBlock
    from inqtrix.providers.attempts import bind_attempt_observer
    from tests.providers._stream_contract import AttemptRecorder

    class Bare(FakeLLM):
        def chat(self, messages, **kwargs):
            return ChatTurn(text="ok")

    class Explicit(Bare):
        async def astream_chat(self, messages, **kwargs):
            yield ModelDelta(kind="usage", usage=UsageBlock(input_tokens=0, output_tokens=0))
            yield ModelDelta(kind="finish", finish_reason="stop")

    seen = AttemptRecorder()
    with bind_attempt_observer(seen):
        bare = instrument_llm(Bare(), provider_name="simple", policy=SUMMARY)
        await bare.achat([])
        for wrapped in (bare, instrument_llm(Explicit(), provider_name="explicit", policy=SUMMARY)):
            assert [delta async for delta in wrapped.astream_chat([])]
    assert [entry.usage.input_tokens for entry in seen.outcomes] == [None, None, 0]


def test_the_embedding_span_and_ledger_use_the_sdk_measurement(exporter_and_provider, monkeypatch):
    import httpx

    from inqtrix.providers.embeddings import OpenAICompatibleEmbeddings
    from tests.providers._sdk_transport import sdk_async_client

    exporter, provider = exporter_and_provider
    rows = []
    monkeypatch.setattr("inqtrix.providers.tracing._usage_sink", lambda **row: rows.append(row))
    embeddings = OpenAICompatibleEmbeddings(api_key="test-key", base_url="https://embed.invalid")
    embeddings._client = embeddings._client.with_options(http_client=sdk_async_client(lambda _: httpx.Response(
        200, json={"object": "list", "data": [{"object": "embedding", "index": 0, "embedding": [0.1]}],
                   "model": "m", "usage": {"prompt_tokens": 23, "total_tokens": 23}},
    )))
    wrapped = instrument_embeddings(embeddings, policy=SUMMARY, tracer_provider=provider)
    assert wrapped.embed_query("abc") == [0.1]
    span, = exporter.get_finished_spans()
    assert span.attributes["inqtrix.provider.attempts"] == 1
    assert span.attributes["gen_ai.usage.input_tokens"] == 23
    assert [row["input_tokens"] for row in rows] == [23]


def test_the_generation_and_attempt_rows_agree_on_retry_usage(exporter_and_provider, monkeypatch):
    import httpx

    from inqtrix.providers import base
    from tests.providers.test_async_transport import Gateway, _completion, _openai

    exporter, provider = exporter_and_provider
    monkeypatch.setattr(base, "_retry_delay_seconds", lambda *_args, **_kwargs: 0.04)
    rows = []
    monkeypatch.setattr("inqtrix.providers.tracing._usage_sink", lambda **row: rows.append(row))
    billed = httpx.Response(429, json={
        "error": {"message": "busy"},
        "usage": {"prompt_tokens": 7, "completion_tokens": 3,
                  "prompt_tokens_details": {"cached_tokens": 4},
                  "completion_tokens_details": {"reasoning_tokens": 2}},
    })
    llm = instrument_llm(_openai(Gateway(billed, _completion())), provider_name="azure",
                         tracer_provider=provider, policy=SUMMARY)
    assert llm.complete("question") == "ok"
    span, = exporter.get_finished_spans()
    assert span.attributes["inqtrix.provider.attempts"] == len(rows) == 2
    assert span.attributes["inqtrix.capacity.class"] == "exploration"
    assert span.attributes["inqtrix.capacity.wait_count"] == 1
    assert span.attributes["inqtrix.capacity.wait_seconds"] > 0
    assert span.attributes["langfuse.observation.metadata.capacity_wait_count"] == 1
    assert span.attributes["gen_ai.usage.input_tokens"] == sum(row["input_tokens"] for row in rows) == 10
    assert span.attributes["gen_ai.usage.output_tokens"] == sum(row["output_tokens"] for row in rows) == 5
    details = json.loads(span.attributes["langfuse.observation.usage_details"])
    assert details == {"input": 6, "input_cached_tokens": 4, "output": 3, "output_reasoning_tokens": 2, "total": 15}


@pytest.mark.asyncio
async def test_two_independent_requests_in_one_custom_call_each_reach_the_ledger(monkeypatch):
    import time
    from inqtrix.providers.attempts import AttemptUsage, call_with_retries

    class Multiple(FakeLLM):
        manages_provider_attempts = True

        async def acomplete(self, prompt, **kwargs):
            async def send(attempt):
                attempt.usage = AttemptUsage(input_tokens=2, output_tokens=1)
                return "ok"

            replies = []
            for model in ("first", "second"):
                replies.append(await call_with_retries(
                    send, provider_label="test", model=model, operation="complete",
                    deadline=time.monotonic() + 10, outer_deadline=None, timeout_label="test",
                ))
            return " ".join(replies)

    rows = []
    monkeypatch.setattr("inqtrix.providers.tracing._usage_sink", lambda **row: rows.append(row))
    llm = instrument_llm(Multiple(), provider_name="custom", policy=SUMMARY)
    assert await llm.acomplete("q") == "ok ok"
    assert [(r["model"], r["input_tokens"]) for r in rows] == [("first", 2), ("second", 2)]


def test_a_refused_embedding_before_dispatch_books_nothing(monkeypatch):
    from inqtrix.harness.contracts.errors import AgentCancelled

    class Stopped(FakeEmbeddings):
        def embed_query(self, text, **kwargs):
            raise AgentCancelled("Stopped before dispatch.")

    rows = []
    monkeypatch.setattr("inqtrix.providers.tracing._usage_sink", lambda **row: rows.append(row))
    with pytest.raises(AgentCancelled):
        instrument_embeddings(Stopped(), policy=SUMMARY).embed_query("abc")
    assert rows == []


def test_a_broken_usage_sink_never_replaces_the_response_or_the_failure(monkeypatch, caplog):
    def fail(**row):
        raise RuntimeError("sink broke")

    monkeypatch.setattr("inqtrix.providers.tracing._usage_sink", fail)
    wrapped = instrument_llm(FakeLLM(), provider_name="custom", policy=SUMMARY)
    assert wrapped.complete("hello") == "text-answer"
    broken = instrument_llm(FakeLLM(fail=True), provider_name="custom", policy=SUMMARY)
    with pytest.raises(RuntimeError, match="backend down"):
        broken.complete_with_metadata("question")
    assert any("usage" in record.message.lower() for record in caplog.records)
