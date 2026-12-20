"""Measure graph steps from an answer, a tool turn and the next tool turn."""

import pytest

pytest.importorskip("langchain")

from langchain.agents.structured_output import ToolStrategy
from langgraph.checkpoint.memory import MemorySaver
from langgraph.errors import GraphRecursionError
from pydantic import BaseModel

from inqtrix.agents.presets import TIER_PRESETS
from inqtrix.harness.contracts.budget import BudgetMeter
from inqtrix.harness.runtime.model_bridge import build_tool_chat_model
from tests._catalog import gate_table
from tests.agents.test_harness_kernel_contract import (
    _ScriptedProvider, _declared_turn_middleware, _kernel, _text_turn, _tool_call_turn, _user_input, echo_tool,
)


class Result(BaseModel):
    answer: str


def _minimum(mode, turns):
    role = mode == "role"
    finish = _tool_call_turn("finish", "Result", {"answer": "Fertig."}) if role else _text_turn("Fertig.")
    for limit in range(1, 40):
        provider = _ScriptedProvider([
            *(_tool_call_turn(f"call_{i}", "echo_tool", {"text": str(i)}) for i in range(turns)), finish,
        ])
        graph = _kernel(
            build_tool_chat_model(provider.achat), tools=[echo_tool], system_prompt="Test.",
            interrupt_on=None if role else gate_table(mode), checkpointer=MemorySaver(),
            tool_call_limit=30, context_keep_messages=20, turn_middleware=_declared_turn_middleware(),
            response_format=ToolStrategy(Result, handle_errors=False) if role else None,
        )
        try:
            result = graph.invoke(
                _user_input("Frage"),
                config={"recursion_limit": limit, "configurable": {"thread_id": f"{mode}-{turns}-{limit}"}},
            )
        except GraphRecursionError:
            continue
        assert not result.get("__interrupt__")
        if role:
            assert Result.model_validate(result["structured_response"]).answer == "Fertig."
        return limit
    pytest.fail(f"{mode}: no recursion limit up to 39 completed {turns} tool turns")


@pytest.mark.parametrize("mode", ["strict", "balanced", "autonomous", "role"])
def test_supersteps_per_tool_turn_is_pinned(mode):
    answer, first, second = (_minimum(mode, n) for n in range(3))
    assert (answer, first - answer, second - first) == ((6, 6, 6) if mode == "role" else (9, 9, 9))
    from inqtrix.harness.runtime.supersteps import step_ceiling

    if mode != "role":
        assert (answer, first, second) == tuple(step_ceiling(n) for n in range(3))
    else:
        assert second <= step_ceiling(2)
    calls = TIER_PRESETS["schnell"].limits.limits[BudgetMeter.MODEL_CALLS]
    assert calls == 12
    assert second <= answer + 7 * (second - first) <= step_ceiling(calls - 1)
