"""The kernel's system prompt names its tools as the catalog declares them, and notes only the tools it has.

The prose names a generated tool by its operation (``{tool:web.search.instant}``); the prompt is
rendered from the catalog, so a renamed tool is renamed in the prompt too, and a tool whose
operation is gone fails the prompt loudly instead of naming a tool the model does not have.
What each tool is for comes from its operation's guidance: a compiled variant notes exactly the
tools it offers, in the order of its tool list.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from inqtrix.agents.prompts import _kernel_system_prompt_template, build_agent_kernel_system_prompt
from inqtrix.harness.contracts.operations import render_tool_names
from tests._catalog import declared_tool_names, kernel_system_prompt, kernel_tool_guidance

FROZEN = Path(__file__).resolve().parents[1] / "fixtures" / "kernel_system_prompt.txt"
PLACEHOLDERS = 23
"""Generated tools the prompt of the variant with every tool names, counted as placeholders."""


def test_the_prompt_of_the_variant_with_every_tool_is_the_frozen_prompt():
    """A change here is a change of what the model reads, and such a change needs its own measurement."""
    assert kernel_system_prompt() == FROZEN.read_text(encoding="utf-8")


def test_the_prompt_names_no_generated_tool_by_hand():
    template = _kernel_system_prompt_template(kernel_tool_guidance())
    prose = re.sub(r"\{tool:[a-z0-9_.]+\}", "", template)

    written = sorted(name for name in declared_tool_names().values() if re.search(rf"\b{name}\b", prose))
    assert written == []
    assert len(re.findall(r"\{tool:", template)) == PLACEHOLDERS


def test_a_tool_whose_operation_is_gone_fails_the_prompt_loudly():
    names = {operation: tool for operation, tool in declared_tool_names().items() if operation != "web.search.instant"}

    with pytest.raises(ValueError, match=r"declare no model tool here: \['web.search.instant'\]"):
        build_agent_kernel_system_prompt(names, kernel_tool_guidance())


def test_a_renamed_tool_is_renamed_in_the_prompt():
    names = {**declared_tool_names(), "web.search.instant": "web_lookup"}

    rendered = build_agent_kernel_system_prompt(names, kernel_tool_guidance())

    assert "web_lookup" in rendered and not re.search(r"\bweb_instant\b", rendered)


def test_only_the_placeholder_form_is_rendered():
    assert render_tool_names("{tool:a.b} keeps {other} and {tool:a.b}", {"a.b": "tool_ab"}) == "tool_ab keeps {other} and tool_ab"


@pytest.mark.parametrize("autonomy", ["strict", "balanced", "autonomous"])
@pytest.mark.parametrize(("web", "knowledge"), [("available", "available"), ("disabled", "disabled")])
def test_every_compiled_variant_notes_exactly_the_tools_it_offers(monkeypatch, autonomy, web, knowledge):
    """The variant with every tool is given the frozen prompt; a variant without the web and the
    knowledge base notes none of their tools, so the model is not told what a tool it lacks is for."""
    from types import SimpleNamespace

    from inqtrix.harness.runtime import graph_build as harness
    from inqtrix.agents.kernel.algorithm import KernelAgentAlgorithm
    from inqtrix.harness import tool_guidance
    from inqtrix.settings import AgentPlatformSettings
    from tests._catalog import declared_catalog, kernel_tooling

    built: list[dict] = []
    monkeypatch.setattr(harness, "build_kernel_agent", lambda chat_model, **kwargs: built.append(kwargs) or object())
    kernel = KernelAgentAlgorithm(
        control_store=None, checkpointer=SimpleNamespace(saver=lambda: None), platform=AgentPlatformSettings(), **kernel_tooling()
    )

    kernel._compiled_graph(autonomy, source_policy=SimpleNamespace(web=web, knowledge=knowledge))

    [call] = built
    offered = [tool.name for tool in call["tools"]]
    names = declared_tool_names()
    noted = [render_tool_names(note, names) for note in tool_guidance(declared_catalog(), offered)]
    left_out = [
        render_tool_names(note, names) for note in kernel_tool_guidance() if render_tool_names(note, names) not in noted
    ]
    assert all(note in call["system_prompt"] for note in noted)
    assert not any(note in call["system_prompt"] for note in left_out)
    if web == "available":
        assert call["system_prompt"] == FROZEN.read_text(encoding="utf-8")
    else:
        assert left_out, "a variant without the web and the knowledge base offers fewer tools"
