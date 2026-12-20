"""The kernel's planner tracks work steps and leaves the answer to the answer.

The library's texts ask for a turn of its own to tick off every step and for the answer only after a
last list call; in live runs a planned run spent one or two whole model turns on that. The kernel
hands the planner its own texts from the prompt module, and a role graph keeps no planner at all.
"""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("langchain")

from inqtrix.harness.runtime import graph_build as harness  # noqa: E402
from inqtrix.agents.prompts import KERNEL_TODO_SYSTEM_PROMPT, KERNEL_TODO_TOOL_DESCRIPTION  # noqa: E402
from inqtrix.agents.prompts import KERNEL_TODO_TEXTS  # noqa: E402


def _planners(monkeypatch, **options: Any) -> list[Any]:
    import langchain.agents
    from langchain.agents.middleware import TodoListMiddleware

    built: dict[str, Any] = {}
    monkeypatch.setattr(langchain.agents, "create_agent", lambda model, **kwargs: built.update(kwargs) or object())

    harness.build_kernel_agent(object(), tools=[], system_prompt="", **options, todo_texts=KERNEL_TODO_TEXTS)

    return [middleware for middleware in built["middleware"] if isinstance(middleware, TodoListMiddleware)]


def test_the_planner_of_the_conversation_carries_the_kernels_texts(monkeypatch):
    [planner] = _planners(monkeypatch)

    assert planner.system_prompt == KERNEL_TODO_SYSTEM_PROMPT
    assert planner.tool_description == KERNEL_TODO_TOOL_DESCRIPTION
    assert [tool.description for tool in planner.tools] == [KERNEL_TODO_TOOL_DESCRIPTION]


def test_the_planners_texts_let_the_answer_finish_the_last_step():
    for text in (KERNEL_TODO_SYSTEM_PROMPT, KERNEL_TODO_TOOL_DESCRIPTION):
        assert "final answer finishes the last step" in text
        assert "IMMEDIATELY" not in text and "after your final" not in text.lower()


def test_a_role_graph_has_no_planner(monkeypatch):
    from types import SimpleNamespace

    assert _planners(monkeypatch, response_format=SimpleNamespace(schema=None, schema_specs=[])) == []
