"""Skill CRUD for ``/v1/skills*``.

The server half of the skill library: list returns the caller's
visible set (owned plus accepted shared-in; ownerless only in unscoped
deployments) with the additive
``access`` annotation, writes follow the shared owned-resource rule
(edit grant for updates, owner-only deletion), and a deleted skill's
shares are revoked in the same breath — the prompt-template router
shape verbatim, over the skill service.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from inqtrix.auth.permissions import (
    AccessMode,
    ResourceAccess,
    SharePermission,
)
from inqtrix.auth.principal import Principal, UserContext
from inqtrix.content.skill_markdown import (
    SkillMarkdownError,
    skill_from_markdown,
    skill_to_markdown,
)
from inqtrix.content.skills import (
    SKILL_DELIVERABLES,
    SKILL_EFFORTS,
    SKILL_INVOCATIONS,
    SKILL_MODEL_TIERS,
    SKILL_REQUIRES_PLAN,
    SkillConflict,
    SkillNotFound,
    SkillRecord,
    last_editor,
)
from inqtrix.content.writers import LastEditor
from inqtrix.server.body_models import BAD_REQUEST, ErrorEnvelope, JsonBody, ResourceAccessOut
from inqtrix.services.request_parsing import error_response
from inqtrix.services.skill_service import SkillValidationError

if TYPE_CHECKING:
    from inqtrix.server.container import AppContainer

_SCOPED_KINDS = frozenset({"oidc_session", "pat"})

_IMPORT_MAX_CHARS = 512_000
"""Hard size cap of one imported SKILL.md (belt to the no-alias YAML
loader — parse cost stays linear AND bounded)."""

_INPUT = ConfigDict(strict=True, frozen=True, extra="ignore")


class SkillOptionIn(BaseModel):
    """One answer a clarification point offers."""

    model_config = _INPUT

    label: str
    description: str = ""


class SkillPointIn(BaseModel):
    """One clarification point; the service checks how many there are and how long their texts run."""

    model_config = _INPUT

    name: str = ""
    question: str
    options: list[SkillOptionIn] = Field(default_factory=list)
    required: bool = False
    default_assumption: str = ""


class SkillIn(BaseModel):
    """The writable fields of a skill, as a create sends them.

    The service checks what the content must hold (a valid shortcut, a title and instructions
    that are not blank, a point for every placeholder, the lengths and the counts); the model
    checks the shape and the closed values.
    """

    model_config = _INPUT

    label: str = Field(description="The / shortcut: a-z, 0-9 and '-', 1 to 64 characters.")
    title: str
    description: str = ""
    when_to_use: str = ""
    instructions_markdown: str
    clarification_points: list[SkillPointIn] = Field(default_factory=list)
    deliverable: Literal[SKILL_DELIVERABLES] = ""  # type: ignore[valid-type]
    allowed_tools: list[str] = Field(default_factory=list, description="The tools the skill allows; empty allows all.")
    requires_plan: Literal[SKILL_REQUIRES_PLAN] = Field(  # type: ignore[valid-type]
        default="auto",
        description="Approvals: 'auto' lets the permission mode decide, 'always' asks in every mode; 'never' is read as 'auto'.",
    )
    invocation: Literal[SKILL_INVOCATIONS] = "user_only"  # type: ignore[valid-type]
    argument_hint: str = ""
    model_tier: Literal[SKILL_MODEL_TIERS] = ""  # type: ignore[valid-type]
    effort: Literal[SKILL_EFFORTS] = ""  # type: ignore[valid-type]
    include_in_autocomplete: bool = True


class SkillUpdateIn(SkillIn):
    """The writable fields and the revision the editor opened; a stale revision answers 409."""

    expected_revision: int = Field(ge=1)


class SkillImportIn(BaseModel):
    """A SKILL.md document to create one skill from."""

    model_config = _INPUT

    markdown: str = Field(description=f"The SKILL.md text, at most {_IMPORT_MAX_CHARS} characters.")


class SkillOptionOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    label: str
    description: str = ""


class SkillPointOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    name: str = ""
    question: str
    options: list[SkillOptionOut] = Field(default_factory=list)
    required: bool = False
    default_assumption: str = ""


class SkillOut(BaseModel):
    """One skill on the wire (list, create, update and import)."""

    id: str
    label: str
    title: str
    description: str
    when_to_use: str
    instructions_markdown: str
    clarification_points: list[SkillPointOut]
    deliverable: str
    allowed_tools: list[str]
    requires_plan: Literal["auto", "always"] = Field(description="'auto' lets the permission mode decide, 'always' asks.")
    invocation: str
    argument_hint: str
    model_tier: str
    effort: str
    include_in_autocomplete: bool
    revision: int
    created_at: float
    updated_at: float
    last_editor: LastEditor | None = Field(
        default=None, description="Who saved the current version, as a kind; only in the owner's responses."
    )
    access: ResourceAccessOut | None = None


class SkillNotTakenOut(BaseModel):
    """A part of an imported SKILL.md the skill does not carry."""

    field: str
    reason: Literal["pre_approval", "not_supported", "file_reference"]
    value: str = Field(
        default="",
        description="The pre-approval as the file wrote it, or the file the instructions refer to; empty for any other field.",
    )


class SkillImportOut(SkillOut):
    """The imported skill, and what the import did not take over."""

    not_taken: list[SkillNotTakenOut]


class SkillList(BaseModel):
    """The caller's visible skills."""

    object: Literal["list"]
    data: list[SkillOut]


