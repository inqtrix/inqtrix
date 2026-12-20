"""The HTTP boundary of layer W: every route that reads a body has decided how, and the document says so.

A route with POST, PUT, PATCH or DELETE that reads a body is typed (it reads its input model
through a ``JsonBody`` after its checks), stands on the shrinking list of routes still checked by
hand, or is a named exception. The OpenAPI document of both app factories carries every typed
route's input model under ``components.schemas``, and every reference in it resolves.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Iterator
from typing import Any

import pytest

from inqtrix.providers.base import ProviderContext
from inqtrix.server.app import create_app
from inqtrix.server.stacks import StackBundle, create_multi_stack_app
from inqtrix.settings import Settings
from tests.contract import http_routes
from tests.contract._app import StubLLM, StubSearch

# The fields of each typed body, spelled out: a renamed or dropped field must fail here.
TYPED_BODIES = {
    ("agent_sessions", "POST", "/v1/agent-sessions/{session_id}/inputs"): (
        "AgentInputIn",
        {"client_key", "target_run_id", "text", "delivery", "source_refs", "options", "replaces_input_id"},
        {"client_key", "target_run_id", "text", "delivery"},
    ),
    ("prompt_templates", "POST", "/v1/prompt-templates"): (
        "PromptTemplateIn",
        {"title", "label", "content_markdown", "category", "visibility", "include_in_autocomplete"},
        {"title", "label", "content_markdown"},
    ),
    ("prompt_templates", "PUT", "/v1/prompt-templates/{template_id}"): (
        "PromptTemplateUpdateIn",
        {"title", "label", "content_markdown", "category", "visibility", "include_in_autocomplete", "expected_revision"},
        {"title", "label", "content_markdown", "expected_revision"},
    ),
}
SKILL_FIELDS = {"label", "title", "description", "when_to_use", "instructions_markdown", "clarification_points", "deliverable", "allowed_tools", "requires_plan", "invocation", "argument_hint", "model_tier", "effort", "include_in_autocomplete"}
TYPED_BODIES.update(
    {
        ("skills", "POST", "/v1/skills"): ("SkillIn", SKILL_FIELDS, {"label", "title", "instructions_markdown"}),
        ("skills", "PUT", "/v1/skills/{skill_id}"): (
            "SkillUpdateIn",
            SKILL_FIELDS | {"expected_revision"},
            {"label", "title", "instructions_markdown", "expected_revision"},
        ),
        ("skills", "POST", "/v1/skills/import"): ("SkillImportIn", {"markdown"}, {"markdown"}),
    }
)
RESPONSES = {
    ("POST", "/v1/agent-sessions/{session_id}/inputs"): ("200", "AgentInput"),
    ("POST", "/v1/agent-sessions/{session_id}/inputs/{input_id}/cancel"): ("200", "AgentInput"),
    ("GET", "/v1/agent-sessions/{session_id}/inputs"): ("200", "AgentInputList"),
    ("POST", "/v1/skills"): ("201", "SkillOut"),
    ("PUT", "/v1/skills/{skill_id}"): ("200", "SkillOut"),
    ("POST", "/v1/skills/import"): ("201", "SkillImportOut"),
    ("GET", "/v1/skills"): ("200", "SkillList"),
    ("POST", "/v1/prompt-templates"): ("201", "PromptTemplateOut"),
    ("PUT", "/v1/prompt-templates/{template_id}"): ("200", "PromptTemplateOut"),
    ("GET", "/v1/prompt-templates"): ("200", "PromptTemplateList"),
}


def test_every_route_that_reads_a_body_is_typed_checked_by_hand_or_a_named_exception():
    found = http_routes.routes()
    # The walk reads the source of every route; far fewer would mean it lost a file or a decorator form.
    assert len(found) >= 250
    body_routes = [route for route in found if route.method in http_routes.UNSAFE and route.reads_body]
    assert len(body_routes) >= 100
    listed = {tuple(key) for key in json.loads(http_routes.HAND_CHECKED.read_text(encoding="utf-8"))}
    undecided = [
        route.key
        for route in body_routes
        if not route.typed and not http_routes.named_exception(route) and tuple(route.key) not in listed
    ]
    assert undecided == [], "a new or changed route reads its body through a JsonBody"


def test_the_list_of_routes_checked_by_hand_only_shrinks():
    """A typed or removed route leaves the list; `uv run python -m tests.contract.http_routes` writes it."""
    listed = json.loads(http_routes.HAND_CHECKED.read_text(encoding="utf-8"))
    assert listed == http_routes.hand_checked(http_routes.routes())


def test_every_named_exception_names_a_living_route_that_reads_a_body():
    found = http_routes.routes()
    reading = {(route.module, route.method, route.path) for route in found if route.reads_body}
    assert http_routes.NAMED_ROUTES <= reading
    assert http_routes.NAMED_MODULES <= {module for module, _method, _path in reading}


SNIPPET = '''
@router.post("/v1/a")
async def model_body(payload: NoteIn, principal=Depends(principal_dependency)): ...

@router.post("/v1/b")
async def model_from_the_query(payload: Annotated[NoteIn, Query()]): ...

@router.post("/v1/c")
async def model_from_a_reader(payload: NoteIn = Depends(read_note)): ...

@router.post("/v1/d")
async def raw_body(text: str = Body(...)): ...

@router.post("/v1/e")
async def uploaded(data: bytes = File(...)): ...

@router.post("/v1/f")
async def streamed(request: Request):
    async for chunk in request.stream():
        pass

@router.post("/v1/g")
async def reader_dependency(note=Depends(read_note)): ...

@router.post("/v1/h")
async def reader_call(request: Request):
    return await read_note(request)

@router.post("/v1/i")
async def nothing(request: Request, note_id: str, principal=Depends(principal_dependency)): ...
'''


def test_the_walk_sees_a_body_in_the_signature_a_stream_and_a_reader_it_calls_or_depends_on():
    """FastAPI reads a model parameter and a ``Body()`` before any dependency: a 401 would turn into a 422."""
    tree = ast.parse(SNIPPET)
    calls = http_routes.calls_of(frozenset({"read_note"}))
    decided = {
        node.name: http_routes.function_reads_a_body(node, SNIPPET, calls, frozenset({"NoteIn"}))
        for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef)
    }

    assert decided == {
        "model_body": True,
        "model_from_the_query": False,
        "model_from_a_reader": True,
        "raw_body": True,
        "uploaded": True,
        "streamed": True,
        "reader_dependency": True,
        "reader_call": True,
        "nothing": False,
    }


def test_the_walk_follows_a_reader_through_helpers_of_any_depth():
    """The guest link routes reach the body two helpers deep, SCIM through its own streaming reader."""
    reading = {(route.module, route.method, route.path) for route in http_routes.routes() if route.reads_body}
    path = "/v1/editor/guest/collaboration/comments/{thread_id}/messages/{message_id}"

    assert {("editor_guest_links", "PATCH", path), ("editor_guest_links", "DELETE", path)} <= reading
    assert "_read_body" in http_routes.reading_functions()
    assert {"NoteIn", "SkillIn", "PromptTemplateIn"} & http_routes.model_names() == {"SkillIn", "PromptTemplateIn"}


def test_no_route_is_declared_in_a_form_the_walk_cannot_read():
    snippet = '''
@router.post(PATH)
async def unread(request: Request): ...

app.add_api_route("/metrics", metrics, methods=["GET"])
app.add_api_route("/notes", notes, methods=["POST"])
'''
    probe = ((http_routes.ROOT / "probe.py", snippet, ast.parse(snippet)),)

    assert http_routes.unread_route_forms(probe) == ["probe.py:2", "probe.py:6"]
    assert http_routes.unread_route_forms() == []


def test_a_typed_route_declares_its_response_model_and_its_400():
    typed = [route for route in http_routes.routes() if route.typed]
    assert {(route.module, route.method, route.path) for route in typed} == set(TYPED_BODIES)
    for route in typed:
        assert {"response_model", "responses"} <= route.keywords, route.key


def _single() -> Any:
    return create_app(settings=Settings(), providers=ProviderContext(llm=StubLLM(), search=StubSearch()))


def _multi() -> Any:
    return create_multi_stack_app(
        settings=Settings(),
        stacks={"main": StackBundle(providers=ProviderContext(llm=StubLLM(), search=StubSearch()))},
        default_stack="main",
    )


def _refs(node: Any) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str):
                yield value
            else:
                yield from _refs(value)
    elif isinstance(node, list):
        for item in node:
            yield from _refs(item)


@pytest.mark.parametrize("factory", [_single, _multi], ids=["create_app", "create_multi_stack_app"])
def test_the_document_carries_every_typed_body_and_every_reference_resolves(factory):
    document = factory().openapi()
    schemas = document["components"]["schemas"]
    for (_module, method, path), (name, fields, required) in TYPED_BODIES.items():
        operation = document["paths"][path][method.lower()]
        body = operation["requestBody"]
        assert body["content"]["application/json"]["schema"] == {"$ref": f"#/components/schemas/{name}"}
        assert body["required"] is True
        assert set(schemas[name]["properties"]) == fields
        assert set(schemas[name]["required"]) == required
        assert operation["responses"]["400"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/ErrorEnvelope"
        }
    for (method, path), (status, name) in RESPONSES.items():
        schema = document["paths"][path][method.lower()]["responses"][status]["content"]["application/json"]["schema"]
        assert schema == {"$ref": f"#/components/schemas/{name}"}
    unresolved = sorted({ref for ref in _refs(document) if ref.removeprefix("#/components/schemas/") not in schemas})
    assert unresolved == []


@pytest.fixture(scope="module")
def signed_in() -> Iterator[tuple[Any, Any, str]]:
    """A deployment with local sign-in: the first-run owner signed in, and a client nobody signed in with."""
    from fastapi.testclient import TestClient

    from inqtrix.auth import log_redaction
    from inqtrix.settings import AgentSettings, AuthSettings, ServerSettings, StorageSettings

    saved_key, saved_warned = log_redaction._stable_key, log_redaction._fallback_warned
    settings = Settings(
        agent=AgentSettings(testing_mode=True),
        server=ServerSettings(),
        storage=StorageSettings(backend="memory", database_url=""),
        auth=AuthSettings(
            mode="local",
            session_secret="s" * 32,
            pat_pepper="p" * 32,
            pseudonym_pepper="http-boundary-pepper",
            oidc_insecure_dev_cookies=True,
        ),
    )
    app = create_app(settings=settings, providers=ProviderContext(llm=StubLLM(), search=StubSearch()))
    try:
        with TestClient(app, base_url="http://127.0.0.1:5100") as owner, TestClient(
            app, base_url="http://127.0.0.1:5100"
        ) as anonymous:
            setup = owner.post(
                "/api/setup/owner",
                json={"email": "owner@example.com", "password": "correct-horse-battery", "display_name": "Owner"},
            )
            assert setup.status_code in (200, 201), setup.text
            csrf = owner.get("/api/auth/session").json()["csrf_token"]
            yield owner, anonymous, csrf
    finally:
        log_redaction._stable_key, log_redaction._fallback_warned = saved_key, saved_warned


@pytest.mark.parametrize("factory", [_single, _multi], ids=["create_app", "create_multi_stack_app"])
def test_every_mounted_route_with_a_body_method_is_one_the_walk_read(factory):
    """A route the walk did not read would escape every check above."""
    from fastapi.routing import iter_route_contexts

    read = {(route.method, route.path) for route in http_routes.routes()}
    mounted = {
        (method, context.path)
        for context in iter_route_contexts(factory().routes)
        for method in (context.methods or ())
        if method in http_routes.UNSAFE
    }

    # The default configuration mounts 70 such routes; far fewer would mean the probe lost them.
    assert len(mounted) >= 60
    assert mounted - read == set()


BROKEN = b"{not json"


@pytest.mark.parametrize(
    ("method", "path", "anchor"),
    [
        ("POST", "/v1/prompt-templates", 400),
        ("PUT", "/v1/prompt-templates/tpl_unknown", 404),
        ("POST", "/v1/skills", 400),
        ("PUT", "/v1/skills/skl_unknown", 404),
        ("POST", "/v1/skills/import", 400),
        ("POST", "/v1/agent-sessions/as_unknown/inputs", 404),
    ],
    ids=["template create", "template update", "skill create", "skill update", "skill import", "input"],
)
def test_sign_in_and_csrf_decide_before_a_typed_body(signed_in, method, path, anchor):
    """A broken body changes neither the 401 of a request nobody signed in nor the 403 without CSRF."""
    owner, anonymous, csrf = signed_in
    headers = {"Content-Type": "application/json"}

    nobody = anonymous.request(method, path, content=BROKEN, headers=headers)
    no_csrf = owner.request(method, path, content=BROKEN, headers=headers)
    reached = owner.request(method, path, content=BROKEN, headers={**headers, "X-CSRF-Token": csrf})

    assert nobody.status_code == 401, nobody.text
    assert no_csrf.status_code == 403, no_csrf.text
    # The anchor: past sign-in and CSRF the body decides (create, import), or the resource's own 404 does (update).
    assert reached.status_code == anchor, reached.text


def test_a_document_that_cannot_be_lifted_fails_on_every_request_not_only_the_first():
    """FastAPI caches the document while it builds it; a failed lift must not leave that half-done document behind."""
    from fastapi import FastAPI

    from inqtrix.server.body_models import install_body_schemas

    app = FastAPI()

    @app.post(
        "/probe",
        openapi_extra={"requestBody": {"content": {"application/json": {
            "schema": {"$ref": "#/components/schemas/NoSuchInputModel"},
        }}}},
    )
    async def probe() -> None:
        return None

    install_body_schemas(app)
    for _attempt in range(2):
        with pytest.raises(ValueError, match="NoSuchInputModel"):
            app.openapi()


def test_a_field_that_must_be_an_object_says_so_without_naming_a_class():
    """The message stays the same when an input model is renamed, and names no internal class."""
    from pydantic import BaseModel, ConfigDict, ValidationError

    from inqtrix.server.body_models import field_message

    class PointIn(BaseModel):
        model_config = ConfigDict(extra="ignore")
        name: str

    class ProbeIn(BaseModel):
        points: list[PointIn]

    with pytest.raises(ValidationError) as refused:
        ProbeIn.model_validate({"points": [5]})

    assert field_message(refused.value) == "Field 'points.0' must be an object."
