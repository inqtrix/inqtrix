"""One message for a missing ``agent`` extra, wherever the agent runtime is needed."""

from __future__ import annotations

import sys

import pytest

from inqtrix.agents import harness
from inqtrix.agents.kernel import chat_bridge, tool_host

# Spelled out here, not imported: a reworded hint must fail this test.
HINT = "The agent kernel requires the 'agent' extra (uv sync --extra agent)."


def test_every_place_that_needs_the_agent_runtime_raises_the_one_hint(monkeypatch):
    """The kernel's tools, its chat model and its loop each need the extra;
    without it, each refuses with the same text."""
    monkeypatch.setattr(tool_host, "_AGENT_EXTRA_ERROR", ImportError("langchain is missing"))
    monkeypatch.setitem(sys.modules, "langchain_core.language_models.chat_models", None)
    monkeypatch.setitem(sys.modules, "langchain.agents", None)

    with pytest.raises(RuntimeError) as built_tools:
        tool_host.build_kernel_tools()
    with pytest.raises(RuntimeError) as built_model:
        chat_bridge.build_tool_chat_model(object())
    with pytest.raises(RuntimeError) as built_agent:
        harness.build_kernel_agent(object(), tools=[], system_prompt="")

    assert [str(built.value) for built in (built_tools, built_model, built_agent)] == [HINT] * 3
    assert harness.AGENT_EXTRA_HINT == HINT
