"""Who called decides who asks for the user's approval: the graph, dispatch, or nobody.

The model's calls are asked by the approval middleware of the graph, so dispatch does not ask
again. A workflow's call is asked by dispatch, under the same rule of the operation. The host's
own call asks nobody, and so it may only read.
"""

from __future__ import annotations

import dataclasses

import pytest

from inqtrix.harness import dispatch, invocation_for
from inqtrix.harness.contracts.context import PolicySnapshot
from inqtrix.harness.contracts.errors import ErrorCode, OperationError
from inqtrix.harness.contracts.operations import ApprovalRule, Effect, GateMode
from tests.harness.dispatch_probe import ProbeEvents, answering, catalog, invocation, segment, spec

GATED_IN_STRICT = ApprovalRule(strict=GateMode.GATE, balanced=GateMode.FREE, autonomous=GateMode.FREE)
GATED_IN_BALANCED = ApprovalRule(strict=GateMode.FREE, balanced=GateMode.GATE, autonomous=GateMode.FREE)


def _registry(calls: list, *, approval: ApprovalRule = GATED_IN_STRICT, **changes):
    return catalog(dataclasses.replace(spec("probe.read", answering(calls=calls)), approval=approval, **changes))


def _call(origin: str):
    return dataclasses.replace(invocation("probe.read"), origin=origin)


def _segment(autonomy: str = "", **changes):
    return dataclasses.replace(segment(**changes), policy=PolicySnapshot(autonomy=autonomy))


@pytest.mark.asyncio
async def test_a_model_call_is_not_asked_again_by_dispatch():
    """The graph asked already, or its mode lets the call run: a second question would ask twice."""
    calls: list = []

    await dispatch(_registry(calls), "probe.read", {"text": "x"}, _call("model"), _segment("strict"))

    assert len(calls) == 1


@pytest.mark.asyncio
async def test_a_workflow_call_the_rule_gates_fails_before_its_handler_and_says_so():
    calls: list = []
    events = ProbeEvents()
    registry = _registry(calls, effect=Effect.WRITE, idempotent=False)

    with pytest.raises(OperationError) as refused:
        await dispatch(registry, "probe.read", {"text": "x"}, _call("workflow"), _segment("strict", events=events))

    assert (refused.value.code, calls, events.emitted) == (ErrorCode.APPROVAL_REQUIRED, [], [])
    assert "needs the user's approval in this mode" in refused.value.model_text()


@pytest.mark.asyncio
async def test_a_workflow_call_runs_in_a_mode_its_rule_leaves_free():
    calls: list = []

    await dispatch(_registry(calls), "probe.read", {"text": "x"}, _call("workflow"), _segment("balanced"))

    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("approval", "gated"), [(GATED_IN_BALANCED, True), (dataclasses.replace(GATED_IN_STRICT, strict=GateMode.FREE), False)],
                         ids=["gated-in-one-mode", "free-in-every-mode"])
async def test_without_the_runs_mode_a_workflow_call_asks_wherever_its_rule_asks(approval, gated):
    calls: list = []
    registry = _registry(calls, approval=approval)

    if gated:
        with pytest.raises(OperationError) as refused:
            await dispatch(registry, "probe.read", {"text": "x"}, _call("workflow"), segment())
        assert (refused.value.code, calls) == (ErrorCode.APPROVAL_REQUIRED, [])
    else:
        await dispatch(registry, "probe.read", {"text": "x"}, _call("workflow"), segment())
        assert len(calls) == 1


@pytest.mark.asyncio
async def test_a_workflow_call_counts_no_grant_for_the_run():
    """A grant is given at a card, and no card is shown for a workflow's call."""
    calls: list = []
    rule = ApprovalRule(strict=GateMode.GATE, balanced=GateMode.GATE_UNLESS_GRANTED, autonomous=GateMode.FREE)

    with pytest.raises(OperationError) as refused:
        await dispatch(_registry(calls, approval=rule), "probe.read", {"text": "x"}, _call("workflow"), _segment("balanced"))

    assert (refused.value.code, calls) == (ErrorCode.APPROVAL_REQUIRED, [])


@pytest.mark.asyncio
async def test_the_host_reads_without_asking_even_where_the_rule_gates():
    calls: list = []

    await dispatch(_registry(calls), "probe.read", {"text": "x"}, _call("host"), _segment("strict"))

    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("effect", "idempotent"),
    [(Effect.WRITE, False), (Effect.WRITE, True), (Effect.READ, False)],
    ids=["write", "write-that-may-repeat", "read-that-must-not-repeat"],
)
async def test_the_host_may_only_read_on_its_own(effect, idempotent):
    """Nobody is asked about a host call, so it may neither change anything nor be one that must not repeat."""
    calls: list = []
    registry = _registry(calls, approval=dataclasses.replace(GATED_IN_STRICT, strict=GateMode.GATE), effect=effect, idempotent=idempotent)

    with pytest.raises(OperationError) as refused:
        await dispatch(registry, "probe.read", {"text": "x"}, _call("host"), _segment("autonomous"))

    assert (refused.value.code, calls) == (ErrorCode.POLICY_DENIED, [])


def test_a_call_without_a_tool_call_id_is_the_hosts_own():
    registry = catalog(spec("probe.read", answering()))

    assert invocation_for(registry, "probe.read", {"text": "x"}, run_id="run_1", tool_call_id="call_1").origin == "model"
    assert invocation_for(registry, "probe.read", {"text": "x"}, run_id="run_1", purpose="collection_catalog").origin == "host"
