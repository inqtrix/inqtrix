"""The generation of a streamed chat turn: its output starts at the first content, and it holds no context over a yield.

The streams come from the scripted provider of ``tests/providers/_stream_contract.py``, through the one
retry loop; each test reads its spans from a tracer of its own.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from inqtrix.observability import semconv
from inqtrix.observability.content import ContentCapturePolicy
from inqtrix.providers import base as provider_base
from inqtrix.providers.tracing import TracingLLMProvider
from tests.providers._stream_contract import Request, ScriptedStreamProvider, collect, finish, text, usage

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MESSAGES = [{"role": "user", "content": "Wie stehen die Zölle?"}]


@pytest.fixture()
def traced_with_spans():
    exporter = InMemorySpanExporter()
    tracer = TracerProvider()
    tracer.add_span_processor(SimpleSpanProcessor(exporter))

    def traced(provider: ScriptedStreamProvider) -> TracingLLMProvider:
        return TracingLLMProvider(
            provider,
            provider_name="scripted",
            policy=ContentCapturePolicy(configured_capture=False, max_attr_bytes=32_768),
            tracer_provider=tracer,
        )

    yield traced, exporter
    tracer.shutdown()


def _completion_start_ns(span) -> int:
    stamp = datetime.fromisoformat(json.loads(span.attributes[semconv.LANGFUSE_OBSERVATION_COMPLETION_START_TIME]))
    return (stamp - _EPOCH) // timedelta(microseconds=1) * 1_000


@pytest.mark.asyncio
@pytest.mark.usefixtures("standalone_provider_calls")
async def test_the_generation_starts_at_the_first_content_delta(traced_with_spans, monkeypatch) -> None:
    """Neither an attempt that failed before its first delta nor a delta without content starts the output:
    the completion start is the first content of the attempt that delivered the turn, and the generation
    closes with its attempts and its usage."""
    monkeypatch.setattr(provider_base, "_retry_delay_seconds", lambda *_args: 0.0)
    traced, exporter = traced_with_spans
    failed = Request(end=httpx.ConnectError("refused"), pause=0.1)
    answered = Request(deltas=(text(""), text("Die Zölle steigen."), usage(30, 8), finish()), pause=0.1)

    await collect(traced(ScriptedStreamProvider(failed, answered)).astream_chat(_MESSAGES))

    (span,) = exporter.get_finished_spans()
    content_sent = answered.sent_ns[1]
    # The stamp keeps microseconds; the content left the provider before the wrapper saw it.
    assert content_sent - 1_000 < _completion_start_ns(span) < content_sent + 50_000_000
    assert span.attributes[semconv.INQTRIX_PROVIDER_ATTEMPTS] == 2
    assert (
        span.attributes[semconv.GEN_AI_USAGE_INPUT_TOKENS],
        span.attributes[semconv.GEN_AI_USAGE_OUTPUT_TOKENS],
    ) == (30, 8)


@pytest.mark.asyncio
@pytest.mark.usefixtures("standalone_provider_calls")
async def test_a_cancel_mid_stream_ends_the_generation_without_detach_warnings(traced_with_spans, caplog) -> None:
    """The consumer stops mid-stream and the stream is closed from another task: the generation ends once,
    as cancelled and without an error, with its completion start and its attempt, and no context of it is
    left to detach."""
    traced, exporter = traced_with_spans
    request = Request(deltas=(text("Erst"), text("dann")), silent=True)
    stream = traced(ScriptedStreamProvider(request)).astream_chat(_MESSAGES)
    received = asyncio.Event()

    async def consume() -> None:
        async for _delta in stream:
            received.set()
            await asyncio.Event().wait()

    consumer = asyncio.ensure_future(consume())
    # Bounded: a stream that never delivers would leave the test waiting for ever.
    await asyncio.wait_for(received.wait(), 2)
    consumer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await consumer
    caplog.set_level(logging.ERROR, logger="opentelemetry")
    await stream.aclose()

    (span,) = exporter.get_finished_spans()
    assert span.attributes[semconv.INQTRIX_OUTCOME] == semconv.OUTCOME_CANCELLED
    assert span.status.is_ok
    assert semconv.LANGFUSE_OBSERVATION_COMPLETION_START_TIME in span.attributes
    assert span.attributes[semconv.INQTRIX_PROVIDER_ATTEMPTS] == 1
    assert request.closed
    assert [record.getMessage() for record in caplog.records if record.name.startswith("opentelemetry")] == []
