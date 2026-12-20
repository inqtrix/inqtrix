"""Agent-session endpoints (Agent-Desk saved sessions).

Thin per-surface router mirroring chat_history / asset_records: parse, delegate
to
:class:`~inqtrix.services.agent_sessions_service.AgentSessionsService`,
serialize. Sessions are private per owner within a workspace. The LIST and
the single-session GET both carry the small ``items_json`` settings body.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, UUID4, model_validator
from fastapi.responses import JSONResponse, Response

from inqtrix.auth.principal import Principal, UserContext
from inqtrix.harness.contracts.ports import AgentInput, InputSource
from inqtrix.harness.contracts.results import SourcePolicy
from inqtrix.pagination import clamp_limit
from inqtrix.project.agent_inputs import (
    MAX_INPUT_BYTES, MAX_INPUT_SOURCES, InputConflict, InputSourceDenied, InputSpace, Submission,
)
from inqtrix.server.body_models import BAD_REQUEST, JsonBody
from inqtrix.server.routers import pin_run_collections, stack_error_response
from inqtrix.services.agent_context import StackResolutionError, check_run_choices
from inqtrix.services.overrides import AgentOverridesRequest
from inqtrix.project.agent_sessions_ports import (
    AgentSession,
    AgentSessionGroup,
    AgentSessionGroupNotFound,
    AgentSessionNotFound,
)
from inqtrix.runs.deletion_operations import DeletionOperationConflict
from inqtrix.project.session_titles import SessionTitleConflict, parse_title_intent
from inqtrix.server.routers.agent_runs import artifact_meta_payload
from inqtrix.services.request_parsing import (
    error_response,
    read_json_object,
    workspace_id_for_write,
    workspace_id_from_request,
)

if TYPE_CHECKING:
    from inqtrix.server.container import AppContainer


class InputSourceIn(BaseModel):
    """A canvas reference, or a request to change scope which a hint must refuse."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["canvas", "collection", "project"]
    id: str = Field(min_length=1, max_length=128)
    revision: int | None = Field(default=None, ge=1, le=2**31 - 1, strict=True)


class FollowupScope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    collection_ids: list[str] | None = None
    scope: Literal["all"] | None = None


class FollowupOptions(BaseModel):
    """Author choices only. Run identity, grants and provider credentials are server-owned."""

    model_config = ConfigDict(extra="forbid")
    stack: str | None = None
    agent_overrides: AgentOverridesRequest | None = None
    autonomy: Literal["strict", "balanced", "autonomous"] | None = None
    source_policy: SourcePolicy | None = None
    knowledge_filters: FollowupScope | None = None
    ui_language: Literal["de", "en"] | None = None
    time_zone: str | None = None
    response_form: Literal["auto", "chat", "canvas"] | None = None


