"""Every route of layer W read from its source: method, path, whether it reads a body, whether it is typed.

The walk reads the route functions of ``src/inqtrix/server`` instead of a mounted app, so it sees
every route of every configuration (sign-in modes, knowledge, invitations, SCIM, collaboration)
without building one. A route reads a body when its function reads the request (``.json()``,
``.body()``, ``.form()``, ``.stream()``, the shared readers, a ``JsonBody``, a multipart or file
parameter), when a parameter of its signature is a pydantic model or a ``Body()`` (FastAPI reads
those before any dependency), or when it calls or depends on a function under the server that
reads one, at any depth. A route is typed when its decorator names the ``openapi_extra`` of a
``JsonBody``.

``uv run python -m tests.contract.http_routes`` writes the list of the routes still checked by hand
(``tests/fixtures/http_hand_checked_routes.json``); the list only shrinks, its size is pinned in
``tests/architecture/test_ratchets_only_shrink.py``.
"""

from __future__ import annotations

import ast
import json
import re
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "src" / "inqtrix"
SERVER = SOURCE / "server"
HAND_CHECKED = ROOT / "tests" / "fixtures" / "http_hand_checked_routes.json"
UNSAFE = ("POST", "PUT", "PATCH", "DELETE")
_METHODS = {"get", "post", "put", "patch", "delete"}
_READS = re.compile(
    r"\.json\(\)|\.body\(\)|\.form\(\)|\.stream\(\)|\bread_json_object\(|\bread_optional_json_object\("
    r"|BODY\.read\(|\bUploadFile\b|\bForm\(|\bFile\(|\bBody\("
)
_NOT_BODY = frozenset({"Depends", "Security", "Query", "Path", "Header", "Cookie"})
"""The parameter markers under which FastAPI reads a model from somewhere other than the body."""

NAMED_ROUTES = frozenset({("runs", "POST", "/v1/runs"), ("chat", "POST", "/v1/chat/completions")})
"""Routes that keep their own reading until the HTTP boundary is switched over as a whole."""
NAMED_MODULES = frozenset({"scim", "internal_collaboration", "editor_guest_links"})
"""Modules whose routes keep their own reading: SCIM (its own media type and error schema), the
sidecar's internal collaboration routes, and the guest links."""


@dataclass(frozen=True)
class Route:
    module: str
    method: str
    path: str
    reads_body: bool
    typed: bool
    keywords: frozenset[str]

    @property
    def key(self) -> list[str]:
        return [self.module, self.method, self.path]


