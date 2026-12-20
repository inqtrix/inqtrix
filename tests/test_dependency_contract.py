"""Repository-level dependency source-of-truth checks."""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path


_ROOT = Path(__file__).resolve().parents[1]
_NAME = re.compile(r"^([A-Za-z0-9_.-]+)")
_SPECIFIER = re.compile(r"([!<=>~].*)$")
_QDRANT_SERVER_PIN = re.compile(
    r"docker\.io/qdrant/qdrant:v(\d+)\.(\d+)\.\d+@sha256:[0-9a-f]{64}"
)
_QDRANT_SERVER_PIN_FILES = (
    "deploy/compose/compose.stack.yaml",
    "deploy/helm/inqtrix/values.yaml",
)
_QDRANT_SERVER_FULL_PIN = re.compile(
    r"docker\.io/qdrant/qdrant:v(\d+\.\d+\.\d+)@sha256:([0-9a-f]{64})"
)
# Texts that name the version of the bundled Qdrant by hand.
_QDRANT_VERSION_NAMED = (
    "docs/configuration/settings-and-env.md",
    "deploy/.env.stack.example",
)


def _requirement_parts(value: str) -> tuple[str, str]:
    name_match = _NAME.match(value)
    assert name_match is not None, f"invalid requirement: {value!r}"
    specifier_match = _SPECIFIER.search(value)
    specifier = specifier_match.group(1) if specifier_match else ""
    return name_match.group(1).lower().replace("_", "-"), specifier


def test_web_gateway_group_matches_project_constraint_ranges() -> None:
    """The minimal image projection must not become a second version policy."""

    document = tomllib.loads((_ROOT / "pyproject.toml").read_text())
    project_requirements = dict(
        _requirement_parts(value) for value in document["project"]["dependencies"]
    )
    gateway_requirements = dict(
        _requirement_parts(value)
        for value in document["dependency-groups"]["web-gateway"]
    )

    assert gateway_requirements
    assert gateway_requirements.keys() <= project_requirements.keys()
    for name, specifier in gateway_requirements.items():
        assert specifier == project_requirements[name], (
            f"{name} differs between project dependencies "
            f"({project_requirements[name]!r}) and web-gateway ({specifier!r})"
        )


def test_qdrant_client_floor_tracks_the_bundled_server_minor() -> None:
    """Qdrant upgrades the SDK before the server.

    An older client against a newer server is the unsupported direction, so
    raising the bundled server pin without the client floor lets an install
    without the lock pair a stale client with the new server.
    """

    document = tomllib.loads((_ROOT / "pyproject.toml").read_text())
    requirements = dict(
        _requirement_parts(value)
        for value in document["project"]["optional-dependencies"]["knowledge-qdrant"]
    )
    floor = re.match(r">=(\d+)\.(\d+)", requirements["qdrant-client"])
    assert floor is not None, f"no floor in {requirements['qdrant-client']!r}"

    for path in _QDRANT_SERVER_PIN_FILES:
        pins = _QDRANT_SERVER_PIN.findall((_ROOT / path).read_text())
        assert len(pins) == 1, f"{path} must pin exactly one Qdrant server image"
        assert pins[0] == floor.groups(), (
            f"qdrant-client floor {requirements['qdrant-client']!r} does not track "
            f"the server minor {'.'.join(pins[0])} pinned in {path}"
        )


def test_the_magika_floor_skips_every_release_that_loads_a_dotenv() -> None:
    """An install from the package must not load a ``.env`` on import.

    markitdown accepts magika 0.6, and every magika before 1.0.2 depends on
    python-dotenv and loads the first ``.env`` it finds into the process when
    the document conversion is imported; the lock alone does not protect an
    install without it.
    """
    from packaging.specifiers import SpecifierSet

    document = tomllib.loads((_ROOT / "pyproject.toml").read_text())
    requirements = dict(
        _requirement_parts(value) for value in document["project"]["dependencies"]
    )
    floor = SpecifierSet(requirements["magika"])

    assert "0.6.2" not in floor
    assert "1.0.1" not in floor
    assert "1.0.2" in floor


