"""Prompt-template CRUD (``/v1/prompt-templates*``).

The server half of the prompt library: list returns the caller's
visible set (owned plus accepted shared-in; ownerless only in unscoped
deployments) with the additive
``access`` annotation, writes follow the shared owned-resource rule
(edit grant for updates, owner-only deletion), and a deleted
template's shares are revoked in the same breath.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from inqtrix.agents.report_requirement import (
    compose_requirement_blocks,
    rule_requirement_block,
)
from inqtrix.auth.permissions import (
    AccessMode,
    ResourceAccess,
    SharePermission,
)
from inqtrix.auth.principal import Principal, UserContext
from inqtrix.content.prompt_templates import (
    TEMPLATE_CATEGORIES,
    PromptTemplateConflict,
    PromptTemplateNotFound,
    PromptTemplateRecord,
    last_editor,
)
from inqtrix.content.writers import LastEditor
from inqtrix.server.body_models import BAD_REQUEST, ErrorEnvelope, JsonBody, ResourceAccessOut
from inqtrix.services.prompt_template_service import (
    PromptTemplateValidationError,
)
from inqtrix.services.request_parsing import error_response

if TYPE_CHECKING:
    from inqtrix.server.container import AppContainer

_SCOPED_KINDS = frozenset({"oidc_session", "pat"})


class PromptTemplateIn(BaseModel):
    """The writable fields of a rule template, as a create sends them.

    The service checks what the content must hold (a title, a label and a text that are not
    blank); the model checks the shape.
    """

    model_config = ConfigDict(strict=True, frozen=True, extra="ignore")

    title: str = Field(description="Display title; required, not blank.")
    label: str = Field(description="The / shortcut; required, not blank.")
    content_markdown: str = Field(description="The rule text; required, not blank.")
    category: Literal[TEMPLATE_CATEGORIES] | None = None  # type: ignore[valid-type]
    visibility: dict[str, Any] = Field(default_factory=dict)
    include_in_autocomplete: bool = True


class PromptTemplateUpdateIn(PromptTemplateIn):
    """The writable fields and the revision the editor opened; a stale revision answers 409."""

    expected_revision: int = Field(ge=1)


class PromptTemplateOut(BaseModel):
    """One rule template on the wire (list, create and update)."""

    id: str
    title: str
    label: str
    category: str | None
    content_markdown: str
    composed_chars: int = Field(description="The size this rule takes as an attached rule of a result requirement.")
    visibility: dict[str, Any]
    include_in_autocomplete: bool
    revision: int
    created_at: float
    updated_at: float
    last_editor: LastEditor | None = Field(
        default=None, description="Who saved the current version, as a kind; only in the owner's responses."
    )
    access: ResourceAccessOut | None = None


class PromptTemplateList(BaseModel):
    """The caller's visible rule templates."""

    object: Literal["list"]
    data: list[PromptTemplateOut]


CREATE_BODY = JsonBody(PromptTemplateIn)
UPDATE_BODY = JsonBody(PromptTemplateUpdateIn)
_NOT_FOUND_OR_STALE: dict[int | str, dict[str, Any]] = {404: {"model": ErrorEnvelope}, 409: {"model": ErrorEnvelope}}


