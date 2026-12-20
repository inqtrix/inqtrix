"""No module of the package binds a kernel segment to the calling context: the graph's context carries it."""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "inqtrix"
BINDING = frozenset({"kernel_deps", "bound_kernel_deps", "set_kernel_deps", "_KERNEL_DEPS"})
"""The names the binding had; other context variables of the package stay."""


def _names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.alias):
            names.add(node.asname or node.name.split(".")[-1])
    return names


def test_no_module_names_the_binding_of_a_kernel_segment():
    found = {
        str(path.relative_to(PACKAGE)): sorted(_names(ast.parse(path.read_text(encoding="utf-8"))) & BINDING)
        for path in sorted(PACKAGE.rglob("*.py"))
    }

    assert {path: names for path, names in found.items() if names} == {}