def _contains_null(value: Any) -> bool:
    """Postgres text and jsonb cannot represent an embedded NUL."""
    if isinstance(value, dict):
        return any(_contains_null(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_null(item) for item in value)
    return isinstance(value, str) and "\x00" in value


class AgentInputIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_key: UUID4
    target_run_id: str = Field(min_length=1)
    delivery: Literal["next_step", "next_turn"]
    text: str = Field(min_length=1)
    source_refs: list[InputSourceIn] = Field(default_factory=list, max_length=MAX_INPUT_SOURCES)
    options: FollowupOptions | None = None
    replaces_input_id: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def check_content(self) -> "AgentInputIn":
        if self.delivery == "next_step" and (self.options is not None or self.replaces_input_id is not None):
            raise ValueError("Only a follow-up assignment accepts options or replaces a held input.")
        if not self.text.strip() or not self.target_run_id.strip():
            raise ValueError("Message and target must not be blank.")
        if len(self.text.encode()) > MAX_INPUT_BYTES:
            raise ValueError(f"Message text exceeds {MAX_INPUT_BYTES} UTF-8 bytes.")
        if any(ref.kind == "canvas" and ref.revision is None for ref in self.source_refs):
            raise ValueError("A canvas reference requires the selected revision.")
        if _contains_null(self.model_dump()):
            raise ValueError("Input fields must not contain a null character.")
        return self


class AgentInputList(BaseModel):
    data: list[AgentInput]
    remaining: InputSpace | None
    has_more: bool


INPUT_BODY = JsonBody(AgentInputIn)


async def _followup_options(container: "AppContainer", submission: Submission, visible_to: UserContext | None):
    """Freeze choices at submission, before the next run's independent admission."""
    settings = container.settings.agent_platform
    body = {"mode": "agent_kernel", **submission.options}
    resolved = container.resolver.resolve(body)
    agent = resolved.agent_settings
    autonomy = body.get("autonomy", settings.default_autonomy.strip())
    check_run_choices(submission.text, agent.max_question_length, autonomy, settings.allow_autonomous)
    policy = SourcePolicy.model_validate(body.get("source_policy", {}))
    filters = resolved.knowledge_filters
    if policy.knowledge == "disabled" and (filters.get("scope") or filters.get("collection_ids")):
        raise InputSourceDenied("Knowledge is disabled for this follow-up.")
    if policy.knowledge == "available":
        await pin_run_collections(container, resolved, visible_to)
        if visible_to is not None and filters.get("collection_ids") is None:
            filters["collection_ids"] = []
    overrides = dict(resolved.agent_overrides)
    for name in ("model", "model_tier", "effort", "tier"):
        if value := getattr(agent, name):
            overrides[name] = value
    return {
        **body, "stack": resolved.stack_name, "autonomy": autonomy, "agent_overrides": overrides,
        "execution_scopes": sorted(visible_to.principal.scopes) if visible_to else [],
        "choices": resolved.followup_choices(),
        "knowledge_filters": filters, "source_policy": policy.model_dump(mode="json"),
    }


def _caller_user_id(principal: Principal) -> uuid.UUID | None:
    return principal.user_id if principal.kind in ("oidc_session", "pat") else None


def _meta_payload(s: AgentSession) -> dict[str, Any]:
    return {
        "id": s.id, "title": s.title,
        "title_revision": s.title_revision, "title_source": s.title_source,
        "group_id": s.group_id,
        "created_at": s.created_at, "updated_at": s.updated_at,
        "lifecycle_status": s.lifecycle_status,
        "deletion_operation_id": s.deletion_operation_id,
        "deletion_stage": s.deletion_stage,
        "deletion_error": s.deletion_error,
    }


def _full_payload(s: AgentSession) -> dict[str, Any]:
    return {**_meta_payload(s), "items_json": s.items_json}


def _group_payload(group: AgentSessionGroup) -> dict[str, Any]:
    return {
        "id": group.id,
        "title": group.title,
        "created_at": group.created_at,
        "updated_at": group.updated_at,
    }


def _require_numbers(body: dict[str, Any]) -> bool:
    return isinstance(body.get("created_at"), (int, float)) and isinstance(
        body.get("updated_at"), (int, float)
    )


def build_router(container: "AppContainer") -> APIRouter:
    service = container.agent_sessions_service
    deletion_service = container.asset_deletion_service
    if service is None:
        raise RuntimeError(
            "build_router(agent_sessions) requires a wired service."
        )
    router = APIRouter()
    principal_dep = container.principal_dependency
    users = getattr(container.auth_provider, "users", None)
    user_context_dep = container.user_context_dependency

    async def input_owner(req, session_id, principal, visible_to):
        return await service.input_session(
            session_id, visible_to=visible_to, workspace_id=await workspace_id_for_write(req, principal, users),
        )

    @router.post(
        "/v1/agent-sessions/{session_id}/inputs", response_model=AgentInput,
        openapi_extra=INPUT_BODY.openapi_extra, responses=BAD_REQUEST,
    )
    async def submit_input(
        session_id: str, req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        try:
            owner = await input_owner(req, session_id, principal, visible_to)
            body, refusal = await INPUT_BODY.read(req)
            if refusal is not None:
                return refusal
            assert body is not None
            if any(ref.kind != "canvas" for ref in body.source_refs):
                raise InputSourceDenied("Collections and projects require a new run.")
            submission = Submission(
                client_key=body.client_key, target_run_id=body.target_run_id, delivery=body.delivery, text=body.text,
                source_refs=tuple(InputSource(ref.id, ref.revision) for ref in body.source_refs),
                options=body.options.model_dump(mode="json", exclude_none=True) if body.options else {},
                replaces_input_id=body.replaces_input_id,
            )
            return await service.submit_input(
                owner, submission, resolve_options=lambda: _followup_options(container, submission, visible_to),
            )
        except AgentSessionNotFound:
            return error_response(404, "Session or input not found", "not_found")
        except InputConflict as exc:
            return error_response(409, str(exc), "input_conflict")
        except InputSourceDenied as exc:
            return error_response(403, str(exc), "invalid_source")
        except StackResolutionError as exc:
            return stack_error_response(exc)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)

    @router.get("/v1/agent-sessions/{session_id}/inputs", response_model=AgentInputList)
    async def list_inputs(
        session_id: str, req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        try:
            owner = await input_owner(req, session_id, principal, visible_to)
            after = req.query_params.get("after", "0")
            if not after.isascii() or not after.isdecimal() or len(after) > 19 or int(after) > 2**63 - 1:
                return error_response(400, "Invalid input sequence.", "invalid_request_error")
            limit = clamp_limit(req.query_params.get("limit"))
            rows, remaining = await service.store.list_inputs(
                owner, int(after), limit + 1, req.query_params.get("target_run_id"),
            )
            return AgentInputList(data=rows[:limit], remaining=remaining, has_more=len(rows) > limit)
        except AgentSessionNotFound:
            return error_response(404, "Session or input not found", "not_found")

    @router.post("/v1/agent-sessions/{session_id}/inputs/{input_id}/cancel", response_model=AgentInput)
    async def cancel_input(
        session_id: str, input_id: str, req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        try:
            owner = await input_owner(req, session_id, principal, visible_to)
            return await service.store.cancel_input(owner, input_id)
        except AgentSessionNotFound:
            return error_response(404, "Session or input not found", "not_found")
        except InputConflict as exc:
            return error_response(409, str(exc), "input_conflict")

    @router.get("/v1/agent-sessions")
    async def list_sessions(req: Request, principal: Principal = Depends(principal_dep)):
        sessions = await service.list_sessions(
            caller_user_id=_caller_user_id(principal),
            workspace_id=workspace_id_from_request(req),
        )
        return {"object": "list", "data": [_full_payload(s) for s in sessions]}

    @router.get("/v1/agent-session-groups")
    async def list_groups(req: Request, principal: Principal = Depends(principal_dep)):
        groups = await service.list_groups(
            caller_user_id=_caller_user_id(principal),
            workspace_id=workspace_id_from_request(req),
        )
        return {"object": "list", "data": [_group_payload(group) for group in groups]}

    @router.put("/v1/agent-session-groups/{group_id}")
    async def save_group(
        group_id: str,
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        body, error = await read_json_object(req)
        if error is not None:
            return error
        if not _require_numbers(body):
            return error_response(400, "Invalid body", "invalid_request_error")
        try:
            group = await service.save_group(
                id=group_id, title=str(body.get("title", "")),
                created_at=float(body["created_at"]),
                updated_at=float(body["updated_at"]),
                caller_user_id=_caller_user_id(principal),
                workspace_id=await workspace_id_for_write(req, principal, users),
                visible_to=visible_to,
            )
        except AgentSessionGroupNotFound:
            return error_response(404, "Folder not found", "not_found")
        return _group_payload(group)

    @router.delete("/v1/agent-session-groups/{group_id}", status_code=204)
    async def delete_group(
        group_id: str,
        req: Request,
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        try:
            await service.delete_group(
                group_id, visible_to=visible_to,
                request_workspace_id=workspace_id_from_request(req),
            )
        except AgentSessionGroupNotFound:
            return error_response(404, "Folder not found", "not_found")

    control_service = container.agent_control_service

    @router.get("/v1/agent-sessions/{session_id}/artifacts")
    async def list_session_artifacts(
        session_id: str,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """Session-scoped artifact metadata, anchor-independent.

        A session artifact's ``run_id`` re-anchors to the newest updating
        run, so run-scoped listings silently lose it from older runs —
        this listing keys on the SESSION and therefore never does. Rows
        are meta-only (bodies stay on the run detail route) and carry the
        CURRENT ``run_id`` anchor for the client's follow-up reads.
        Owner-private like every session route (indistinct 404).
        """
        if control_service is None:
            return error_response(404, "Session not found", "not_found")
        try:
            await service.get_session(session_id, visible_to=visible_to)
        except AgentSessionNotFound:
            return error_response(404, "Session not found", "not_found")
        artifacts = await control_service.list_session_artifacts(session_id)
        return {
            "object": "list",
            "data": [artifact_meta_payload(row) for row in artifacts],
        }

    @router.get("/v1/agent-sessions/{session_id}")
    async def get_session(
        session_id: str,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        try:
            session = await service.get_session(session_id, visible_to=visible_to)
        except AgentSessionNotFound:
            return error_response(404, "Session not found", "not_found")
        return _full_payload(session)

    @router.put("/v1/agent-sessions/{session_id}")
    async def save_session(
        session_id: str,
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        body, error = await read_json_object(req)
        if error is not None:
            return error
        if not _require_numbers(body):
            return error_response(400, "Invalid body", "invalid_request_error")
        items_json = body.get("items_json", "[]")
        if not isinstance(items_json, str):
            return error_response(400, "items_json must be a string", "invalid_request_error")
        group_id = body.get("group_id")
        if group_id is not None and not isinstance(group_id, str):
            return error_response(400, "group_id must be a string or null", "invalid_request_error")
        try:
            title_revision, title_source = parse_title_intent(body)
        except ValueError as exc:
            return error_response(400, str(exc), "invalid_request_error")
        try:
            session = await service.save_session(
                id=session_id, title=str(body.get("title", "")), items_json=items_json,
                group_id=group_id,
                created_at=float(body["created_at"]), updated_at=float(body["updated_at"]),
                caller_user_id=_caller_user_id(principal),
                workspace_id=await workspace_id_for_write(req, principal, users), visible_to=visible_to,
                title_revision=title_revision, title_source=title_source,
            )
        except SessionTitleConflict as exc:
            return error_response(409, str(exc), "session_title_conflict")
        except AgentSessionGroupNotFound:
            return error_response(404, "Folder not found", "not_found")
        except AgentSessionNotFound:
            return error_response(404, "Session not found", "not_found")
        payload = _full_payload(session)
        payload["title_preserved"] = session.title != str(body.get("title", "")) or (title_revision is not None and session.title_source != title_source)
        return payload

    @router.delete("/v1/agent-sessions/{session_id}")
    async def delete_session(
        session_id: str,
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        try:
            if service.durable:
                summary = await deletion_service.start_agent_session(
                    session_id,
                    principal=principal,
                    visible_to=visible_to,
                    workspace_id=workspace_id_from_request(req),
                )
                return JSONResponse(status_code=202, content=summary)
            await service.delete_session(
                session_id, visible_to=visible_to,
                request_workspace_id=workspace_id_from_request(req),
            )
        except AgentSessionNotFound:
            return error_response(404, "Session not found", "not_found")
        except DeletionOperationConflict:
            return error_response(
                409, "Session is already being deleted", "deletion_in_progress"
            )
        return Response(status_code=204)

    return router
