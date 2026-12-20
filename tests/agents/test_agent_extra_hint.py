"""One message for a missing ``agent`` extra, wherever the agent runtime is needed."""

from __future__ import annotations

import sys

import pytest

from inqtrix.harness.runtime import graph_build as harness
from inqtrix.harness.runtime import model_bridge as chat_bridge
from inqtrix.agents.prompts import KERNEL_TODO_TEXTS

# Spelled out here, not imported: a reworded hint must fail this test.
HINT = "The agent kernel requires the 'agent' extra (uv sync --extra agent)."


def test_every_place_that_needs_the_agent_runtime_raises_the_one_hint(monkeypatch):
    """The kernel's chat model and its loop each need the extra; without it, each refuses with
    the same text. The kernel's tools are the runtime's binding, which the loop needs anyway."""
    monkeypatch.setitem(sys.modules, "langchain_core.language_models.chat_models", None)
    monkeypatch.setitem(sys.modules, "langchain.agents", None)

    with pytest.raises(RuntimeError) as built_model:
        chat_bridge.build_tool_chat_model(object())
    with pytest.raises(RuntimeError) as built_agent:
        harness.build_kernel_agent(object(), tools=[], system_prompt="", todo_texts=KERNEL_TODO_TEXTS)

    assert [str(built.value) for built in (built_model, built_agent)] == [HINT] * 2
    assert harness.AGENT_EXTRA_HINT == HINT
