"""No new switch over a tool name or an operation id: such a literal stands only where the list allows it.

Behavior that depends on which tool runs belongs in the manifest of its operation. The
old switches stand in ``tool_name_exceptions.py`` with their count per file; the scan
reads every string constant under ``src/inqtrix`` outside the plugins, and every quoted
name in the interface sources outside their tests. The tables of the kernel's tool host,
which switch over operation ids, keep their keys pinned here: a key added through a
constant would pass the count.

What the scan does not count, by decision: a name constant read through an import alias, an
attribute path (``module.NAME``), a collection constant, a prefix test such as
``operation_id.startswith("editor.")``, the ``phase_id`` a ``WorkflowPhase`` declares, or the
``phase_hint`` of an operation's ``Presentation``: a phase may share its name with a tool, and
declaring it or naming it as the phase a call serves is no switch over the tool.
"""

from __future__ import annotations

import ast
import json
import re
from collections import Counter
from pathlib import Path

import pytest

pytest.importorskip("langchain")

from inqtrix.agents.kernel import tool_host  # noqa: E402
from tests._catalog import catalog, declared_catalog, kernel_tools  # noqa: E402
from tests.architecture.tool_name_exceptions import (  # noqa: E402
    PYTHON_OPERATION_ID_LITERALS,
    PYTHON_TOOL_NAME_LITERALS,
    WEB_TOOL_NAME_LITERALS,
)

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "src" / "inqtrix"
WEB_SOURCE = ROOT / "apps" / "research-desk" / "src"
WORKFLOW_SHAPE = Path(__file__).resolve().parent / "workflow_contracts.json"

KERNEL_TABLE_KEYS = {
    "KERNEL_PROJECTIONS": frozenset({
        "knowledge.search", "web.search.instant", "agent.delegate", "evidence.read", "interaction.ask_user",
        "context.search", "context.read", "canvas.read", "research.report.read", "editor.document.read",
        "editor.document.search", "editor.patch.propose", "knowledge.document.read", "knowledge.document.cite",
        "documents.analyze", "web.research",
    }),
    "KERNEL_PREPARATIONS": frozenset({
        "canvas.write", "agent.delegate", "evidence.read", "interaction.ask_user", "context.read", "canvas.read",
        "research.report.read", "editor.document.read", "editor.document.search", "editor.patch.propose",
        "knowledge.document.read", "knowledge.document.cite", "documents.analyze", "web.research",
    }),
    "KERNEL_FAILURE_ARTIFACTS": frozenset({"editor.patch.propose"}),
    "KERNEL_FAILURE_TEXTS": frozenset({
        "knowledge.store_unavailable", "knowledge.embedding_unavailable", "canvas.revision_conflict",
        "canvas.not_found", "canvas.read_arguments",
        "canvas.no_session", "canvas.archive_unreadable", "research.reports_unavailable",
        "research.report_unreadable", "research.report_unfinished", "research.report_empty",
    }),
}
"""The operations whose text, checks and failure artifact the kernel's host still owns, and the failures
whose text it still writes; each leaves with its plugin."""


def _operation_ids() -> frozenset[str]:
    """Every operation id the first-party plugins declare."""
    return frozenset(spec.operation_id for spec in declared_catalog().operations())


def _graph_tool_names() -> frozenset[str]:
    """Every tool of the kernel's compiled graphs, its planner included, as the pinned shape names them.

    The shape is the one ``test_workflow_contract_pins`` holds against the live graphs.
    """
    shape = json.loads(WORKFLOW_SHAPE.read_text(encoding="utf-8"))
    return frozenset(shape["agent_kernel"]["tools"])


def _python_trees() -> dict[str, ast.Module]:
    return {
        path.relative_to(SOURCE).as_posix(): ast.parse(path.read_text(encoding="utf-8"))
        for path in sorted(SOURCE.rglob("*.py"))
        if not path.relative_to(SOURCE).as_posix().startswith("plugins/")
        and path.relative_to(SOURCE).as_posix() != "harness/builtins.py"
    }


def _name_constants(trees: dict[str, ast.Module], names: frozenset[str]) -> dict[str, str]:
    """Module-level constants that hold one of *names*, by the constant's name."""
    return {
        target.id: node.value.value
        for tree in trees.values()
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and node.value.value in names
        for target in node.targets
        if isinstance(target, ast.Name)
    }