def _name(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        return _name(node.value)
    return ""


@lru_cache(maxsize=1)
def _modules() -> tuple[tuple[Path, str, ast.Module], ...]:
    found = []
    for path in sorted(SERVER.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        found.append((path, source, ast.parse(source)))
    return tuple(found)


@lru_cache(maxsize=1)
def model_names() -> frozenset[str]:
    """The classes under ``src/inqtrix`` that are pydantic models, by name: FastAPI reads a parameter of such a type as the body."""
    parents: dict[str, set[str]] = {}
    for path in sorted(SOURCE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ClassDef):
                parents.setdefault(node.name, set()).update(_name(base) for base in node.bases)
    models = {"BaseModel"}
    grown = True
    while grown:
        added = {name for name, bases in parents.items() if name not in models and bases & models}
        models |= added
        grown = bool(added)
    return frozenset(models - {"BaseModel"})


def _method_decorators(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.Call]:
    return [
        decorator
        for decorator in node.decorator_list
        if isinstance(decorator, ast.Call)
        and isinstance(decorator.func, ast.Attribute)
        and decorator.func.attr in _METHODS
    ]


@lru_cache(maxsize=1)
def reading_functions() -> frozenset[str]:
    """The functions under the server that read a request body, by name: directly, or through another one at any depth.

    Names count across the modules, so a helper of another module counts too; two functions of one
    name make the name read when either reads (the walk errs towards a body).
    """
    bodies: dict[str, list[str]] = {}
    for _path, source, tree in _modules():
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not _method_decorators(node):
                bodies.setdefault(node.name, []).append(ast.get_source_segment(source, node) or "")
    reading = {name for name, texts in bodies.items() if any(_READS.search(text) for text in texts)}
    while True:
        calls = calls_of(frozenset(reading))
        added = {
            name
            for name, texts in bodies.items()
            if name not in reading and calls is not None and any(calls.search(text) for text in texts)
        }
        if not added:
            return frozenset(reading)
        reading |= added


def _takes_a_model(node: ast.FunctionDef | ast.AsyncFunctionDef, models: frozenset[str]) -> bool:
    """Whether a parameter of *node* is a pydantic model FastAPI reads from the body."""
    positional = node.args.posonlyargs + node.args.args
    defaults: list[ast.expr | None] = [None] * (len(positional) - len(node.args.defaults)) + list(node.args.defaults)
    pairs = list(zip(positional, defaults)) + list(zip(node.args.kwonlyargs, node.args.kw_defaults))
    for argument, default in pairs:
        if argument.annotation is None:
            continue
        named = {_name(item) for item in ast.walk(argument.annotation) if isinstance(item, (ast.Name, ast.Attribute))}
        if not named & models:
            continue
        markers = {_name(item.func) for item in ast.walk(argument.annotation) if isinstance(item, ast.Call)}
        if isinstance(default, ast.Call):
            markers.add(_name(default.func))
        if not markers & _NOT_BODY:
            return True
    return False


def calls_of(names: frozenset[str]) -> re.Pattern[str] | None:
    """A call of one of *names*, or a mention as the argument of a dependency (``Depends(name)``)."""
    return re.compile(r"\b(" + "|".join(map(re.escape, sorted(names))) + r")\b\s*[(,)]") if names else None


def function_reads_a_body(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    source: str,
    calls: re.Pattern[str] | None,
    models: frozenset[str],
) -> bool:
    """Whether the function *node* of *source* reads a request body: in its text, through a reader it calls
    or depends on (*calls*), or through a parameter FastAPI reads as the body (a model of *models*)."""
    text = ast.get_source_segment(source, node) or ""
    return bool(_READS.search(text) or (calls is not None and calls.search(text)) or _takes_a_model(node, models))


def routes() -> list[Route]:
    """Every route function under ``src/inqtrix/server``, one entry per decorator with a literal path."""
    found: list[Route] = []
    calls = calls_of(reading_functions())
    models = model_names()
    for path, source, tree in _modules():
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            reads = function_reads_a_body(node, source, calls, models)
            for decorator in _method_decorators(node):
                if not (decorator.args and isinstance(decorator.args[0], ast.Constant)
                        and isinstance(decorator.args[0].value, str)):
                    continue
                keywords = frozenset(keyword.arg for keyword in decorator.keywords if keyword.arg)
                typed = any(
                    keyword.arg == "openapi_extra"
                    and isinstance(keyword.value, ast.Attribute)
                    and keyword.value.attr == "openapi_extra"
                    for keyword in decorator.keywords
                )
                found.append(
                    Route(path.stem, decorator.func.attr.upper(), decorator.args[0].value, reads, typed, keywords)
                )
    return found


def unread_route_forms(modules: tuple[tuple[Path, str, ast.Module], ...] | None = None) -> list[str]:
    """Places that declare a route the walk cannot read: a method decorator without a literal path,
    and ``add_api_route`` or ``api_route`` with a method that may carry a body; *modules* default to
    the server's."""
    places: list[str] = []
    for path, _source, tree in modules if modules is not None else _modules():
        where = path.relative_to(ROOT).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                places += [
                    f"{where}:{decorator.lineno}"
                    for decorator in _method_decorators(node)
                    if not (decorator.args and isinstance(decorator.args[0], ast.Constant)
                            and isinstance(decorator.args[0].value, str))
                ]
            elif isinstance(node, ast.Call) and _name(node.func) in {"add_api_route", "api_route"}:
                methods = next((keyword.value for keyword in node.keywords if keyword.arg == "methods"), None)
                literal = (
                    [item.value for item in methods.elts if isinstance(item, ast.Constant)]
                    if isinstance(methods, (ast.List, ast.Tuple)) else None
                )
                if literal is None or len(literal) != len(methods.elts) or set(map(str.upper, literal)) & set(UNSAFE):
                    places.append(f"{where}:{node.lineno}")
    return places


def named_exception(route: Route) -> bool:
    return route.module in NAMED_MODULES or (route.module, route.method, route.path) in NAMED_ROUTES


def hand_checked(found: list[Route]) -> list[list[str]]:
    """The routes with an unsafe method that read a body by hand and are no named exception."""
    return sorted(
        route.key
        for route in found
        if route.method in UNSAFE and route.reads_body and not route.typed and not named_exception(route)
    )


if __name__ == "__main__":
    listed = hand_checked(routes())
    HAND_CHECKED.write_text(
        "[\n" + ",\n".join(f" {json.dumps(key, ensure_ascii=False)}" for key in listed) + "\n]\n", encoding="utf-8"
    )
    sys.stdout.write(f"{len(listed)} routes checked by hand\n")
