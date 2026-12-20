"""A plugin sees of the runtime only its execution context.

The runtime's own context of a segment (limits, counters, texts, spans, the product) travels with the graph,
never to a plugin. The fields of ``ExecutionContext`` are a plugin's whole view; they change only together
with the plugin contract, in the same cut as this list.
"""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path

from inqtrix.harness.contracts.context import ExecutionContext

PLUGINS = Path(__file__).resolve().parents[2] / "src" / "inqtrix" / "plugins"

FIELDS = (
    "tenant_id", "actor_user_id", "owner_user_id", "actor_scopes", "run_id", "session_id", "segment_id", "attempt",
    "stack_name", "pins", "cancellation", "authority_check", "artifacts", "events", "locks", "progress", "children",
    "evidence", "interaction", "archives", "reports", "model", "skills", "host", "policy", "plans",
)
"""A plugin's view, field by field."""

RUNTIME_ONLY = frozenset(
    {"SegmentContext", "SegmentCounters", "SegmentLimits", "SegmentProduct", "RuntimeTexts", "segment_of_call"}
)
"""What only the runtime reads of a segment."""


def test_the_execution_context_carries_exactly_a_plugins_view():
    assert tuple(field.name for field in dataclasses.fields(ExecutionContext)) == FIELDS


def test_no_plugin_names_the_runtimes_own_context_of_a_segment():
    named: dict[str, list[str]] = {}
    for path in sorted(PLUGINS.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        names |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        names |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names}
        if names & RUNTIME_ONLY:
            named[path.relative_to(PLUGINS).as_posix()] = sorted(names & RUNTIME_ONLY)

    assert named == {}
