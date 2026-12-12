"""A call the host makes on its own names its purpose, and the purpose names the call.

The id is the name a repeated attempt of the same call is recognized by. A call the
host makes on its own, such as listing the collections for an approval card, is no
call of the model, also when it happens inside a tool call. Without a purpose there
is no such call: inside a tool call it would pass for the model's call of another
operation, past the approval and the guards of that operation.
"""

from __future__ import annotations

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
    return SimpleNamespace(tool_call={"id": call_id, "name": "probe", "args": {}}, tool=object())


def test_a_call_without_purpose_is_refused_also_inside_a_tool_call():
    pytest.importorskip("langchain")
    from inqtrix.agents.kernel.middleware import KernelToolSpanMiddleware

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
    from inqtrix.agents.kernel.middleware import KernelToolSpanMiddleware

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
    """The kernel also calls operations before and after its model loop, where no tool binds
    the segment: the call itself carries the deps it names, and leaves no binding behind."""
    from inqtrix.agents.kernel.deps import bound_kernel_deps, set_kernel_deps

    seen: list[object] = []

    async def handler(payload, call):
        seen.append(bound_kernel_deps())
        return completed(ProbeOut(text=payload.text))

    deps = SimpleNamespace(plugin_registry=catalog(spec("probe.read", handler)), execution=segment())
    outer = bound_kernel_deps()
    set_kernel_deps(None)  # No model loop runs: nothing binds this segment.
    try:
        run_on_configured_loop(acall_operation(deps, "probe.read", {"text": "x"}, purpose="collection_catalog"))
        left_behind = bound_kernel_deps()
    finally:
        set_kernel_deps(outer)

    assert seen == [deps]
    assert left_behind is None