def test_the_fastapi_floor_has_the_telemetry_switch_the_servers_pass() -> None:
    """Both servers import ``fastapi.telemetry`` and pass ``telemetry=`` to
    every app they build, which FastAPI has as of 0.165; an install from the
    package must not resolve an older one, in the project or at the edge."""
    from packaging.specifiers import SpecifierSet

    document = tomllib.loads((_ROOT / "pyproject.toml").read_text())
    for requirements in (
        document["project"]["dependencies"],
        document["dependency-groups"]["web-gateway"],
    ):
        floor = SpecifierSet(dict(_requirement_parts(value) for value in requirements)["fastapi"])
        assert "0.164.0" not in floor
        assert "0.165.0" in floor


def test_the_markitdown_floor_is_the_first_release_beside_the_magika_floor() -> None:
    """markitdown before 0.1.9 accepts only magika before 1.0, which the
    magika floor excludes; a lower floor names releases no install can use."""
    from packaging.specifiers import SpecifierSet

    document = tomllib.loads((_ROOT / "pyproject.toml").read_text())
    requirements = dict(
        _requirement_parts(value) for value in document["project"]["dependencies"]
    )
    floor = SpecifierSet(requirements["markitdown"])

    assert "0.1.8" not in floor
    assert "0.1.9" in floor


def test_compose_and_helm_pin_the_same_qdrant_server_the_texts_name() -> None:
    """One Qdrant server for both deployments: the same tag and digest in
    Compose and Helm, and its version where a text names the bundled one."""
    pins = [
        _QDRANT_SERVER_FULL_PIN.findall((_ROOT / path).read_text())
        for path in _QDRANT_SERVER_PIN_FILES
    ]
    assert [len(found) for found in pins] == [1, 1], pins
    (compose_pin,), (helm_pin,) = pins
    assert compose_pin == helm_pin, (compose_pin, helm_pin)
    version = compose_pin[0]
    for path in _QDRANT_VERSION_NAMED:
        assert f"Qdrant ({version})" in (_ROOT / path).read_text(), path


def test_dependency_groups_do_not_duplicate_the_pip_dev_extra() -> None:
    document = tomllib.loads((_ROOT / "pyproject.toml").read_text())
    assert "dev" in document["project"]["optional-dependencies"]
    assert "dev" not in document.get("dependency-groups", {})


def test_python_uses_only_the_project_lock() -> None:
    assert (_ROOT / "uv.lock").is_file()
    assert not (
        _ROOT / ("deploy/docker/requirements.web-" + "launcher.lock")
    ).exists()


def test_pytest_does_not_collect_manual_live_smoke_scripts() -> None:
    """A default suite must never import dotenv-backed scripts as tests."""
    document = tomllib.loads((_ROOT / "pyproject.toml").read_text())

    assert document["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]


def _module_pytestmark(path: Path) -> str | None:
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "pytestmark"
            for target in node.targets
        ):
            return ast.unparse(node.value)
    return None


def test_infrastructure_bound_modules_use_the_registered_markers() -> None:
    """One gate decides whether the persistence proofs run, not 25 copies."""
    document = tomllib.loads((_ROOT / "pyproject.toml").read_text())
    markers = document["tool"]["pytest"]["ini_options"]["markers"]
    assert {entry.split(":", 1)[0] for entry in markers} >= {"postgres", "qdrant"}

    expected = {
        path: "pytest.mark.postgres"
        for path in (_ROOT / "tests" / "storage").glob("*_postgres.py")
    }
    expected[_ROOT / "tests" / "test_qdrant_store.py"] = "pytest.mark.qdrant"

    for path, marker in expected.items():
        assert _module_pytestmark(path) == marker, (
            f"{path.name} must carry {marker}; the gate lives in tests/conftest.py"
        )


def _uses_postgres_marker(path: Path) -> bool:
    """Whether the module applies ``pytest.mark.postgres`` anywhere: module-wide, on a test or on a parameter."""
    return any(
        isinstance(node, ast.Attribute)
        and node.attr == "postgres"
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "mark"
        for node in ast.walk(ast.parse(path.read_text()))
    )


def test_every_postgres_proof_lives_where_the_integration_run_collects_it() -> None:
    """The infrastructure-bound run collects ``tests/storage`` and the loop's ``tests/test_aio.py``.

    Without a database URL the marker skips a test, so a Postgres test in any other place skips in
    every run and proves nothing, silently (docs/development/running-tests.md names the paths).
    """
    tests = _ROOT / "tests"
    outside = sorted(
        str(path.relative_to(_ROOT))
        for path in tests.rglob("test_*.py")
        if tests / "storage" not in path.parents
        and path != tests / "test_aio.py"
        and _uses_postgres_marker(path)
    )
    assert outside == []
