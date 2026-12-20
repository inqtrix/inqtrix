"""The kernel's middleware is composed by place, and every place keeps what it guarantees.

A wrapping place encloses the model call or a tool call and adds no graph node, so the per-turn
super-step price and the checkpointed node names stay fixed; the node places are pinned with the
graph itself (``workflow_contracts.json``). Among the wraps the order is the guarantee: the span
encloses every tool layer that can change a result, the model turn's activity brackets the whole
model boundary, a compaction pass included, and recovery retries only the provider call. Under
``astream`` LangGraph runs a node hook without an awaited twin synchronously on the loop, which
stalls every run of the process; no middleware of the graph brings one unless it is named here.
"""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("langchain")

from langchain.agents.middleware import AgentMiddleware  # noqa: E402

from inqtrix.harness.runtime.graph_build import (
    KERNEL_WORKFLOW,
    MiddlewareContribution,
    MiddlewareSlot,
    MiddlewareSlotError,
    check_slots,
    compose_middleware,
    kernel_contributions,
)
from tests._catalog import kernel_turn_middleware  # noqa: E402
from inqtrix.agents.prompts import KERNEL_TODO_TEXTS  # noqa: E402

SYNC_ONLY_NODE_HOOKS: dict[str, str] = {}
"""Middleware of the kernel graph whose node hook has no awaited twin, by name, with the reason it may stand."""

_HOOK_TWINS = (
    ("before_agent", "abefore_agent"),
    ("before_model", "abefore_model"),
    ("after_model", "aafter_model"),
    ("after_agent", "aafter_agent"),
)


def _contributions() -> list[MiddlewareContribution]:
    """The kernel's contributions with every member a conversation in production has."""
    return kernel_contributions(
        conversation=True,
        tool_budget=True,
        uncounted_tools=frozenset(),
        context_keep_messages=6,
        interrupt_on={"write_canvas": True},
        turn_middleware=kernel_turn_middleware(),
        todo_texts=KERNEL_TODO_TEXTS,
    )


def _overriding(middleware: list[Any], *hooks: str) -> list[str]:
    return [
        each.name
        for each in middleware
        if any(getattr(type(each), hook) is not getattr(AgentMiddleware, hook) for hook in hooks)
    ]


def test_no_wrap_of_the_kernel_adds_a_graph_node():
    contributions = _contributions()

    check_slots(contributions)
    assert [each.contribution_id for each in contributions] == [each.factory().name for each in contributions]


def test_a_wrap_that_adds_a_graph_node_is_refused():
    class Gate(AgentMiddleware):
        async def aafter_model(self, state: Any, runtime: Any) -> None:
            return None

    stray = MiddlewareContribution("Gate", MiddlewareSlot.MODEL_PHYSICAL, 9, frozenset({KERNEL_WORKFLOW}), Gate)

    with pytest.raises(MiddlewareSlotError, match="Gate wraps at model_physical but adds graph nodes through aafter_model"):
        check_slots([*_contributions(), stray])


def test_the_wraps_keep_their_order():
    composed = compose_middleware(KERNEL_WORKFLOW, _contributions())

    assert _overriding(composed, "wrap_model_call", "awrap_model_call") == [
        "KernelModelTurnMiddleware",
        "TodoListMiddleware",
        "KernelToolBudgetMiddleware",
        "InqtrixCompactionMiddleware",
        "KernelModelRecoveryMiddleware",
    ]
    assert _overriding(composed, "wrap_tool_call", "awrap_tool_call") == [
        "KernelToolSpanMiddleware",
        "HumanInTheLoopMiddleware",
    ]


def test_a_place_outranks_the_order_within_another():
    def at(name: str, slot: MiddlewareSlot, order: int) -> MiddlewareContribution:
        return MiddlewareContribution(name, slot, order, frozenset({KERNEL_WORKFLOW}), lambda: name)

    composed = compose_middleware(
        KERNEL_WORKFLOW,
        [
            at("inner", MiddlewareSlot.MODEL_PHYSICAL, 0),
            at("outer", MiddlewareSlot.MODEL_LOGICAL, 5),
            at("span", MiddlewareSlot.TOOL_VISIBLE, 9),
        ],
    )

    assert composed == ["span", "outer", "inner"]


def test_a_graph_composes_only_its_workflows_middleware():
    assert compose_middleware("research", _contributions()) == []


def test_every_node_hook_of_the_graph_is_awaited():
    composed = compose_middleware(KERNEL_WORKFLOW, _contributions())

    sync_only = {
        each.name: hook
        for each in composed
        for hook, twin in _HOOK_TWINS
        if getattr(type(each), hook) is not getattr(AgentMiddleware, hook)
        and getattr(type(each), twin) is getattr(AgentMiddleware, twin)
    }

    assert sync_only.keys() == SYNC_ONLY_NODE_HOOKS.keys(), sync_only