CREATE_BODY = JsonBody(SkillIn)
UPDATE_BODY = JsonBody(SkillUpdateIn)
IMPORT_BODY = JsonBody(SkillImportIn)
_NOT_FOUND_OR_STALE: dict[int | str, dict[str, Any]] = {404: {"model": ErrorEnvelope}, 409: {"model": ErrorEnvelope}}


def skill_payload(
    record: SkillRecord,
    *,
    access: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The wire shape of one skill (list + detail + write responses).

    ``last_editor`` (``owner``, ``other_user`` or ``unknown``) says who saved
    the current version, as a kind relative to the owner. Only the owner's
    responses carry it: recipients see no field, and no response names a
    person. A ``PUT`` of the owner with the unchanged fields and the
    revision the owner opened takes the version over.
    """
    owner_view = access is not None and access.get("mode") == AccessMode.OWNER.value
    return {
        "id": record.id,
        "label": record.label,
        "title": record.title,
        "description": record.description,
        "when_to_use": record.when_to_use,
        "instructions_markdown": record.instructions_markdown,
        "clarification_points": [
            dict(point) for point in record.clarification_points
        ],
        "deliverable": record.deliverable,
        "allowed_tools": list(record.allowed_tools),
        "requires_plan": record.requires_plan,
        "invocation": record.invocation,
        "argument_hint": record.argument_hint,
        "model_tier": record.model_tier,
        "effort": record.effort,
        "include_in_autocomplete": record.include_in_autocomplete,
        "revision": record.revision,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
        **({"last_editor": last_editor(record)} if owner_view else {}),
        **({"access": access} if access is not None else {}),
    }


def build_router(container: "AppContainer") -> APIRouter:
    """Bind the skill routes against the container.

    Raises:
        RuntimeError: When called without a wired skill service —
            registration is a composition decision, not a runtime
            fallback.
    """
    service = container.skill_service
    if service is None:
        raise RuntimeError(
            "build_router(skills) requires a wired skill service."
        )
    router = APIRouter()
    principal_dep = container.principal_dependency
    user_context_dep = container.user_context_dependency

    @router.get("/v1/skills", response_model=SkillList, response_model_exclude_unset=True)
    async def list_skills(
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """The caller's visible skills, newest first."""
        records = await service.list_visible(
            tenant_id=principal.tenant_id,
            visible_to=visible_to,
        )
        return {
            "object": "list",
            "data": [
                skill_payload(record, access=access.as_dict())
                for record, access in records
            ],
        }

    @router.post(
        "/v1/skills",
        status_code=201,
        response_model=SkillOut,
        response_model_exclude_unset=True,
        responses=BAD_REQUEST,
        openapi_extra=CREATE_BODY.openapi_extra,
    )
    async def create_skill(
        req: Request,
        principal: Principal = Depends(principal_dep),
    ):
        """Create one skill; scoped principals own what they create."""
        body, refusal = await CREATE_BODY.read(req)
        if refusal is not None:
            return refusal
        try:
            record = await service.create(
                body.model_dump(),
                tenant_id=principal.tenant_id,
                owner_user_id=(
                    principal.user_id
                    if principal.kind in _SCOPED_KINDS
                    else None
                ),
            )
        except SkillValidationError as exc:
            return error_response(400, str(exc), "invalid_request_error")
        access = ResourceAccess(
            AccessMode.OWNER
            if principal.kind in _SCOPED_KINDS
            else AccessMode.UNSCOPED
        )
        return skill_payload(record, access=access.as_dict())

    @router.get("/v1/skills/{skill_id}/markdown")
    async def export_skill_markdown(
        skill_id: str,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """One visible skill as its SKILL.md document (text/markdown)."""
        try:
            record, _ = await service.get_visible(
                skill_id,
                tenant_id=principal.tenant_id,
                visible_to=visible_to,
            )
        except SkillNotFound:
            return error_response(404, "Skill not found", "not_found")
        return Response(
            content=skill_to_markdown(record),
            media_type="text/markdown; charset=utf-8",
        )

    @router.post(
        "/v1/skills/import",
        status_code=201,
        response_model=SkillImportOut,
        response_model_exclude_unset=True,
        responses=BAD_REQUEST,
        openapi_extra=IMPORT_BODY.openapi_extra,
    )
    async def import_skill_markdown(
        req: Request,
        principal: Principal = Depends(principal_dep),
    ):
        """Create one skill from a SKILL.md document.

        Body: ``{"markdown": "<SKILL.md text>"}``. The parser only maps
        the file shape; the service validator stays the single gate for
        every policy rule (placeholder coupling, enums, point limits).
        The response names what the import did not take over
        (``not_taken``): a pre-approval (``allowed-tools``) and fields
        Inqtrix does not know.
        """
        body, refusal = await IMPORT_BODY.read(req)
        if refusal is not None:
            return refusal
        if len(body.markdown) > _IMPORT_MAX_CHARS:
            return error_response(
                400,
                f'SKILL.md is too large (max. {_IMPORT_MAX_CHARS} characters)',
                "invalid_request_error",
            )
        try:
            imported = skill_from_markdown(body.markdown)
        except SkillMarkdownError as exc:
            return error_response(400, str(exc), "invalid_request_error")
        try:
            record = await service.create(
                imported.payload,
                tenant_id=principal.tenant_id,
                owner_user_id=(
                    principal.user_id
                    if principal.kind in _SCOPED_KINDS
                    else None
                ),
            )
        except SkillValidationError as exc:
            return error_response(400, str(exc), "invalid_request_error")
        access = ResourceAccess(
            AccessMode.OWNER
            if principal.kind in _SCOPED_KINDS
            else AccessMode.UNSCOPED
        )
        return {
            **skill_payload(record, access=access.as_dict()),
            "not_taken": [
                {"field": item.field, "reason": item.reason, "value": item.value}
                for item in imported.not_taken
            ],
        }

    @router.put(
        "/v1/skills/{skill_id}",
        response_model=SkillOut,
        response_model_exclude_unset=True,
        responses={**BAD_REQUEST, **_NOT_FOUND_OR_STALE},
        openapi_extra=UPDATE_BODY.openapi_extra,
    )
    async def update_skill(
        skill_id: str,
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """Replace the writable fields (edit grant required).

        The edit grant decides before the body is read, so a broken body
        changes nothing about the 404 of a skill the caller may not change.
        ``expected_revision`` is mandatory; a stale value yields 409.
        """
        try:
            await service.require_editable(
                skill_id, tenant_id=principal.tenant_id, visible_to=visible_to
            )
        except SkillNotFound:
            return error_response(404, "Skill not found", "not_found")
        body, refusal = await UPDATE_BODY.read(req)
        if refusal is not None:
            return refusal
        try:
            record = await service.update(
                skill_id,
                body.model_dump(exclude={"expected_revision"}),
                tenant_id=principal.tenant_id,
                expected_revision=body.expected_revision,
                visible_to=visible_to,
            )
        except SkillValidationError as exc:
            return error_response(400, str(exc), "invalid_request_error")
        except SkillConflict as exc:
            return error_response(
                409,
                "The skill has changed in the meantime",
                "conflict",
                current_revision=exc.current_revision,
            )
        except SkillNotFound:
            return error_response(404, "Skill not found", "not_found")
        mode = (
            AccessMode.OWNER
            if record.owner_user_id == principal.user_id
            else AccessMode.UNSCOPED
            if record.owner_user_id is None
            else AccessMode.SHARED
        )
        access = ResourceAccess(
            mode,
            SharePermission.EDIT if mode is AccessMode.SHARED else None,
        )
        return skill_payload(record, access=access.as_dict())

    @router.delete("/v1/skills/{skill_id}", status_code=204)
    async def delete_skill(
        skill_id: str,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """Delete one skill (owner-only) and revoke its shares."""
        try:
            await service.delete(
                skill_id,
                tenant_id=principal.tenant_id,
                visible_to=visible_to,
            )
        except SkillNotFound:
            return error_response(404, "Skill not found", "not_found")

    return router
