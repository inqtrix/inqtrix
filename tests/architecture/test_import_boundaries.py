"""The layer table of the package, checked on every import.

A known violation stands in ``boundary_exceptions.py`` with its reason. The list is a
ratchet in both directions: a new violation is red, and so is an entry whose edge has
gone. A message names the file and line the scanner read, never a line written down by
hand. ``tests/web_gateway/test_architecture.py`` is the pattern for the smaller package.

What the scan does not see, by decision: an attribute path over the root package after
``import inqtrix.x``, a relative import that binds a package, ``getattr`` on a module, and a
dynamic import through an alias of ``import_module`` or through ``pkgutil.resolve_name``.
"""

from __future__ import annotations

import ast
import textwrap
from collections.abc import Iterable, Iterator
from pathlib import Path

import pytest

from tests.architecture.boundary_exceptions import BOUNDARY_EXCEPTIONS, BoundaryException
from tests.architecture.import_graph import (
    Edge,
    edge_allowed,
    iter_all_edges,
    iter_module_files,
    layer_of,
)

FRAMEWORKS = ("deepagents", "langchain", "langchain_core")
ALL_FRAMEWORKS = (*FRAMEWORKS, "langgraph")
LANGGRAPH_ALLOWED = ("inqtrix.research", "inqtrix.runs.checkpointing", "inqtrix.graph")


def _is_framework(module: str, names: Iterable[str] = ALL_FRAMEWORKS) -> bool:
    return module.split(".")[0] in names


def _in_adapter(module: str) -> bool:
    return module == "inqtrix.harness.runtime" or module.startswith("inqtrix.harness.runtime.")


def package_violations(edges: Iterable[Edge]) -> set[tuple[str, str]]:
    return {
        (edge.importer, edge.imported)
        for edge in edges
        if edge.imported.split(".")[0] == "inqtrix"
        and not edge_allowed(edge.importer, edge.imported)
    }


def framework_violations(edges: Iterable[Edge]) -> set[tuple[str, str]]:
    found = set()
    for edge in edges:
        if not _is_framework(edge.imported) or _in_adapter(edge.importer):
            continue
        if edge.imported.split(".")[0] == "langgraph" and edge.importer.startswith(LANGGRAPH_ALLOWED):
            continue
        found.add((edge.importer, edge.imported))
    return found


def private_name_violations(edges: Iterable[Edge]) -> set[tuple[str, str]]:
    found = set()
    for edge in edges:
        if not _is_framework(edge.imported):
            continue
        private = [part for part in edge.imported.split(".") if part.startswith("_")]
        private += [name for name in edge.names if name.startswith("_")]
        if private:
            found.add((edge.importer, f"{edge.imported}:{private[0]}"))
    return found


FACADE = "inqtrix.harness"
KERNEL_LAYERS = frozenset({"K0", "K1", "K2", "K3"})


def _dotted_name(node: ast.AST) -> str:
    """``a.b`` for a name or an attribute chain of names, else an empty string."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        return ".".join([node.id, *reversed(parts)])
    return ""


def facade_reads(path: Path) -> Iterator[tuple[str, int]]:
    """What a module reads of the kernel's facade: each name it imports from it, and each attribute it reads of it.

    The facade's package carries its submodules as attributes once anything imported them, so an
    attribute read through a name bound to the facade reaches past it like an import would.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    bound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == FACADE:
            for alias in node.names:
                yield alias.name, node.lineno
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == "inqtrix":
            bound.update(alias.asname or alias.name for alias in node.names if alias.name == "harness")
        elif isinstance(node, ast.Import):
            bound.update(alias.asname or alias.name for alias in node.names if alias.name == FACADE)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and _dotted_name(node.value) in bound:
            yield node.attr, node.lineno


def facade_violations(exported: frozenset[str], files: Iterable[tuple[str, Path]]) -> list[str]:
    """Each read of the facade, outside the kernel, of a name the facade does not export."""
    return [
        f"{module} reads {FACADE}.{name} at {path}:{line}"
        for module, path in files
        if layer_of(module) not in KERNEL_LAYERS
        for name, line in sorted(facade_reads(path), key=lambda read: read[1])
        if name not in exported
    ]


def _exported() -> frozenset[str]:
    import inqtrix.harness

    return frozenset(inqtrix.harness.__all__)


