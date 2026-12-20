"""What the model sees of the search and canvas tools stays as it is, whoever builds the tool.

The provider-facing form of each tool (its name, its description and its parameters) is
kept in a file. A change of that form changes what the model reads, so the file changes
only with such a change, never in passing; the workflow pins compare the structure only.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("langchain")

from langchain_core.utils.function_calling import convert_to_openai_tool  # noqa: E402

from tests._catalog import StandIn, catalog, kernel_tools  # noqa: E402
from inqtrix.agents.prompts import KERNEL_TODO_TEXTS  # noqa: E402

VIEW = Path(__file__).parents[1] / "fixtures" / "model_tool_view.json"
TOOLS = ("search_project_knowledge", "web_instant", "write_canvas", "delegate_batch", "read_evidence", "ask_user", "search_context", "read_context",
         "read_canvas", "read_research_report", "read_editor_document", "search_editor_document", "propose_editor_patch",
         "read_project_document", "cite_document_passages", "analyze_document", "run_web_research", "load_skill",
         "write_todos")


def _offered_tools() -> dict:
    """What a conversation graph offers the model: the bound operations and the tools of its middleware."""
    from inqtrix.harness.runtime.graph_build import kernel_contributions

    offered = {
        tool.name: tool
        for tool in kernel_tools(catalog(search=StandIn("search"), knowledge=StandIn("knowledge")))
    }
    for contribution in kernel_contributions(
        conversation=True, tool_budget=False, uncounted_tools=frozenset(),
        context_keep_messages=None, interrupt_on=None, turn_middleware=(),
        todo_texts=KERNEL_TODO_TEXTS,
    ):
        offered.update({tool.name: tool for tool in getattr(contribution.factory(), "tools", ())})
    return offered


def test_the_file_keeps_every_tool_the_model_is_offered():
    """A tool the list leaves out would change what the model reads without this file changing."""
    assert set(TOOLS) == set(_offered_tools())
    assert len(TOOLS) == len(set(TOOLS))


def test_the_model_sees_each_tool_as_the_file_keeps_it():
    tools = _offered_tools()

    view = {name: convert_to_openai_tool(tools[name]) for name in TOOLS}

    assert view == json.loads(VIEW.read_text(encoding="utf-8"))