def _template_payload(
    record: PromptTemplateRecord,
    *,
    access: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One template on the wire.

    ``composed_chars`` is the size this template takes as an attached
    rule in a result requirement — measured on the block
    :func:`rule_requirement_block` builds from it (label folded, body
    trimmed, frame markers defused) under the opener this caller attaches
    it with (a template another user shared names its source there, an own
    one its owner did not save last names its writer), never by a second
    formula. A
    client sums these plus the separators to pre-check the published
    ``max_composed_chars`` ceiling without re-implementing the
    composition (and without counting UTF-16 units where the server
    counts code points).

    ``last_editor`` (``owner``, ``other_user`` or ``unknown``) says who saved
    the current version, as a kind relative to the owner, as for skills.
    Only the owner's responses carry it: recipients see no field, and no
    response names a person.
    """
    owner_view = access is not None and access.get("mode") == AccessMode.OWNER.value
    return {
        "id": record.id,
        "title": record.title,
        "label": record.label,
        "category": record.category,
        "content_markdown": record.content_markdown,
        "composed_chars": len(
            compose_requirement_blocks(
                [
                    rule_requirement_block(
                        record.label,
                        record.content_markdown,
                        shared=(access or {}).get("mode") == AccessMode.SHARED.value,
                        editor=last_editor(record),
                    )
                ]
            )
        ),
        "visibility": dict(record.visibility),
        "include_in_autocomplete": record.include_in_autocomplete,
        "revision": record.revision,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
        **({"last_editor": last_editor(record)} if owner_view else {}),
        **({"access": access} if access is not None else {}),
    }


def build_router(container: "AppContainer") -> APIRouter:
    """Bind the prompt-template routes against the container.

    Raises:
        RuntimeError: When called without a wired template service —
            registration is a composition decision, not a runtime
            fallback.
    """
    service = container.prompt_template_service
    if service is None:
        raise RuntimeError(
            "build_router(prompt_templates) requires a wired template "
            "service."
        )
    router = APIRouter()
    principal_dep = container.principal_dependency
    user_context_dep = container.user_context_dependency

    @router.get("/v1/prompt-templates", response_model=PromptTemplateList, response_model_exclude_unset=True)
    async def list_templates(
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """The caller's visible templates, newest first.

        The list is also the lazy seeding chokepoint: a scoped
        user's FIRST listing installs the stock prompts atomically —
        once, ever — before the visible set is read.
        """
        await service.ensure_default_templates(
            tenant_id=principal.tenant_id,
            visible_to=visible_to,
        )
        records = await service.list_visible(
            tenant_id=principal.tenant_id,
            visible_to=visible_to,
        )
        return {
            "object": "list",
            "data": [
                _template_payload(record, access=access.as_dict())
                for record, access in records
            ],
        }

    @router.post(
        "/v1/prompt-templates",
        status_code=201,
        response_model=PromptTemplateOut,
        response_model_exclude_unset=True,
        responses=BAD_REQUEST,
        openapi_extra=CREATE_BODY.openapi_extra,
    )
    async def create_template(
        req: Request,
        principal: Principal = Depends(principal_dep),
    ):
        """Create one template; scoped principals own what they create."""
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
        except PromptTemplateValidationError as exc:
            return error_response(400, str(exc), "invalid_request_error")
        access = ResourceAccess(
            AccessMode.OWNER
            if principal.kind in _SCOPED_KINDS
            else AccessMode.UNSCOPED
        )
        return _template_payload(record, access=access.as_dict())

    @router.put(
        "/v1/prompt-templates/{template_id}",
        response_model=PromptTemplateOut,
        response_model_exclude_unset=True,
        responses={**BAD_REQUEST, **_NOT_FOUND_OR_STALE},
        openapi_extra=UPDATE_BODY.openapi_extra,
    )
    async def update_template(
        template_id: str,
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """Replace the writable fields (edit grant required).

        The edit grant decides before the body is read, so a broken body
        changes nothing about the 404 of a template the caller may not
        change. ``expected_revision`` is mandatory; a stale value yields 409.
        """
        try:
            await service.require_editable(
                template_id, tenant_id=principal.tenant_id, visible_to=visible_to
            )
        except PromptTemplateNotFound:
            return error_response(404, "Template not found", "not_found")
        body, refusal = await UPDATE_BODY.read(req)
        if refusal is not None:
            return refusal
        try:
            record = await service.update(
                template_id,
                body.model_dump(exclude={"expected_revision"}),
                tenant_id=principal.tenant_id,
                expected_revision=body.expected_revision,
                visible_to=visible_to,
            )
        except PromptTemplateValidationError as exc:
            return error_response(400, str(exc), "invalid_request_error")
        except PromptTemplateConflict as exc:
            return error_response(
                409,
                "The template has changed in the meantime",
                "conflict",
                current_revision=exc.current_revision,
            )
        except PromptTemplateNotFound:
            return error_response(
                404, "Template not found", "not_found"
            )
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
        return _template_payload(record, access=access.as_dict())

    @router.delete("/v1/prompt-templates/{template_id}", status_code=204)
    async def delete_template(
        template_id: str,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """Delete one template (owner-only) and revoke its shares."""
        try:
            await service.delete(
                template_id,
                tenant_id=principal.tenant_id,
                visible_to=visible_to,
            )
        except PromptTemplateNotFound:
            return error_response(
                404, "Template not found", "not_found"
            )

    return router
