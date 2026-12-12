"""What the kernel may load: its layers reach only the distributions they name.

What the scan does not see, by decision: an attribute path over a distribution imported by
its root name, a relative import that binds a package, and ``getattr`` on a module.
"""

from __future__ import annotations

import ast
import functools
import re
import subprocess
import sys
import textwrap
from importlib.metadata import distributions, packages_distributions
from pathlib import Path

import pytest

from tests.architecture.import_graph import PACKAGE_ROOT, SOURCE_ROOT, iter_module_files

ALLOWED_DISTRIBUTIONS = {
    "inqtrix.harness.contracts": {"pydantic", "pydantic-core", "typing-extensions"},
    "inqtrix.harness.runtime": {
        "langchain",
        "langchain-core",
        "langgraph",
        "opentelemetry-api",
        "pydantic",
        "pydantic-core",
        "typing-extensions",
    },
    "inqtrix.harness.testing": {
        "langchain",
        "langchain-core",
        "langgraph",
        "opentelemetry-api",
        "pydantic",
        "pydantic-core",
        "typing-extensions",
    },
    "inqtrix.harness": {"opentelemetry-api", "pydantic", "pydantic-core", "typing-extensions"},
}


def _allowed_for(module: str) -> set[str]:
    for prefix in ("inqtrix.harness.contracts", "inqtrix.harness.runtime", "inqtrix.harness.testing"):
        if module == prefix or module.startswith(f"{prefix}."):
            return ALLOWED_DISTRIBUTIONS[prefix]
    return ALLOWED_DISTRIBUTIONS["inqtrix.harness"]


def _normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


@functools.cache
def _module_owners() -> dict[str, frozenset[str]]:
    """Which distributions ship each module, by its dotted name, as their installed files say.

    One top-level name can belong to many distributions (``opentelemetry`` to the API, the SDK
    and the exporters), so a module counts as the distribution that ships its own file.
    """
    owners: dict[str, set[str]] = {}
    for distribution in distributions():
        name = _normalized(distribution.metadata["Name"])
        for file in distribution.files or ():
            if file.suffix != ".py" or ".." in file.parts:
                continue
            parts = [*file.parts[:-1], file.stem]
            if parts[-1] == "__init__":
                parts.pop()
            if parts:
                owners.setdefault(".".join(parts), set()).add(name)
    return {module: frozenset(names) for module, names in owners.items()}


def _owners_of(name: str) -> set[str]:
    """The distributions of the deepest module of *name* an installed file ships, else of its top-level name."""
    owners = _module_owners()
    parts = name.split(".")
    for depth in range(len(parts), 0, -1):
        found = owners.get(".".join(parts[:depth]))
        if found:
            return set(found)
    return {_normalized(owner) for owner in packages_distributions().get(parts[0], [parts[0]])}


def foreign_distributions(module: str, source: str) -> set[str]:
    """Return the third-party modules a kernel module imports from a distribution its layer may not load.

    ``from a import b`` reads ``a.b`` where ``b`` is a module of its own.
    """
    found = set()
    for node in ast.walk(ast.parse(source)):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            names = [
                f"{node.module}.{alias.name}" if f"{node.module}.{alias.name}" in _module_owners() else node.module
                for alias in node.names
            ]
        for name in names:
            top = name.split(".")[0]
            if top in sys.stdlib_module_names or top == "inqtrix":
                continue
            if not _owners_of(name) & _allowed_for(module):
                found.add(name)
    return found


def _kernel_modules() -> list[tuple[str, Path]]:
    return [
        (module, path)
        for module, path in iter_module_files()
        if module == "inqtrix.harness" or module.startswith("inqtrix.harness.")
    ]


def test_the_kernel_exists_and_its_layers_stay_within_their_distributions() -> None:
    modules = _kernel_modules()
    assert modules
    foreign = {
        module: names
        for module, path in modules
        if (names := foreign_distributions(module, path.read_text(encoding="utf-8")))
    }
    assert not foreign, foreign


@pytest.mark.parametrize(
    ("module", "source", "foreign"),
    [
        ("inqtrix.harness.contracts.x", "import pydantic\nimport json", set()),
        ("inqtrix.harness.contracts.x", "import langchain_core", {"langchain_core"}),
        ("inqtrix.harness.contracts.x", "import opentelemetry", {"opentelemetry"}),
        ("inqtrix.harness.dispatch", "import httpx", {"httpx"}),
        ("inqtrix.harness.dispatch", "import langgraph.types", {"langgraph.types"}),
        ("inqtrix.harness.runtime.x", "import langgraph.types\nimport langchain_core", set()),
        ("inqtrix.harness.dispatch", "from opentelemetry import trace", set()),
    ],
)
def test_a_foreign_distribution_is_seen(module: str, source: str, foreign: set[str]) -> None:
    assert foreign_distributions(module, source) == foreign


