"""The questions the host still answers for the kernel are named, and no synchronous branch is left.

Each question stands in a list of the binding: a new one without its entry fails, and so does
an entry without its code. The list only shrinks: a question goes when the plugins answer it.
The synchronous branches over the host's bridge went when the kernel began to stream
asynchronously, and the bridge with them: neither may come back.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

pytest.importorskip("langgraph")

from inqtrix.harness.runtime import tool_binding  # noqa: E402

RUNTIME = Path(tool_binding.__file__).parent
LASTING_HOST_QUESTIONS = frozenset(
    {"invocation_for", "context", "archive_text", "archive_pointer", "offload_if_bulky"}
)
"""What a bound tool asks its host for good: they stay after the transition."""

BRIDGE = "call_from_thread"
"""The host's bridge, gone with the last synchronous branch."""


def _synchronous_branches() -> int:
    return sum(
        1
        for path in sorted(RUNTIME.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.keyword) and node.arg == "func"
    )


def _bridge_callers() -> set[str]:
    """Where the runtime crosses the host's bridge: each calling function by its nesting, ``outer.inner``."""
    callers: set[str] = set()

    def visit(node: ast.AST, scope: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                visit(child, (*scope, child.name))
                continue
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute) and child.func.attr == BRIDGE:
                callers.add(".".join(scope) or "<module>")
            visit(child, scope)

    for path in sorted(RUNTIME.rglob("*.py")):
        visit(ast.parse(path.read_text(encoding="utf-8")), ())
    return callers


def test_a_bound_tool_has_no_synchronous_branch():
    assert _synchronous_branches() == 0


def test_the_runtime_crosses_no_bridge_of_the_host():
    assert _bridge_callers() == set()


def _host_questions(host: type) -> set[str]:
    """Every public member of *host* that is not asked for good, a property as much as a method."""
    return {
        f"{host.__name__}.{name}"
        for name, _member in inspect.getmembers(
            host, lambda member: inspect.isfunction(member) or isinstance(member, property)
        )
        if not name.startswith("_") and name not in LASTING_HOST_QUESTIONS
    }


def test_every_question_the_host_answers_for_the_kernel_is_named():
    questions = _host_questions(tool_binding.ToolHost)

    assert questions == set(tool_binding.TRANSITION_SEAMS)
    assert f"ToolHost.{BRIDGE}" not in questions


def test_a_property_of_the_host_is_a_question_too():
    class ToolHost:
        @property
        def stream(self) -> int:
            return 1

        def context(self) -> None:
            return None

    assert _host_questions(ToolHost) == {"ToolHost.stream"}
