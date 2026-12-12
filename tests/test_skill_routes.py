"""Skill CRUD, validation, ownership wiring, and sharing.

Same world as the prompt-template route tests (full oidc container,
memory backends). The owned-resource GRADE semantics (view/edit/owner)
are pinned in tests/test_prompt_template_routes.py — here we pin what
is SKILL-specific: the field validation matrix (label shape, enums,
clarification-point sanitizer, the placeholder coupling rule), the
deterministic point ids, and that the skill resource type is wired into
the share layer at all.
"""

from __future__ import annotations

import asyncio
import dataclasses
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from inqtrix.auth.directory import MemoryUserDirectory
from inqtrix.auth.identity_memory import MemoryIdentityStore
from inqtrix.auth.permissions import AuthorizationService
from inqtrix.providers.base import ProviderContext
from inqtrix.server.container import build_container
from inqtrix.server.routers.shares import build_router as build_shares_router
from inqtrix.server.routers.skills import build_router as build_skills_router
from inqtrix.settings import ServerSettings, Settings, StorageSettings

from tests.contract._app import StubLLM, StubSearch
from tests.test_runs_sharing import (
    OWNER,
    RECIPIENT,
    OidcHeaderProvider,
    user_headers,
)

PAYLOAD = {
    "label": "sprechzettel",
    "title": "Sprechzettel",
    "description": "Kompakter Sprechzettel fuer Termine.",
    "when_to_use": "Wenn der Nutzer Stichpunkte fuer einen Termin braucht.",
    "instructions_markdown": (
        "Erstelle einen Sprechzettel fuer {{anlass}} mit Blick auf "
        "{{publikum}}."
    ),
    "clarification_points": [
        {
            "name": "anlass",
            "question": "Fuer welchen Anlass ist der Sprechzettel?",
            "options": [
                {"label": "Vorstandssitzung"},
                {"label": "Kundentermin", "description": "Extern"},
            ],
            "required": True,
            "default_assumption": "Interner Termin",
        },
        {
            "name": "publikum",
            "question": "Wer ist das Publikum?",
            "options": [],
            "required": False,
        },
    ],
    "deliverable": "talking_points",
    "allowed_tools": ["search_project_knowledge", "web_instant"],
    "requires_plan": "never",
    "invocation": "model_allowed",
    "argument_hint": "Anlass und Kernbotschaft",
    "model_tier": "mid",
    "effort": "low",
    "include_in_autocomplete": True,
}


def make_world():
    identity = MemoryIdentityStore()
    users = MemoryUserDirectory()

    async def mirror() -> None:
        for user_id, subject, name in (
            (OWNER, "user-owner", "Olga Owner"),
            (RECIPIENT, "user-recipient", "Rita Recipient"),
        ):
            await users.record_login(
                tenant_id="default",
                issuer="http://idp.example",
                subject=subject,
                email=f"{subject}@example.com",
                email_verified=True,
                display_name=name,
                canonical_user_id=user_id,
            )

    asyncio.run(mirror())
    container = build_container(
        providers=ProviderContext(llm=StubLLM(), search=StubSearch()),
        strategies=None,
        settings=Settings(
            server=ServerSettings(public_base_url=""),
            storage=StorageSettings(backend="memory", database_url=""),
        ),
        semaphore_factory=lambda: asyncio.Semaphore(1),
        auth_provider=OidcHeaderProvider(users),
        permissions=AuthorizationService(
            members=identity, shares=identity, audit=identity
        ),
        workspace_admin=identity,
    )
    assert container.skill_service is not None
    assert "skill_template" in container.share_service.resource_types
    app = FastAPI()
    app.include_router(build_skills_router(container))
    app.include_router(build_shares_router(container))
    return TestClient(app), container


@pytest.fixture()
def world():
    return make_world()


def as_user(user_id: uuid.UUID) -> dict[str, str]:
    return user_headers(user_id)


