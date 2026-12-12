"""FastAPI's own telemetry stays off in both servers and at the web edge.

From FastAPI 0.165 on an app records spans, metrics and logs of every request
by itself as soon as a tracer provider is set, which the observability setup
does for its own traces. The servers switch that off, so a request leaves no
record beside the spans the tracing legend describes; the edge too, where an
auto-instrumentation could set a provider.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

pytest.importorskip("opentelemetry.sdk")

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from inqtrix.server.stacks import create_multi_stack_app
from inqtrix_web_gateway.app import build_app
from tests.contract._app import make_contract_client
from tests.test_server_multi_stack import _bundle, _make_settings


def _tracer_provider(monkeypatch: pytest.MonkeyPatch) -> InMemorySpanExporter:
    # The process looks as if the observability setup had set its provider;
    # FastAPI finds it through the same call.
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: provider)
    return exporter


def _spans_of_fastapi(exporter: InMemorySpanExporter) -> list[str]:
    return [
        span.name
        for span in exporter.get_finished_spans()
        if span.instrumentation_scope is not None and span.instrumentation_scope.name == "fastapi"
    ]


def test_a_request_to_the_server_leaves_no_span_of_fastapi(monkeypatch):
    exporter = _tracer_provider(monkeypatch)

    with make_contract_client() as client:
        assert client.get("/health").status_code == 200

    assert _spans_of_fastapi(exporter) == []


def test_a_request_to_the_multi_stack_server_leaves_no_span_of_fastapi(monkeypatch):
    exporter = _tracer_provider(monkeypatch)
    app = create_multi_stack_app(
        settings=_make_settings(), stacks={"stack_a": _bundle("a")}, default_stack="stack_a"
    )

    with TestClient(app) as client:
        assert client.get("/v1/stacks").status_code == 200

    assert _spans_of_fastapi(exporter) == []


def test_a_request_to_the_web_edge_leaves_no_span_of_fastapi(monkeypatch, tmp_path):
    exporter = _tracer_provider(monkeypatch)
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><html><body>app</body></html>", encoding="utf-8")

    with TestClient(build_app(dist, "http://api.internal")) as client:
        assert client.get("/").status_code == 200

    assert _spans_of_fastapi(exporter) == []