_PHASE_NAMES = {"WorkflowPhase": "phase_id", "Presentation": "phase_hint"}
"""Where a call names a phase: the ``phase_id`` a ``WorkflowPhase`` declares, the ``phase_hint`` of an
operation's ``Presentation`` (the phase its calls serve)."""


def _declared_phase_ids(tree: ast.Module) -> set[int]:
    """The nodes of each phase a ``WorkflowPhase(...)`` or a ``Presentation(...)`` in *tree* names."""
    return {
        id(keyword.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _PHASE_NAMES
        for keyword in node.keywords
        if keyword.arg == _PHASE_NAMES[node.func.id]
    }


def _python_literals(names: frozenset[str], trees: dict[str, ast.Module] | None = None) -> dict[str, Counter[str]]:
    """Per file and name: string constants that are one of *names*, and reads of a constant holding one."""
    trees = _python_trees() if trees is None else trees
    constants = _name_constants(trees, names)
    found: dict[str, Counter[str]] = {}
    for relative, tree in trees.items():
        counted: Counter[str] = Counter()
        phases = _declared_phase_ids(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value in names
                and id(node) not in phases
            ):
                counted[node.value] += 1
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in constants:
                counted[constants[node.id]] += 1
        if counted:
            found[relative] = counted
    return found


def _web_literals(names: frozenset[str]) -> dict[str, Counter[str]]:
    quoted = re.compile(r"([\'\"`])(" + "|".join(sorted(map(re.escape, names))) + r")\1")
    found: dict[str, Counter[str]] = {}
    for path in sorted([*WEB_SOURCE.rglob("*.ts"), *WEB_SOURCE.rglob("*.tsx")]):
        relative = path.relative_to(WEB_SOURCE).as_posix()
        if ".test." in relative or ".spec." in relative or "/browser-tests/" in relative:
            continue
        if relative.endswith("operationDescriptors.ts"):
            continue
        counted = Counter(match.group(2) for match in quoted.finditer(path.read_text(encoding="utf-8")))
        if counted:
            found[relative] = counted
    return found


def _differences(found: dict[str, Counter[str]], allowed: dict[str, dict[str, int]]) -> list[str]:
    """Each file and name whose count differs from the list, so a name swapped for another shows twice."""
    return [
        f"{relative}: {name} {found.get(relative, {}).get(name, 0)} time(s), "
        f"the list says {allowed.get(relative, {}).get(name, 0)}"
        for relative in sorted(set(found) | set(allowed))
        for name in sorted(set(found.get(relative, {})) | set(allowed.get(relative, {})))
        if found.get(relative, {}).get(name, 0) != allowed.get(relative, {}).get(name, 0)
    ]


def test_the_names_are_every_tool_of_the_graph():
    """The scan reads the graph's tools: the bound ones and the planner the middleware adds."""
    names = _graph_tool_names()

    assert {tool.name for tool in kernel_tools(catalog())} <= names
    assert "write_todos" in names


def test_no_python_module_gains_a_switch_over_a_tool_name():
    differences = _differences(_python_literals(_graph_tool_names()), PYTHON_TOOL_NAME_LITERALS)

    assert not differences, (
        "a tool name as a literal changed its count; a new switch belongs in the operation's manifest, "
        "a removed one shrinks tool_name_exceptions.py:\n" + "\n".join(differences)
    )


def test_a_name_held_in_a_constant_counts_where_the_constant_is_read():
    trees = {
        "a.py": ast.parse('BATCH = "delegate_batch"\nOTHER = 3\n'),
        "b.py": ast.parse('from a import BATCH\nif name == BATCH or name == "web_instant":\n    pass\n'),
    }

    found = _python_literals(frozenset({"delegate_batch", "web_instant"}), trees)

    assert found == {"a.py": Counter({"delegate_batch": 1}), "b.py": Counter({"delegate_batch": 1, "web_instant": 1})}


def test_a_phase_declared_under_a_tool_name_is_no_switch_but_the_same_name_elsewhere_is():
    trees = {
        "a.py": ast.parse(
            'PHASE = WorkflowPhase(phase_id="read_evidence", label_key="agent.phases.readEvidence")\n'
            'SHOWN = Presentation(label_key="agent.tools.readContext", phase_hint="read_evidence")\n'
            'if name == "read_evidence":\n    pass\n'
        ),
    }

    assert _python_literals(frozenset({"read_evidence"}), trees) == {"a.py": Counter({"read_evidence": 1})}


def test_a_name_swapped_for_another_in_one_file_is_seen():
    allowed = {"a.py": {"web_instant": 1}}

    assert _differences({"a.py": Counter({"run_web_research": 1})}, allowed) == [
        "a.py: run_web_research 1 time(s), the list says 0",
        "a.py: web_instant 0 time(s), the list says 1",
    ]


def test_no_interface_source_gains_a_switch_over_a_tool_name():
    differences = _differences(_web_literals(_graph_tool_names()), WEB_TOOL_NAME_LITERALS)

    assert not differences, (
        "a quoted tool name changed its count in the interface; a new switch belongs in the operation's "
        "manifest, a removed one shrinks tool_name_exceptions.py:\n" + "\n".join(differences)
    )


def test_no_python_module_gains_a_switch_over_an_operation_id():
    differences = _differences(_python_literals(_operation_ids()), PYTHON_OPERATION_ID_LITERALS)

    assert not differences, (
        "an operation id as a literal changed its count; a new switch belongs in the operation's manifest, "
        "a removed one shrinks tool_name_exceptions.py:\n" + "\n".join(differences)
    )


@pytest.mark.parametrize("table", sorted(KERNEL_TABLE_KEYS))
def test_the_tables_of_the_kernels_tool_host_only_shrink(table):
    keys = frozenset(getattr(tool_host, table))

    assert keys - KERNEL_TABLE_KEYS[table] == set(), "a new entry belongs in its operation's manifest"
    assert KERNEL_TABLE_KEYS[table] - keys == set(), "an entry left the table: shrink its pinned keys here"


def _owned_names() -> dict[str, frozenset[str]]:
    """Each plugin's own operation ids and model tool names, by plugin id."""
    return {
        manifest.plugin_id: frozenset(
            name
            for spec in manifest.operations
            for name in (spec.operation_id, spec.model_tool.name if spec.model_tool is not None else None)
            if name
        )
        for manifest in declared_catalog().plugins()
    }


def _plugin_of(relative: str) -> str:
    """The plugin a file the scans above leave out belongs to: its folder, the built-ins' module the harness."""
    return "harness" if relative == "harness/builtins.py" else relative.split("/")[1]


FOREIGN_NAMES_IN_PLUGINS = {
    # The analysis is checked under the skill rule of the reader it reads with; the registry
    # refuses a `skill_check_as` that names no declared tool.
    "plugins/documents/operations.py": {"read_project_document": 1},
}
"""The names of another plugin a plugin states on purpose, per file; the list only shrinks."""


def test_a_plugin_names_no_tool_or_operation_of_another_plugin():
    """The scans above leave a plugin its own names; a name of another plugin is a switch on it all the same."""
    owned = _owned_names()
    every = frozenset().union(*owned.values())
    files = [*sorted((SOURCE / "plugins").rglob("*.py")), SOURCE / "harness" / "builtins.py"]
    foreign: dict[str, Counter[str]] = {}
    for path in files:
        relative = path.relative_to(SOURCE).as_posix()
        names = every - owned.get(_plugin_of(relative), frozenset())
        foreign.update(_python_literals(names, {relative: ast.parse(path.read_text(encoding="utf-8"))}))

    assert {relative: dict(counted) for relative, counted in foreign.items()} == FOREIGN_NAMES_IN_PLUGINS


def test_the_plugin_scan_sees_a_name_of_another_plugin():
    owned = _owned_names()
    names = frozenset().union(*owned.values()) - owned["canvas"]
    tree = ast.parse('if call.operation_id == "editor.patch.propose":\n    pass\n')

    assert _python_literals(names, {"plugins/canvas/manifest.py": tree}) == {
        "plugins/canvas/manifest.py": Counter({"editor.patch.propose": 1})
    }
