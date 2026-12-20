"""A call the host makes on its own names its purpose, and the purpose names the call.

The id is the name a repeated attempt of the same call is recognized by. A call the
host makes on its own, such as listing the collections for an approval card, is no
call of the model, also when it happens inside a tool call. Without a purpose there
is no such call: inside a tool call it would pass for the model's call of another
operation, past the approval and the guards of that operation.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from inqtrix.agents.kernel.deps import acall_operation
from tests.harness.dispatch_probe import ProbeOut, catalog, completed, segment, spec
from tests._process_loop import run_on_configured_loop


def _recording(seen: list[tuple[str, str]]):
    async def handler(payload, call):
        seen.append((call.invocation.invocation_id, call.invocation.origin))
        return completed(ProbeOut(text=payload.text))

    return catalog(spec("probe.read", handler))


def _tool_call(call_id: str) -> SimpleNamespace:
    from inqtrix.agents.kernel.tool_spans import KernelToolSpans

    return SimpleNamespace(
        tool_call={"id": call_id, "name": "probe", "args": {}},
        tool=object(),
        runtime=SimpleNamespace(context=SimpleNamespace(spans=KernelToolSpans())),
    )


def test_a_call_without_purpose_is_refused_also_inside_a_tool_call():
    pytest.importorskip("langchain")
    from inqtrix.harness.runtime.middleware.spans import KernelToolSpanMiddleware

    seen: list[tuple[str, str]] = []
    deps = SimpleNamespace(plugin_registry=_recording(seen), execution=segment())

    async def unnamed(request):
        return await acall_operation(deps, "probe.read", {"text": "x"}, purpose="")

    with pytest.raises(ValueError, match="names its purpose"):
        run_on_configured_loop(KernelToolSpanMiddleware().awrap_tool_call(_tool_call("call_a"), unnamed))
    with pytest.raises(ValueError, match="names its purpose"):
        run_on_configured_loop(acall_operation(deps, "probe.read", {"text": "x"}, purpose=""))

    assert seen == []


def test_a_host_call_names_its_purpose_also_inside_a_tool_call():
    pytest.importorskip("langchain")
    from inqtrix.harness.runtime.middleware.spans import KernelToolSpanMiddleware

    seen: list[tuple[str, str]] = []
    deps = SimpleNamespace(plugin_registry=_recording(seen), execution=segment())

    async def named(request):
        return await acall_operation(deps, "probe.read", {"text": "x"}, purpose="approval_scope")

    run_on_configured_loop(KernelToolSpanMiddleware().awrap_tool_call(_tool_call("call_a"), named))
    run_on_configured_loop(acall_operation(deps, "probe.read", {"text": "x"}, purpose="collection_catalog"))

    (inside, outside) = seen
    assert inside[0].startswith("host:approval_scope:run_1:") and inside[1] == "host"
    assert outside[0].startswith("host:collection_catalog:run_1:") and outside[1] == "host"


def test_a_host_call_outside_the_model_loop_reads_the_segment_it_names():
    """The kernel also calls operations before and after its model loop: the call carries the
    context of the segment it names, and its handler meets that segment's host there."""
    seen: list[object] = []

    async def handler(payload, call):
        seen.append(call.ctx.host)
        return completed(ProbeOut(text=payload.text))

    host = object()
    deps = SimpleNamespace(plugin_registry=catalog(spec("probe.read", handler)))
    deps.execution = dataclasses.replace(segment(), host=host)
    run_on_configured_loop(acall_operation(deps, "probe.read", {"text": "x"}, purpose="collection_catalog"))

    assert seen == [host]
