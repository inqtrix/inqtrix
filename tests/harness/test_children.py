"""Waiting for the children of a run: the run parks while any of them still runs."""

from __future__ import annotations

import asyncio
import dataclasses
from types import SimpleNamespace
from typing import Any

import pytest

from inqtrix.harness import await_outcomes, submit_child_once
from inqtrix.harness.contracts.context import PolicySnapshot
from inqtrix.harness.contracts.errors import ErrorCode, OperationError
from inqtrix.harness.contracts.workflows import ChildOutcome, ChildRequest, ChildStatus, DeferredChildren

PARENT = SimpleNamespace(run_id="run_parent")


class _Port:
    """A child-run port whose children stand where the test puts them."""

    def __init__(self, states: dict[str, ChildStatus]) -> None:
        self.states = states

    async def submit_once(self, ctx: Any, request: Any) -> str:
        raise AssertionError("waiting starts no child")

    async def outcome(self, ctx: Any, child_run_id: str) -> ChildOutcome:
        return ChildOutcome(child_run_id=child_run_id, status=self.states[child_run_id])


def test_the_run_parks_while_any_child_still_runs_and_names_the_open_ones() -> None:
    port = _Port(
        {"a": ChildStatus.COMPLETED, "b": ChildStatus.PENDING, "c": ChildStatus.FAILED, "d": ChildStatus.PENDING}
    )
    with pytest.raises(DeferredChildren) as raised:
        asyncio.run(await_outcomes(PARENT, port, ("a", "b", "c", "d")))
    assert raised.value.child_run_ids == ("b", "d")


def test_a_call_finds_its_children_bound_to_the_segment_port_and_none_without_one() -> None:
    from inqtrix.harness import dispatch
    from tests.harness.dispatch_probe import ProbeOut, catalog, completed, invocation, segment, spec

    seen: list[Any] = []

    async def handler(payload, call):
        seen.append(call.children)
        return completed(ProbeOut(text=payload.text))

    registry = catalog(spec("probe.read", handler))
    port = _Port({})
    with_port = dataclasses.replace(segment(), children=port)
    asyncio.run(dispatch(registry, "probe.read", {"text": "x"}, invocation("probe.read"), segment()))
    asyncio.run(dispatch(registry, "probe.read", {"text": "x"}, invocation("probe.read"), with_port))

    assert seen[0] is None
    assert (seen[1].port, seen[1].ctx) == (port, with_port)


def test_terminal_children_come_back_in_the_order_they_were_asked_for() -> None:
    port = _Port({"a": ChildStatus.CANCELLED, "b": ChildStatus.COMPLETED})
    outcomes = asyncio.run(await_outcomes(PARENT, port, ("b", "a")))
    assert [(outcome.child_run_id, outcome.status) for outcome in outcomes] == [
        ("b", ChildStatus.COMPLETED),
        ("a", ChildStatus.CANCELLED),
    ]


class _Recording(_Port):
    """A port that records which children it was asked to submit."""

    def __init__(self) -> None:
        super().__init__({})
        self.submitted: list[str] = []

    async def submit_once(self, ctx: Any, request: Any) -> str:
        self.submitted.append(request.workflow_id)
        return "run_child_1"


_RESEARCH = ChildRequest(origin_key="call_1", workflow_id="research", question="Q")


@pytest.mark.parametrize(
    "policy",
    [None, PolicySnapshot(child_workflows=frozenset({"knowledge"}))],
    ids=["no rules", "undeclared workflow"],
)
def test_no_child_starts_without_rules_or_in_a_workflow_its_parent_does_not_declare(policy) -> None:
    """Refused before the port sees it: a child never runs beside its parent's rules."""
    port = _Recording()
    with pytest.raises(OperationError) as raised:
        asyncio.run(submit_child_once(SimpleNamespace(run_id="run_parent", policy=policy), port, _RESEARCH))
    assert (raised.value.code, port.submitted) == (ErrorCode.POLICY_DENIED, [])


def test_a_child_in_a_declared_workflow_is_submitted() -> None:
    port = _Recording()
    ctx = SimpleNamespace(run_id="run_parent", policy=PolicySnapshot(child_workflows=frozenset({"research"})))
    assert asyncio.run(submit_child_once(ctx, port, _RESEARCH)) == "run_child_1"
    assert port.submitted == ["research"]