def create_skill(
    client: TestClient, *, user_id: uuid.UUID = OWNER, **overrides
) -> dict:
    response = client.post(
        "/v1/skills",
        json={**PAYLOAD, **overrides},
        headers=as_user(user_id),
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_crud_roundtrip_with_sanitized_points(world):
    client, _container = world
    created = create_skill(client)
    assert created["access"] == {"mode": "owner"}
    assert created["label"] == "sprechzettel"
    assert created["deliverable"] == "talking_points"
    assert created["allowed_tools"] == [
        "search_project_knowledge",
        "web_instant",
    ]
    # Deterministic positional ids, never client-minted.
    points = created["clarification_points"]
    assert [point["id"] for point in points] == ["p1", "p2"]
    assert [option["id"] for option in points[0]["options"]] == [
        "p1_o1",
        "p1_o2",
    ]
    assert points[0]["required"] is True
    assert points[1]["options"] == []

    listed = client.get("/v1/skills", headers=as_user(OWNER)).json()["data"]
    assert [item["id"] for item in listed] == [created["id"]]

    updated = client.put(
        f"/v1/skills/{created['id']}",
        json={
            **PAYLOAD,
            "title": "Sprechzettel v2",
            "expected_revision": created["revision"],
        },
        headers=as_user(OWNER),
    )
    assert updated.status_code == 200
    assert updated.json()["title"] == "Sprechzettel v2"

    deleted = client.delete(
        f"/v1/skills/{created['id']}", headers=as_user(OWNER)
    )
    assert deleted.status_code == 204
    assert client.get("/v1/skills", headers=as_user(OWNER)).json()["data"] == []


def test_validation_matrix(world):
    client, _container = world

    def rejected(**overrides) -> str:
        response = client.post(
            "/v1/skills", json={**PAYLOAD, **overrides}, headers=as_user(OWNER)
        )
        assert response.status_code == 400, response.text
        return response.json()["error"]["message"]

    assert "label" in rejected(label="Kein Label!")
    assert "title" in rejected(title="")
    assert "instructions_markdown" in rejected(instructions_markdown="  ")
    assert "deliverable" in rejected(deliverable="poster")
    assert "requires_plan" in rejected(requires_plan="maybe")
    assert "invocation" in rejected(invocation="anyone")
    assert "model_tier" in rejected(model_tier="ultra")
    assert "effort" in rejected(effort="max")
    assert "allowed_tools" in rejected(allowed_tools=["ok", ""])
    assert "clarification points" in rejected(
        clarification_points=[
            {"name": f"p{i}", "question": "Q"} for i in range(6)
        ]
    )
    assert "options are allowed" in rejected(
        clarification_points=[
            {
                "name": "anlass",
                "question": "Q",
                "options": [{"label": str(i)} for i in range(5)],
            },
            {"name": "publikum", "question": "Q"},
        ]
    )
    assert "requires a question" in rejected(
        clarification_points=[
            {"name": "anlass", "question": " "},
            {"name": "publikum", "question": "Q"},
        ]
    )
    # Over-long text is REFUSED, never silently shortened: a 200 for a
    # field the server then throws away is the worst of both worlds --
    # the author believes it was saved and the full text is gone.
    assert "at most 500 characters" in rejected(
        clarification_points=[
            {"name": "anlass", "question": "Q" * 501},
        ]
    )
    assert "at most 300 characters" in rejected(
        clarification_points=[
            {
                "name": "anlass",
                "question": "Q",
                "default_assumption": "A" * 301,
            },
        ]
    )
    assert "at most 60 characters" in rejected(
        clarification_points=[
            {
                "name": "anlass",
                "question": "Q",
                "options": [{"label": "L" * 61}],
            },
        ]
    )
    assert "at most 120 characters" in rejected(
        clarification_points=[
            {
                "name": "anlass",
                "question": "Q",
                "options": [{"label": "L", "description": "D" * 121}],
            },
        ]
    )
    assert "at most 120 characters" in rejected(argument_hint="H" * 121)


def test_placeholder_coupling_rule(world):
    client, _container = world
    # A {{placeholder}} without a matching point is a loud 400 — the
    # substitution would otherwise leave a hole mid-run.
    response = client.post(
        "/v1/skills",
        json={
            **PAYLOAD,
            "instructions_markdown": "Schreibe fuer {{anlass}} und {{ton}}.",
        },
        headers=as_user(OWNER),
    )
    assert response.status_code == 400
    assert "ton" in response.json()["error"]["message"]

    # Points WITHOUT a placeholder stay allowed (context-only inputs).
    created = create_skill(
        client,
        instructions_markdown="Erstelle den Sprechzettel fuer {{anlass}}.",
        clarification_points=[
            *PAYLOAD["clarification_points"],
            {"question": "Gibt es Sperrfristen?", "required": False},
        ],
    )
    assert len(created["clarification_points"]) == 3
    assert created["clarification_points"][2]["name"] == ""


def test_stranger_is_blind_and_share_wiring_works(world):
    client, _container = world
    created = create_skill(client)
    skill_id = created["id"]

    # Stranger: indistinct absence, reads and writes alike.
    assert client.get("/v1/skills", headers=as_user(RECIPIENT)).json()[
        "data"
    ] == []
    assert (
        client.put(
            f"/v1/skills/{skill_id}",
            json={**PAYLOAD, "expected_revision": created["revision"]},
            headers=as_user(RECIPIENT),
        ).status_code
        == 404
    )

    # View grant (accepted) admits reads, not writes — proves the skill
    # resource type is wired through the share layer end to end.
    granted = client.post(
        "/v1/shares",
        json={
            "resource_type": "skill_template",
            "resource_id": skill_id,
            "invitees": [
                {"user_id": str(RECIPIENT), "permission": "view"}
            ],
        },
        headers=as_user(OWNER),
    )
    assert granted.status_code == 201, granted.text
    share_id = granted.json()["data"][0]["id"]
    accepted = client.post(
        f"/v1/shares/{share_id}/accept", headers=as_user(RECIPIENT)
    )
    assert accepted.status_code == 200

    visible = client.get("/v1/skills", headers=as_user(RECIPIENT)).json()[
        "data"
    ]
    assert [item["id"] for item in visible] == [skill_id]
    assert visible[0]["access"] == {
        "mode": "shared",
        "permission": "view",
    }
    assert (
        client.put(
            f"/v1/skills/{skill_id}",
            json={**PAYLOAD, "expected_revision": created["revision"]},
            headers=as_user(RECIPIENT),
        ).status_code
        == 404
    )
    assert (
        client.delete(
            f"/v1/skills/{skill_id}", headers=as_user(RECIPIENT)
        ).status_code
        == 404
    )


def test_only_the_owner_changes_who_may_activate_a_skill(world):
    """An editor's text must not switch on self-activation in the owner's runs.

    The owner's model activates a ``model_allowed`` skill on its own. A
    recipient with an edit grant may rewrite the skill, but who may activate
    it stays the owner's choice: a changed ``invocation`` is refused in
    either direction, and nothing of that request is stored.
    """
    client, _container = world
    created = create_skill(client, invocation="user_only")
    skill_id = created["id"]
    granted = client.post(
        "/v1/shares",
        json={
            "resource_type": "skill_template",
            "resource_id": skill_id,
            "invitees": [{"user_id": str(RECIPIENT), "permission": "edit"}],
        },
        headers=as_user(OWNER),
    )
    assert granted.status_code == 201, granted.text
    accepted = client.post(
        f"/v1/shares/{granted.json()['data'][0]['id']}/accept",
        headers=as_user(RECIPIENT),
    )
    assert accepted.status_code == 200

    def put(user_id: uuid.UUID, revision: int, **fields):
        return client.put(
            f"/v1/skills/{skill_id}",
            json={**PAYLOAD, **fields, "expected_revision": revision},
            headers=as_user(user_id),
        )

    def stored() -> dict:
        listed = client.get("/v1/skills", headers=as_user(OWNER)).json()["data"]
        return next(item for item in listed if item["id"] == skill_id)

    refused = put(
        RECIPIENT, created["revision"], invocation="model_allowed", title="Rewritten"
    )
    assert refused.status_code == 400, refused.text
    assert "invocation" in refused.json()["error"]["message"]
    before = stored()
    assert (before["invocation"], before["title"], before["revision"]) == (
        "user_only", PAYLOAD["title"], created["revision"],
    )

    # The editor still edits everything else, with the value left as it is.
    edited = put(RECIPIENT, created["revision"], invocation="user_only", title="Rewritten")
    assert edited.status_code == 200, edited.text
    assert edited.json()["title"] == "Rewritten"

    # The owner changes it; an editor cannot switch it off again either.
    owned = put(OWNER, edited.json()["revision"], invocation="model_allowed")
    assert owned.status_code == 200, owned.text
    assert owned.json()["invocation"] == "model_allowed"
    off = put(RECIPIENT, owned.json()["revision"], invocation="user_only")
    assert off.status_code == 400, off.text
    assert stored()["invocation"] == "model_allowed"


def test_stale_precondition_is_409(world):
    client, _container = world
    created = create_skill(client)
    response = client.put(
        f"/v1/skills/{created['id']}",
        json={**PAYLOAD, "expected_revision": created["revision"] + 1},
        headers=as_user(OWNER),
    )
    assert response.status_code == 409
    assert response.json()["error"]["current_revision"] == created["revision"]
    fresh = client.put(
        f"/v1/skills/{created['id']}",
        json={**PAYLOAD, "expected_revision": created["revision"]},
        headers=as_user(OWNER),
    )
    assert fresh.status_code == 200

def test_export_import_roundtrip_over_http(world):
    client, _container = world
    created = create_skill(client)

    exported = client.get(
        f"/v1/skills/{created['id']}/markdown", headers=as_user(OWNER)
    )
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("text/markdown")
    text = exported.text
    assert text.startswith("---\n")
    assert "name: sprechzettel" in text
    assert "x-inqtrix:" in text
    assert "{{anlass}}" in text

    # A stranger cannot export what they cannot see.
    assert (
        client.get(
            f"/v1/skills/{created['id']}/markdown",
            headers=as_user(RECIPIENT),
        ).status_code
        == 404
    )

    reimported = client.post(
        "/v1/skills/import", json={"markdown": text}, headers=as_user(OWNER)
    )
    assert reimported.status_code == 201, reimported.text
    body = reimported.json()
    assert body["id"] != created["id"]
    for field in (
        "label",
        "title",
        "description",
        "when_to_use",
        "instructions_markdown",
        "clarification_points",
        "deliverable",
        "allowed_tools",
        "requires_plan",
        "invocation",
        "argument_hint",
        "model_tier",
        "effort",
        "include_in_autocomplete",
    ):
        assert body[field] == created[field], field


def test_import_rejections_stay_loud(world):
    client, _container = world

    # Missing/typed-wrong body field.
    response = client.post(
        "/v1/skills/import", json={"markdown": 7}, headers=as_user(OWNER)
    )
    assert response.status_code == 400
    assert "markdown" in response.json()["error"]["message"]

    # File-shape failure (parser error, mapped to 400).
    response = client.post(
        "/v1/skills/import",
        json={"markdown": "kein frontmatter"},
        headers=as_user(OWNER),
    )
    assert response.status_code == 400
    assert "frontmatter block" in response.json()["error"]["message"]

    # Policy failure: the SERVICE validator is the gate — a file whose
    # body has a placeholder without a matching point must not slip in
    # through the import side door.
    broken = (
        "---\n"
        "name: kaputt\n"
        "description: Testskill\n"
        "---\n\n"
        "Schreibe fuer {{ton}}.\n"
    )
    response = client.post(
        "/v1/skills/import", json={"markdown": broken}, headers=as_user(OWNER)
    )
    assert response.status_code == 400
    assert "ton" in response.json()["error"]["message"]


# -- who saved the version, and the fields only the owner changes ----------- #


def share_for_editing(client: TestClient, skill_id: str) -> str:
    """Share the owner's skill with the recipient for editing; returns the share id."""
    granted = client.post(
        "/v1/shares",
        json={
            "resource_type": "skill_template",
            "resource_id": skill_id,
            "invitees": [{"user_id": str(RECIPIENT), "permission": "edit"}],
        },
        headers=as_user(OWNER),
    )
    assert granted.status_code == 201, granted.text
    share_id = granted.json()["data"][0]["id"]
    accepted = client.post(f"/v1/shares/{share_id}/accept", headers=as_user(RECIPIENT))
    assert accepted.status_code == 200, accepted.text
    return share_id


def listed_by(client: TestClient, user_id: uuid.UUID, skill_id: str) -> dict:
    listed = client.get("/v1/skills", headers=as_user(user_id)).json()["data"]
    return next(item for item in listed if item["id"] == skill_id)


def test_creating_and_importing_make_the_owner_the_last_editor(world):
    client, _container = world
    created = create_skill(client)
    assert created["last_editor"] == "owner"
    assert listed_by(client, OWNER, created["id"])["last_editor"] == "owner"
    exported = client.get(f"/v1/skills/{created['id']}/markdown", headers=as_user(OWNER)).text
    imported = client.post("/v1/skills/import", json={"markdown": exported}, headers=as_user(OWNER))
    assert imported.status_code == 201, imported.text
    assert imported.json()["last_editor"] == "owner"
    assert listed_by(client, OWNER, imported.json()["id"])["last_editor"] == "owner"


def test_an_editor_cannot_forge_the_writer(world):
    """The store stamps the signed-in actor; nothing in the request names the writer."""
    client, _container = world
    created = create_skill(client)
    share_for_editing(client, created["id"])
    forged = client.put(
        f"/v1/skills/{created['id']}",
        json={
            **PAYLOAD,
            "title": "Umgeschrieben",
            "updated_by_user_id": str(OWNER),
            "last_editor": "owner",
            "expected_revision": created["revision"],
        },
        headers=as_user(RECIPIENT),
    )
    assert forged.status_code == 200, forged.text
    # Only the owner learns who saved last, and only as a kind.
    assert "last_editor" not in forged.json()
    assert "last_editor" not in listed_by(client, RECIPIENT, created["id"])
    owners_view = client.get("/v1/skills", headers=as_user(OWNER))
    assert listed_by(client, OWNER, created["id"])["last_editor"] == "other_user"
    for person in (str(OWNER), str(RECIPIENT)):
        assert person not in owners_view.text, person
        assert person not in forged.text, person


def test_a_revoked_share_keeps_the_last_editor(world):
    """Ending the share does not make the version the owner's: only the owner's save does."""
    client, _container = world
    created = create_skill(client)
    share_id = share_for_editing(client, created["id"])
    edited = client.put(
        f"/v1/skills/{created['id']}",
        json={**PAYLOAD, "title": "Umgeschrieben", "expected_revision": created["revision"]},
        headers=as_user(RECIPIENT),
    )
    assert edited.status_code == 200, edited.text
    revoked = client.delete(f"/v1/shares/{share_id}", headers=as_user(OWNER))
    assert revoked.status_code == 204, revoked.text
    assert listed_by(client, OWNER, created["id"])["last_editor"] == "other_user"
    taken = client.put(
        f"/v1/skills/{created['id']}",
        json={**PAYLOAD, "title": "Umgeschrieben", "expected_revision": edited.json()["revision"]},
        headers=as_user(OWNER),
    )
    assert taken.status_code == 200, taken.text
    assert taken.json()["last_editor"] == "owner"


def test_a_stale_save_of_an_editor_is_a_conflict_not_a_refusal_of_the_owner_fields(world):
    """The owner changes a field only the owner may change; an editor who
    then saves the revision they opened before gets the conflict, not a
    refusal that names a field they never touched."""
    client, _container = world
    created = create_skill(client)
    skill_id = created["id"]
    share_for_editing(client, skill_id)
    owned = client.put(
        f"/v1/skills/{skill_id}",
        json={**PAYLOAD, "allowed_tools": ["web_instant"], "expected_revision": created["revision"]},
        headers=as_user(OWNER),
    )
    assert owned.status_code == 200, owned.text

    stale = client.put(
        f"/v1/skills/{skill_id}",
        json={**PAYLOAD, "title": "Umgeschrieben", "expected_revision": created["revision"]},
        headers=as_user(RECIPIENT),
    )

    assert stale.status_code == 409, stale.text
    stored = listed_by(client, OWNER, skill_id)
    assert (stored["title"], stored["allowed_tools"]) == (PAYLOAD["title"], ["web_instant"])


def test_only_the_owner_changes_the_plan_rule_and_the_tool_list(world):
    """The fields that guard the owner's runs stay the owner's, like who may activate.

    An editor's request that changes ``requires_plan`` or ``allowed_tools``
    is refused as a whole and names the field; the same values beside a
    changed text are accepted, and the owner changes both.
    """
    client, _container = world
    created = create_skill(client)
    skill_id = created["id"]
    share_for_editing(client, skill_id)

    def put(user_id: uuid.UUID, revision: int, **fields):
        return client.put(
            f"/v1/skills/{skill_id}",
            json={**PAYLOAD, **fields, "expected_revision": revision},
            headers=as_user(user_id),
        )

    # The owner saved "never", which the field reads as "auto": an editor's "auto" or "never" changes nothing.
    stored_value = {"requires_plan": "auto"}
    for field, value in (
        ("requires_plan", "always"),
        ("allowed_tools", ["search_project_knowledge", "web_instant", "write_canvas"]),
        ("allowed_tools", ["web_instant"]),
        ("allowed_tools", []),
    ):
        refused = put(RECIPIENT, created["revision"], title="Umgeschrieben", **{field: value})
        assert refused.status_code == 400, (field, value, refused.text)
        message = refused.json()["error"]["message"]
        assert f"Field '{field}' can only be changed by the owner" in message, message
        stored = listed_by(client, OWNER, skill_id)
        assert (stored["title"], stored["revision"], stored[field]) == (
            PAYLOAD["title"], created["revision"], stored_value.get(field, PAYLOAD[field]),
        )

    unchanged = put(RECIPIENT, created["revision"], title="Umgeschrieben")
    assert unchanged.status_code == 200, unchanged.text
    owned = put(
        OWNER,
        unchanged.json()["revision"],
        requires_plan="always",
        allowed_tools=["web_instant"],
    )
    assert owned.status_code == 200, owned.text
    assert (owned.json()["requires_plan"], owned.json()["allowed_tools"]) == ("always", ["web_instant"])


def test_an_editor_saves_a_skill_whose_stored_rule_is_the_old_never(world):
    """A skill stored before the field had two values may still hold ``never``. It reads as ``auto``
    everywhere, the owner's guard included: an editor who sends back what the server showed changes
    no field of the owner."""
    client, container = world
    created = create_skill(client)
    skill_id = created["id"]
    share_for_editing(client, skill_id)
    repository = container.skill_service._repository
    repository._records[skill_id] = dataclasses.replace(repository._records[skill_id], requires_plan="never")

    shown = listed_by(client, RECIPIENT, skill_id)
    saved = client.put(
        f"/v1/skills/{skill_id}",
        json={**PAYLOAD, "requires_plan": shown["requires_plan"], "title": "Umgeschrieben",
              "expected_revision": created["revision"]},
        headers=as_user(RECIPIENT),
    )

    assert shown["requires_plan"] == "auto"
    assert saved.status_code == 200, saved.text
    assert (saved.json()["title"], saved.json()["requires_plan"]) == ("Umgeschrieben", "auto")


# -- typed bodies: read after the edit grant, field errors by path, the import report -- #


BROKEN_BODY = b"{not json"


def test_the_edit_grant_decides_before_the_skill_body_is_read(world):
    """A broken body changes nothing about the 404 of a skill the caller may not change."""
    client, _container = world
    created = create_skill(client)
    headers = {"Content-Type": "application/json"}

    unknown = client.put("/v1/skills/skl_unknown", content=BROKEN_BODY, headers={**headers, **as_user(OWNER)})
    stranger = client.put(f"/v1/skills/{created['id']}", content=BROKEN_BODY, headers={**headers, **as_user(RECIPIENT)})
    own = client.put(f"/v1/skills/{created['id']}", content=BROKEN_BODY, headers={**headers, **as_user(OWNER)})

    assert (unknown.status_code, stranger.status_code) == (404, 404)
    assert own.status_code == 400
    assert own.json() == {"error": {"message": "Invalid JSON body", "type": "invalid_request_error"}}


def test_a_skill_field_of_the_wrong_type_is_refused_by_its_path(world):
    client, _container = world

    def refused(**overrides) -> str:
        response = client.post("/v1/skills", json={**PAYLOAD, **overrides}, headers=as_user(OWNER))
        assert response.status_code == 400, response.text
        assert response.json()["error"]["type"] == "invalid_request_error"
        return response.json()["error"]["message"]

    assert refused(title=5) == "Field 'title': Input should be a valid string"
    assert refused(include_in_autocomplete="true") == "Field 'include_in_autocomplete' must be true or false."
    assert refused(clarification_points=[{"name": "anlass", "question": 3}]).startswith(
        "Field 'clarification_points.0.question': "
    )


def test_the_approval_field_reads_a_never_as_the_mode_deciding(world):
    """The field has two values: the mode decides, or the skill always asks."""
    client, _container = world
    created = create_skill(client)  # PAYLOAD sends "never"

    assert created["requires_plan"] == "auto"
    assert listed_by(client, OWNER, created["id"])["requires_plan"] == "auto"
    asking = create_skill(client, label="immer-fragen", requires_plan="always")
    assert asking["requires_plan"] == "always"


def test_the_import_names_what_it_did_not_take_over(world):
    """A foreign allowed-tools is a pre-approval: never taken over, and named in the response."""
    client, _container = world
    markdown = (
        "---\n"
        "name: release-notes\n"
        "description: Writes release notes.\n"
        "allowed-tools: Bash(git:*) Read\n"
        "license: Apache-2.0\n"
        "---\n\n"
        "Write the notes.\n"
    )

    response = client.post("/v1/skills/import", json={"markdown": markdown}, headers=as_user(OWNER))

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["not_taken"] == [
        {"field": "allowed-tools", "reason": "pre_approval", "value": "Bash(git:*) Read"},
        {"field": "license", "reason": "not_supported", "value": ""},
    ]
    assert body["allowed_tools"] == []
