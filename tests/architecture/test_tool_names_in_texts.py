"""The server's texts name a generated tool as the catalog declares it, never by hand.

A text the model reads names a tool by its operation (``{tool:canvas.read}``) and is rendered
from the catalog where it is written, so a renamed or missing tool cannot leave the model with
a name it is not given. The scan reads every string under ``src/inqtrix`` outside the plugins,
whose descriptions name their own tools: not a docstring, not the text of a log line (an
operator reads it), and not a bare tool name, which is a switch that
``test_tool_name_literals`` counts. The interface's messages and the settings' descriptions
name tools for people, not for the model. The texts that still name a tool by hand stand in
``TEXT_TOOL_NAMES`` with their count; the list only shrinks.
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import Path

import pytest

pytest.importorskip("langchain")

from inqtrix.harness.contracts.operations import TOOL_PLACEHOLDER  # noqa: E402
from tests._catalog import declared_tool_names  # noqa: E402
from tests.architecture.tool_name_exceptions import TEXT_TOOL_NAMES  # noqa: E402

SOURCE = Path(__file__).resolve().parents[2] / "src" / "inqtrix"
FOR_PEOPLE = ("i18n.py", "settings.py")
"""Modules whose texts name tools for people: the interface's messages and the settings' descriptions."""

LOG_LEVELS = frozenset({"debug", "info", "warning", "error", "exception", "critical"})

def _skipped(tree: ast.Module) -> set[int]:
    """The nodes whose strings never reach the model: docstrings and the arguments of log calls."""
    skipped: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            skipped.add(id(node.value))
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in LOG_LEVELS
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in {"log", "logger", "_log"}
        ):
            skipped.update(id(inner) for inner in ast.walk(node))
    return skipped


def _hand_named() -> dict[str, Counter[str]]:
    tools = sorted(set(declared_tool_names().values()), key=len, reverse=True)
    named = re.compile(r"(?<![.\w])(" + "|".join(tools) + r")\b")
    found: dict[str, Counter[str]] = {}
    for path in sorted(SOURCE.rglob("*.py")):
        relative = path.relative_to(SOURCE).as_posix()
        if relative.startswith(("plugins/", "storage/migrations/")) or relative in FOR_PEOPLE:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        skipped = _skipped(tree)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)) or id(node) in skipped:
                continue
            if node.value in tools:
                continue
            for tool in named.findall(TOOL_PLACEHOLDER.sub("", node.value)):
                found.setdefault(relative, Counter())[tool] += 1
    return found


def test_no_text_names_a_generated_tool_by_hand_beyond_the_list():
    found = _hand_named()
    listed = {path: Counter(counts) for path, counts in TEXT_TOOL_NAMES.items()}
    changed = [
        f"{path}: {tool} {found.get(path, Counter())[tool]} time(s), the list says {listed.get(path, Counter())[tool]}"
        for path in sorted(set(found) | set(listed))
        for tool in sorted(set(found.get(path, Counter())) | set(listed.get(path, Counter())))
        if found.get(path, Counter())[tool] != listed.get(path, Counter())[tool]
    ]
    assert not changed, (
        "a text names a generated tool by hand; name it as {tool:<operation id>} and render it from the catalog, "
        "or shrink TEXT_TOOL_NAMES:\n  " + "\n  ".join(changed)
    )