DYNAMIC_IMPORT_LAYERS = frozenset({*KERNEL_LAYERS, "P", "R"})
"""The layers that import nothing by a name they compute: the kernel, the plugins, the agents."""


def dynamic_imports(files: Iterable[tuple[str, Path]]) -> list[str]:
    """Each call in those layers that imports a module by name; the layer table sees only import statements."""
    return [
        f"{module} imports by name at {path}:{node.lineno}"
        for module, path in files
        if layer_of(module) in DYNAMIC_IMPORT_LAYERS
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
        if isinstance(node, ast.Call) and _dotted_name(node.func).split(".")[-1] in {"import_module", "__import__"}
    ]


def locations(edges: Iterable[Edge]) -> dict[tuple[str, str], list[Edge]]:
    """The imports behind each edge, as the scanner read them."""
    found: dict[tuple[str, str], list[Edge]] = {}
    for edge in edges:
        found.setdefault((edge.importer, edge.imported), []).append(edge)
    return found


def describe(
    violations: Iterable[tuple[str, str]], where: dict[tuple[str, str], list[Edge]]
) -> str:
    """One line per violation with its places in file and line order; ``module:_name`` finds its module."""
    lines = []
    for importer, imported in violations:
        edges = sorted(where.get((importer, imported.partition(":")[0]), []), key=lambda e: (e.path, e.line))
        places = ", ".join(dict.fromkeys(edge.anchor for edge in edges)) or "no scanned import"
        lines.append(f"{importer} -> {imported} at {places}")
    return "\n".join(lines)


def _live_violations() -> tuple[set[tuple[str, str]], int, dict[tuple[str, str], list[Edge]]]:
    edges = list(iter_all_edges())
    return (
        package_violations(edges) | framework_violations(edges) | private_name_violations(edges),
        len(edges),
        locations(edges),
    )


