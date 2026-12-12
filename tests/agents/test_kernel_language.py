"""The agent package decides a run's answer language exactly once.

The kernel decides per segment in ``_build_deps`` (the unfiltered question and
the interface language of the request, or a role's handover), and every server
text and writing prompt of the run reads that one decision. A second resolution
anywhere in the package could disagree with it: another question text, no
interface language, the provisional rule.
"""

from __future__ import annotations

import ast
from pathlib import Path

import inqtrix.agents

_PACKAGE = Path(inqtrix.agents.__file__).parent
_DECIDERS = frozenset({"resolve_answer_language", "detect_ui_language", "detect_ui_language_confident"})


def _deciders_used() -> list[tuple[str, str]]:
    """Every call of a language decider in the package, and every import that renames one."""
    found: list[tuple[str, str]] = []
    for path in sorted(_PACKAGE.rglob("*.py")):
        where = path.relative_to(_PACKAGE).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                found += [
                    (where, f"import {alias.name} as {alias.asname}")
                    for alias in node.names
                    if alias.name in _DECIDERS and alias.asname not in (None, alias.name)
                ]
            elif isinstance(node, ast.Call):
                func = node.func
                name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
                if name in _DECIDERS:
                    found.append((where, name))
    return found


def test_the_agent_package_decides_the_answer_language_once():
    assert _deciders_used() == [("kernel/algorithm.py", "resolve_answer_language")]