@pytest.mark.parametrize(
    ("module", "source", "foreign"),
    [
        ("inqtrix.harness.dispatch", "import opentelemetry.sdk.trace", {"opentelemetry.sdk.trace"}),
        ("inqtrix.harness.dispatch", "from opentelemetry.sdk import trace", {"opentelemetry.sdk.trace"}),
        (
            "inqtrix.harness.runtime.x",
            "from langgraph.checkpoint.postgres import PostgresSaver",
            {"langgraph.checkpoint.postgres"},
        ),
    ],
)
def test_a_module_counts_as_the_distribution_that_ships_it(module: str, source: str, foreign: set[str]) -> None:
    """The SDK and the exporters share ``opentelemetry`` with the API, the checkpoint savers ``langgraph`` with the graph."""
    (shipped,) = foreign
    if shipped not in _module_owners():
        pytest.skip(f"{shipped} comes with an extra that is not installed here")

    assert foreign_distributions(module, source) == foreign


def _loads(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )


_PROBE = textwrap.dedent(
    f"""
    import sys
    sys.path.insert(0, {str(SOURCE_ROOT)!r})
    import inqtrix.harness
    print(sorted(
        name for name in ("inqtrix.harness.runtime", "langchain", "langchain_core", "langgraph")
        if name in sys.modules
    ))
    """
)


def test_importing_the_facade_loads_no_framework() -> None:
    result = _loads(_PROBE)
    assert result.returncode == 0, result.stderr[-400:]
    assert result.stdout.strip() == "[]"


def test_the_facade_does_not_need_opentelemetry() -> None:
    """The development extra always installs it, so its absence has to be simulated."""
    code = textwrap.dedent(
        f"""
        import importlib.abc
        import sys

        class Block(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path=None, target=None):
                if name == "opentelemetry" or name.startswith("opentelemetry."):
                    raise ModuleNotFoundError(name)
                return None

        sys.meta_path.insert(0, Block())
        sys.path.insert(0, {str(SOURCE_ROOT)!r})
        sys.modules["inqtrix"] = type(sys)("inqtrix")
        sys.modules["inqtrix"].__path__ = [{str(PACKAGE_ROOT)!r}]
        import inqtrix.harness
        import inqtrix.harness.contracts.events
        print("ok")
        """
    )
    result = _loads(code)
    assert result.returncode == 0, result.stderr[-400:]
    assert result.stdout.strip() == "ok"


def test_the_plugins_load_and_register_without_langchain() -> None:
    """Every first-party plugin builds its manifest and passes the catalog's rules without any framework.

    Only the adapter in the runtime layer ties a plugin to the framework, so ``langchain``,
    ``langchain_core`` and ``langgraph`` are all blocked; a handler's import inside a function
    is the import scan's to see (``test_import_boundaries``), which reads every import statement.
    """
    code = textwrap.dedent(
        f"""
        import importlib.abc
        import sys
        import types

        attempts = []
        BLOCKED = ("langchain", "langchain_core", "langgraph")

        class Block(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path=None, target=None):
                if any(name == root or name.startswith(root + ".") for root in BLOCKED):
                    attempts.append(name)
                    raise ModuleNotFoundError(name)
                return None

        sys.meta_path.insert(0, Block())
        sys.path.insert(0, {str(SOURCE_ROOT)!r})
        sys.modules["inqtrix"] = type(sys)("inqtrix")
        sys.modules["inqtrix"].__path__ = [{str(PACKAGE_ROOT)!r}]
        from inqtrix.harness import PluginRegistry
        from inqtrix.plugins import PLUGIN_BUILDERS, PluginPorts, bootstrap

        stub = object()
        registry = PluginRegistry()
        statuses = bootstrap(registry, PluginPorts(
            segment_host=stub, context_sources=stub, knowledge=stub, search=stub,
            editor_documents=stub, editor_patches=stub, skills=stub,
            analysis_sources=types.SimpleNamespace(document_limit=3),
        ))
        built = sorted(status.plugin_id for status in statuses if status.registered)
        assert built == sorted(factory.plugin_id for factory in PLUGIN_BUILDERS), built
        assert registry.frozen
        # A guarded import would load the plugin all the same; the attempt is what counts.
        print(attempts)
        """
    )
    result = _loads(code)
    assert result.returncode == 0, result.stderr[-600:]
    assert result.stdout.strip() == "[]"

