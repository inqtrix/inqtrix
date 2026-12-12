"""A call the kernel makes on its own is a step of its own in the trace.

The call path marks the span the call runs in with the operation it ran: for a
model's call, its tool span. A call the host makes on its own, such as listing
the collections for an approval card or for the first message, has no tool
span: it opens one of its own, naming the operation and the purpose, and
leaves the span of the run, or of a tool it happens inside, as it was.
"""

from __future__ import annotations

import pytest

from inqtrix.agents.kernel.deps import acall_operation
from inqtrix.harness.contracts.telemetry import (
    INQTRIX_OPERATION_PURPOSE,
    INQTRIX_TOOL_CAPABILITY,
    INQTRIX_TOOL_SPEC_VERSION,
)
from tests._process_loop import run_on_configured_loop
from tests._tracing_helpers import ProxyTrace, in_memory_provider
from tests.harness.dispatch_probe import ProbeOut, catalog, completed, segment, spec

pytest.importorskip("opentelemetry.sdk")


async def _echo(payload, call):
    return completed(ProbeOut(text=payload.text))


@pytest.fixture
def traced(monkeypatch):
    """Spans opened through ``inqtrix.observability.otel`` land in a local exporter."""
    from inqtrix.observability import otel

    provider, exporter = in_memory_provider()
    monkeypatch.setattr(otel, "_otel_trace", ProxyTrace(provider))
    return provider.get_tracer("test"), exporter


def _deps():
    from types import SimpleNamespace

    return SimpleNamespace(plugin_registry=catalog(spec("probe.read", _echo)), execution=segment())


def test_a_host_call_opens_its_own_span_under_the_run(traced):
    tracer, exporter = traced

    with tracer.start_as_current_span("run segment"):
        run_on_configured_loop(acall_operation(_deps(), "probe.read", {"text": "x"}, purpose="collection_catalog"))

    spans = {span.name: span for span in exporter.get_finished_spans()}
    run, host = spans["run segment"], spans["probe.read"]
    assert INQTRIX_TOOL_CAPABILITY not in dict(run.attributes or {})
    assert host.parent is not None and host.parent.span_id == run.context.span_id
    assert dict(host.attributes or {}) == {
        INQTRIX_TOOL_CAPABILITY: "probe.read",
        INQTRIX_OPERATION_PURPOSE: "collection_catalog",
        INQTRIX_TOOL_SPEC_VERSION: 1,
    }


def test_a_host_call_inside_a_tool_leaves_the_tool_span_as_it_was(traced):
    tracer, exporter = traced

    with tracer.start_as_current_span("execute_tool probe") as tool:
        tool.set_attribute(INQTRIX_TOOL_CAPABILITY, "probe.tool")
        run_on_configured_loop(acall_operation(_deps(), "probe.read", {"text": "x"}, purpose="approval_scope"))

    spans = {span.name: span for span in exporter.get_finished_spans()}
    assert dict(spans["execute_tool probe"].attributes or {}) == {INQTRIX_TOOL_CAPABILITY: "probe.tool"}
    assert spans["probe.read"].attributes[INQTRIX_OPERATION_PURPOSE] == "approval_scope"


def test_a_model_tool_call_marks_the_tool_span_it_runs_in(traced):
    """A model's call reaches its operation through the tool's binding, with the tool call's id: it
    marks its tool span and opens none."""
    from inqtrix import harness
    from inqtrix.agents.kernel.deps import run_coro

    tracer, exporter = traced
    deps = _deps()
    invocation = harness.invocation_for(
        deps.plugin_registry, "probe.read", {"text": "x"}, run_id="run_1", tool_call_id="call_1"
    )

    with tracer.start_as_current_span("execute_tool probe"):
        run_coro(harness.dispatch(deps.plugin_registry, "probe.read", {"text": "x"}, invocation, deps.execution))

    (tool,) = exporter.get_finished_spans()
    assert dict(tool.attributes or {}) == {
        INQTRIX_TOOL_CAPABILITY: "probe.read",
        INQTRIX_TOOL_SPEC_VERSION: 1,
    }