def ratchet(
    live: set[tuple[str, str]], known: set[tuple[str, str]]
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Return the violations nobody listed and the entries without a live edge."""
    return sorted(live - known), sorted(known - live)


def kernel_entries(entries: Iterable[BoundaryException]) -> list[str]:
    return [
        entry.importer
        for entry in entries
        if entry.importer == "inqtrix.harness" or entry.importer.startswith("inqtrix.harness.")
    ]


def test_the_facade_is_read_only_through_what_it_exports() -> None:
    violations = facade_violations(_exported(), iter_module_files())

    assert not violations, "the kernel's facade is read past its exports:\n" + "\n".join(violations)


@pytest.mark.parametrize(
    "source",
    [
        "from inqtrix import harness\nharness.core_guards.CORE_GUARDS",
        "from inqtrix import harness as kernel\nkernel.registry.PluginRegistry",
        "import inqtrix.harness\ninqtrix.harness.runtime.tool_binding",
        "import inqtrix.harness as h\ndef f():\n    return h.preview",
        "from inqtrix.harness import _private_helper",
    ],
)
def test_a_read_past_the_facades_exports_is_seen(tmp_path: Path, source: str) -> None:
    path = tmp_path / "x.py"
    path.write_text(source, encoding="utf-8")

    assert len(facade_violations(_exported(), [("inqtrix.services.x", path)])) == 1


@pytest.mark.parametrize(
    ("module", "source"),
    [
        ("inqtrix.services.x", "from inqtrix import harness\nharness.dispatch\nharness.invocation_for"),
        ("inqtrix.services.x", "from inqtrix.harness import PluginRegistry, dispatch"),
        ("inqtrix.services.x", "from inqtrix import harness_like\nharness_like.core_guards"),
        ("inqtrix.harness.registry", "from inqtrix import harness\nharness.core_guards.CORE_GUARDS"),
    ],
)
def test_what_the_facade_exports_and_the_kernels_own_reads_stay_allowed(
    tmp_path: Path, module: str, source: str
) -> None:
    path = tmp_path / "x.py"
    path.write_text(source, encoding="utf-8")

    assert facade_violations(_exported(), [(module, path)]) == []


def test_no_module_of_the_kernel_a_plugin_or_an_agent_imports_by_name() -> None:
    found = dynamic_imports(iter_module_files())

    assert not found, "an import by name passes the layer table unseen:\n" + "\n".join(found)


@pytest.mark.parametrize(
    ("name", "source", "seen"),
    [
        ("plugins/web/x.py", "import importlib\nimportlib.import_module('inqtrix.server')", True),
        ("agents/x.py", "from importlib import import_module\ndef f():\n    return import_module('inqtrix.server')", True),
        ("harness/x.py", "import importlib as loader\nloader.import_module('inqtrix.server')", True),
        ("harness/contracts/x.py", "__import__('inqtrix.server')", True),
        ("storage/x.py", "import importlib\nimportlib.import_module('inqtrix.storage.y')", False),
    ],
)
def test_an_import_by_name_is_seen_where_the_layers_forbid_it(
    tmp_path: Path, name: str, source: str, seen: bool
) -> None:
    root = tmp_path / "inqtrix"
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")

    assert bool(dynamic_imports(iter_module_files(root))) is seen


def test_only_the_schemas_migrations_are_left_out_of_the_scan(tmp_path: Path) -> None:
    root = tmp_path / "inqtrix"
    for name in ("__init__.py", "storage/migrations/versions/0001_first.py", "plugins/web/migrations/x.py"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")

    modules = {module for module, _path in iter_module_files(root)}

    assert "inqtrix.plugins.web.migrations.x" in modules
    assert not any(module.startswith("inqtrix.storage.migrations") for module in modules)


def test_every_module_belongs_to_exactly_one_layer() -> None:
    unassigned = sorted(
        module for module, _path in iter_module_files() if layer_of(module) is None
    )
    assert not unassigned, f"modules without a layer: {unassigned}"


def test_no_import_breaks_the_layer_table() -> None:
    live, checked, where = _live_violations()
    known = {(entry.importer, entry.imported) for entry in BOUNDARY_EXCEPTIONS}
    new, _gone = ratchet(live, known)
    print(f"edges checked {checked}, violations {len(new)}, exceptions live {len(live & known)}")
    assert not new, "new layer violations:\n" + describe(new, where)


def test_no_agent_imports_the_research_nodes() -> None:
    """``nodes`` still uses a helper of ``agents``: an edge back closes an import cycle."""
    edges = [
        edge.anchor
        for edge in iter_all_edges()
        if edge.imported == "inqtrix.nodes" and edge.importer.startswith("inqtrix.agents")
    ]
    assert not edges, edges


def test_every_exception_still_has_its_edge() -> None:
    live, _checked, _where = _live_violations()
    known = {(entry.importer, entry.imported) for entry in BOUNDARY_EXCEPTIONS}
    _new, gone = ratchet(live, known)
    assert not gone, "exceptions without a live edge:\n" + "\n".join(f"{a} -> {b}" for a, b in gone)


def test_an_exception_stands_only_once_and_says_why() -> None:
    keys = [(entry.importer, entry.imported) for entry in BOUNDARY_EXCEPTIONS]
    assert len(keys) == len(set(keys))
    assert all(entry.reason.strip() for entry in BOUNDARY_EXCEPTIONS)


def test_the_kernel_never_gets_an_exception() -> None:
    assert not kernel_entries(BOUNDARY_EXCEPTIONS)


def test_the_ratchet_turns_both_ways() -> None:
    new, gone = ratchet({("a", "b"), ("a", "c")}, {("a", "c"), ("x", "y")})
    assert new == [("a", "b")]
    assert gone == [("x", "y")]


def test_an_entry_for_the_kernel_is_seen() -> None:
    entries = [
        BoundaryException("inqtrix.harness", "inqtrix.urls", "why"),
        BoundaryException("inqtrix.harness.dispatch", "inqtrix.urls", "why"),
        BoundaryException("inqtrix.harnessing", "inqtrix.urls", "why"),
    ]
    assert kernel_entries(entries) == ["inqtrix.harness", "inqtrix.harness.dispatch"]


def _package(tmp_path: Path, files: dict[str, str]) -> list[Edge]:
    root = tmp_path / "inqtrix"
    for name, source in {"__init__.py": "", **files}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source), encoding="utf-8")
    return list(iter_all_edges(root))


@pytest.mark.parametrize(
    "source",
    [
        "from inqtrix.server.runs import RunStatus",
        "def f():\n    from inqtrix.server.runs import RunStatus",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from inqtrix.server.runs import RunStatus",
        "import inqtrix.server.runs",
    ],
)
def test_every_form_of_an_import_is_seen_in_the_kernel(tmp_path: Path, source: str) -> None:
    edges = _package(tmp_path, {"harness/registry.py": source})
    assert package_violations(edges) == {("inqtrix.harness.registry", "inqtrix.server.runs")}


def test_a_relative_import_is_resolved(tmp_path: Path) -> None:
    edges = _package(
        tmp_path,
        {
            "runs/__init__.py": "",
            "runs/x.py": "from ..server import runs",
            "server/__init__.py": "",
            "server/runs.py": "",
        },
    )
    assert package_violations(edges) == {("inqtrix.runs.x", "inqtrix.server.runs")}


def test_a_violation_names_the_line_the_scanner_read(tmp_path: Path) -> None:
    edges = _package(
        tmp_path,
        {
            # The nested import comes first in the file but second in the
            # scanner's breadth-first walk: only sorting puts line 2 first.
            "harness/registry.py": (
                "def f():\n    from inqtrix.server.runs import RunStatus\n"
                + "\n" * 8
                + "from inqtrix.server.runs import RunStatus"
            ),
            "harness/runtime/a.py": "from deepagents.middleware.summarization import _X",
        },
    )
    where = locations(edges)
    found = package_violations(edges) | private_name_violations(edges)
    root = tmp_path / "inqtrix"
    registry = root / "harness/registry.py"
    assert describe(sorted(found), where).splitlines() == [
        f"inqtrix.harness.registry -> inqtrix.server.runs at {registry}:2, {registry}:11",
        "inqtrix.harness.runtime.a -> deepagents.middleware.summarization:_X"
        f" at {root / 'harness/runtime/a.py'}:1",
    ]
    assert describe([("inqtrix.x", "inqtrix.y")], where) == "inqtrix.x -> inqtrix.y at no scanned import"


def test_a_file_that_does_not_parse_fails(tmp_path: Path) -> None:
    with pytest.raises(SyntaxError):
        _package(tmp_path, {"text.py": "def broken(:"})


@pytest.mark.parametrize(
    ("importer", "imported", "allowed"),
    [
        ("inqtrix.text", "inqtrix.urls", True),
        ("inqtrix.text", "inqtrix.agents.x", False),
        # The base reaches no contract of the kernel; every other layer may.
        ("inqtrix.text", "inqtrix.harness.contracts.errors", False),
        ("inqtrix.observability.otel", "inqtrix.harness.contracts.errors", True),
        ("inqtrix.agents.kernel.deps", "inqtrix.harness.contracts.errors", True),
        ("inqtrix.observability.otel", "inqtrix.auth.log_redaction", True),
        ("inqtrix.observability.otel", "inqtrix.runs.shared", False),
        ("inqtrix.knowledge.algorithm", "inqtrix.providers.base", True),
        ("inqtrix.providers.base", "inqtrix.knowledge.algorithm", False),
        ("inqtrix.knowledge.algorithm", "inqtrix.state", False),
        ("inqtrix.knowledge.stores.memory", "inqtrix.auth.shares", True),
        ("inqtrix.knowledge.stores.memory", "inqtrix.storage.db", True),
        ("inqtrix.knowledge.algorithm", "inqtrix.storage.db", False),
        ("inqtrix.agents.kernel.algorithm", "inqtrix.content.skills", True),
        ("inqtrix.agents.kernel.algorithm", "inqtrix.runs.shared", False),
        ("inqtrix.services.run_service", "inqtrix.runs.shared", True),
        ("inqtrix.services.run_service", "inqtrix.server.runs", False),
        ("inqtrix.runs.shared", "inqtrix.auth.permissions", True),
        ("inqtrix.runs.shared", "inqtrix.services.audit_service", False),
        ("inqtrix.storage.x", "inqtrix.project.editor_ports", True),
        ("inqtrix.storage.x", "inqtrix.project.other", False),
        ("inqtrix.storage.x", "inqtrix.quota.models", True),
        ("inqtrix.runs.x", "inqtrix.contextualization_circuit", True),
        ("inqtrix.runs.x", "inqtrix.knowledge.source_cleanup", True),
        ("inqtrix.runs.x", "inqtrix.knowledge.contextualize", False),
        ("inqtrix.storage.x", "inqtrix.content.prompt_templates", True),
        ("inqtrix.storage.x", "inqtrix.usage.grouping", True),
        ("inqtrix.server.routers.runs", "inqtrix.services.run_service", True),
        ("inqtrix.harness.contracts.events", "inqtrix.harness.dispatch", False),
        ("inqtrix.harness.dispatch", "inqtrix.harness.contracts.events", True),
        ("inqtrix.harness.dispatch", "inqtrix.harness.runtime.x", False),
        ("inqtrix.harness.runtime.x", "inqtrix.harness.dispatch", True),
        ("inqtrix.harness.dispatch", "inqtrix.urls", False),
        ("inqtrix.plugins.canvas.ops", "inqtrix.harness.contracts.events", True),
        ("inqtrix.plugins.canvas.ops", "inqtrix.harness", True),
        ("inqtrix.plugins.canvas.ops", "inqtrix.harness.dispatch", False),
        ("inqtrix.agents.x", "inqtrix.harness.runtime.y", False),
        ("inqtrix.runs.x", "inqtrix.harness", False),
        ("inqtrix.plugins.canvas.ops", "inqtrix.plugins.editor.ops", False),
        ("inqtrix.plugins.canvas.ops", "inqtrix.plugins.canvas.ports", True),
        ("inqtrix.plugins", "inqtrix.plugins.knowledge.manifest", True),
        ("inqtrix.plugins", "inqtrix.plugins.knowledge.ports", True),
        ("inqtrix.plugins", "inqtrix.plugins.knowledge.operations", False),
        ("inqtrix.plugins", "inqtrix.plugins.knowledge.manifest.extra", False),
        ("inqtrix.plugins.knowledge.manifest", "inqtrix.plugins", False),
        ("inqtrix.plugins.knowledge.manifest", "inqtrix.plugins.editor.manifest", False),
        ("inqtrix.plugins.knowledge.operations", "inqtrix.services.knowledge_service", False),
        ("inqtrix.text", "inqtrix", False),
    ],
)
def test_the_layer_table(importer: str, imported: str, allowed: bool) -> None:
    assert edge_allowed(importer, imported) is allowed


def test_a_service_reaches_a_plugin_only_through_a_listed_port_module(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.architecture import import_graph

    assert import_graph.PLUGIN_PORT_MODULES == ("plugins.context.ports", "plugins.skills.ports")
    assert edge_allowed("inqtrix.services.x", "inqtrix.plugins.knowledge.ports") is False
    monkeypatch.setattr(import_graph, "PLUGIN_PORT_MODULES", ("plugins.knowledge.ports",))
    assert edge_allowed("inqtrix.services.x", "inqtrix.plugins.knowledge.ports") is True
    assert edge_allowed("inqtrix.services.x", "inqtrix.plugins.knowledge.manifest") is False
    assert edge_allowed("inqtrix.agents.x", "inqtrix.plugins.knowledge.ports") is False


def test_only_port_modules_of_plugins_stand_in_the_list() -> None:
    import re

    from tests.architecture.import_graph import PLUGIN_PORT_MODULES

    assert all(re.fullmatch(r"plugins\.[a-z_]+\.ports", module) for module in PLUGIN_PORT_MODULES)


def test_an_unknown_module_has_no_layer() -> None:
    assert layer_of("inqtrix.scratch_mod") is None
    assert edge_allowed("inqtrix.scratch_mod", "inqtrix.urls") is False


def test_a_framework_stays_behind_the_adapter(tmp_path: Path) -> None:
    edges = _package(
        tmp_path,
        {
            "plugins/canvas/operations.py": "import langchain_core",
            "harness/runtime/adapter.py": "import langchain_core\nimport deepagents",
            "runs/checkpointing.py": "import langgraph.types",
            "runs/other.py": "import langgraph.types",
            "research/x.py": "import langgraph.types\nimport langchain_core",
        },
    )
    assert framework_violations(edges) == {
        ("inqtrix.plugins.canvas.operations", "langchain_core"),
        ("inqtrix.runs.other", "langgraph.types"),
        ("inqtrix.research.x", "langchain_core"),
    }


def test_a_private_name_of_a_framework_is_seen(tmp_path: Path) -> None:
    edges = _package(
        tmp_path,
        {
            "harness/runtime/a.py": "from deepagents.middleware.summarization import _X",
            "harness/runtime/b.py": "from langgraph._internal import thing",
            "harness/runtime/c.py": "from deepagents import fine",
            "text.py": "from json import _private",
        },
    )
    assert private_name_violations(edges) == {
        ("inqtrix.harness.runtime.a", "deepagents.middleware.summarization:_X"),
        ("inqtrix.harness.runtime.b", "langgraph._internal:_internal"),
    }
