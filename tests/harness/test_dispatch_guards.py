"""Every guard of the catalog meets every call, and one refusal stops it before it starts.

A guard only refuses: the call path asks all of them, in the order their plugins were
registered, and the first refusal ends the call as a policy denial before any lock, attempt
marker or handler. The trace names the guard that refused.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from inqtrix.harness import PluginRegistry, dispatch
from inqtrix.harness.contracts.errors import ErrorCode, OperationError
from inqtrix.harness.contracts.events import TOOL_ATTEMPT_EVENT
from inqtrix.harness.contracts.operations import Effect
from inqtrix.harness.contracts.plugins import PLUGIN_CONTRACT_VERSION, PluginManifest
from inqtrix.harness.contracts.telemetry import INQTRIX_TOOL_FAILURE_CODE, INQTRIX_TOOL_GUARD
from tests.harness.dispatch_probe import ProbeEvents, answering, invocation, segment, spec


dispatch_module = importlib.import_module("inqtrix.harness.dispatch")


@dataclass(frozen=True)
class _Guard:
    guard_id: str
    reason: str | None = None
    asked: list = field(default_factory=list, compare=False)

    def deny(self, spec, invocation, ctx):
        self.asked.append(spec.operation_id)
        return self.reason


def _manifest(plugin_id: str, *operations, guards=()) -> PluginManifest:
    return PluginManifest(
        plugin_id=plugin_id,
        version="1.0.0",
        contract_version=PLUGIN_CONTRACT_VERSION,
        namespaces=(plugin_id,),
        requires=(),
        operations=operations,
        guards=tuple(guards),
    )


def _catalog(*manifests: PluginManifest) -> PluginRegistry:
    registry = PluginRegistry()
    for manifest in manifests:
        registry.register_plugin(manifest)
    registry.freeze()
    return registry


class _Span:
    def __init__(self) -> None:
        self.attributes: dict[str, object] = {}

    def is_recording(self) -> bool:
        return True

    def set_attribute(self, key: str, value: object) -> None:
        self.attributes[key] = value


@pytest.mark.asyncio
async def test_every_guard_is_asked_and_one_refusal_stops_the_call(monkeypatch):
    span = _Span()
    monkeypatch.setattr(dispatch_module, "_trace", SimpleNamespace(get_current_span=lambda: span))
    calls: list = []
    allows, refuses = _Guard("alpha.allow"), _Guard("beta.refuse", "Not in this run.")
    registry = _catalog(
        _manifest("probe", spec("probe.read", answering(calls=calls)), guards=[allows]),
        _manifest("beta", guards=[refuses]),
    )

    with pytest.raises(OperationError) as refused:
        await dispatch(registry, "probe.read", {"text": "x"}, invocation("probe.read"), segment())

    assert (refused.value.code, refused.value.message) == (ErrorCode.POLICY_DENIED, "Not in this run.")
    assert refused.value.model_text().startswith("Tool blocked: Not in this run.")
    assert (allows.asked, refuses.asked, calls) == (["probe.read"], ["probe.read"], [])
    # The trace says which rule refused the call.
    assert (span.attributes[INQTRIX_TOOL_GUARD], span.attributes[INQTRIX_TOOL_FAILURE_CODE]) == (
        "beta.refuse", "policy_denied",
    )


@pytest.mark.asyncio
async def test_a_call_no_guard_refuses_runs():
    calls: list = []
    registry = _catalog(_manifest("probe", spec("probe.read", answering(calls=calls)), guards=[_Guard("alpha.allow")]))

    result = await dispatch(registry, "probe.read", {"text": "x"}, invocation("probe.read"), segment())

    assert result.output.text == "x"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_a_refused_write_leaves_no_attempt_marker():
    """A refused call never started: a later attempt of it is no repetition."""
    events = ProbeEvents()
    calls: list = []
    registry = _catalog(
        _manifest(
            "probe",
            spec("probe.write", answering(calls=calls), effect=Effect.WRITE, idempotent=False),
            guards=[_Guard("alpha.refuse", "Not now.")],
        )
    )

    with pytest.raises(OperationError):
        await dispatch(registry, "probe.write", {"text": "x"}, invocation("probe.write"), segment(events=events))

    assert [event for event, _data in events.emitted if event == TOOL_ATTEMPT_EVENT] == []
    assert calls == []


@pytest.mark.asyncio
async def test_only_none_lets_a_call_pass():
    """A guard that answers with an empty text still refuses: the contract knows no other way to allow."""
    calls: list = []
    registry = _catalog(_manifest("probe", spec("probe.read", answering(calls=calls)), guards=[_Guard("alpha.empty", "")]))

    with pytest.raises(OperationError) as refused:
        await dispatch(registry, "probe.read", {"text": "x"}, invocation("probe.read"), segment())

    assert (refused.value.code, calls) == (ErrorCode.POLICY_DENIED, [])


def test_the_guards_of_every_plugin_apply_in_registration_order():
    first, second, third = _Guard("alpha.one"), _Guard("alpha.two"), _Guard("beta.one")
    registry = _catalog(
        _manifest("alpha", spec("alpha.read", answering()), guards=[first, second]),
        _manifest("beta", spec("beta.read", answering()), guards=[third]),
    )

    assert [guard.guard_id for guard in registry.guards_for(registry.operation("alpha.read"))] == [
        "alpha.one", "alpha.two", "beta.one",
    ]


def test_a_guard_id_declared_twice_stops_the_start():
    """The trace names the guard that refused: two of one name could not be told apart."""
    registry = PluginRegistry()
    with pytest.raises(ValueError, match="guard id 'alpha.one' is declared twice"):
        registry.register_plugin(_manifest("alpha", guards=[_Guard("alpha.one"), _Guard("alpha.one")]))
    registry.register_plugin(_manifest("alpha", guards=[_Guard("alpha.one")]))
    with pytest.raises(ValueError, match="guard id 'alpha.one' is registered by another plugin"):
        registry.register_plugin(_manifest("beta", guards=[_Guard("alpha.one")]))
    registry.freeze()
    assert [guard.guard_id for guard in registry.guards_for(None)] == ["alpha.one"]
