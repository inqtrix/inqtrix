"""Native run lifecycle endpoints (``/v1/runs*``).

Submission dispatches through the
:class:`~inqtrix.services.run_service.RunService`; the read side
(list/get/result/cancel/events) consumes the in-memory run store
directly — it already is the repository surface.
"""

from __future__ import annotations

import logging
from functools import partial
from typing import TYPE_CHECKING, Mapping

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from inqtrix import aio
from inqtrix.runs.admission import ADMISSION_RETRY_SECONDS
from inqtrix.observability.capacity import capacity_monitor
from inqtrix.auth.principal import (
    Principal,
    UserContext,
)
from inqtrix.auth.principal_generation import PrincipalChangedError
from inqtrix.constants import (
    AGENT_MODE_IDS,
    AGENT_SOURCE_ACCESS,
    AGENT_SOURCE_IDS,
    AGENT_TOOL_DIRECTIVES,
)
from pydantic import ValidationError

from inqtrix.agents.report_requirement import REPORT_GUIDANCE_MAX_CHARS
from inqtrix.services.attached_report_resolver import (
    AttachedReportError,
    resolve_attached_reports,
)
from inqtrix.services.report_requirement_resolver import (
    ReportRequirementError,
    resolve_report_requirement,
)

from inqtrix.harness.contracts.results import (
    CANVAS_COMMENT_MAX_CHARS,
    CANVAS_CONTEXT_MAX_COMMENTS,
    CANVAS_QUOTE_CONTEXT_MAX_CHARS,
    CANVAS_QUOTE_MAX_CHARS,
    CanvasContext,
    SourcePolicy,
)
from inqtrix.content.skills import SkillNotFound
from inqtrix.exceptions import RunCleanupFailed
from inqtrix.project.agent_sessions_ports import AgentSessionNotFound
from inqtrix.project.knowledge_sessions_ports import KnowledgeSessionNotFound
from inqtrix.quota.models import QuotaDimension, QuotaExceeded
from inqtrix.result import merge_knowledge_result_payload
from inqtrix.server.metrics import record_admission_rejected
from inqtrix.server.routers import (
    pin_run_collections,
    quota_error_response,
    stack_error_response,
)
from inqtrix.runs.shared import EVENT_PAGE_LIMIT
from inqtrix.server.event_stream import event_stream_response, live_frames
from inqtrix.server.stream_authorization import (
    live_user_context,
    viewer_frame_gate,
)
from inqtrix.exceptions import RunNotFound
from inqtrix.runs.records import (
    RunActive,
    RunPerUserLimit,
    RunQueueFull,
    RunSessionActive,
)
from inqtrix.runs.shared import format_sse_event
from inqtrix.pagination import (
    InvalidCursor,
    clamp_limit,
    decode_cursor,
    list_envelope,
)
from inqtrix.services.agent_context import StackResolutionError, check_run_choices
from inqtrix.services.request_parsing import (
    error_response,
    format_history,
    incognito_from_request,
    question_and_messages,
    time_zone_from_request,
    ui_language_from_request,
    workspace_id_for_write,
    workspace_id_from_request,
)
from inqtrix.harness.contracts.events import (
    EVENT_CONTRACT_VERSION,
    RUN_CANCELLED_EVENT,
    RUN_COMPLETED_EVENT,
    RUN_FAILED_EVENT,
    STREAM_LIVE_EVENT,
)

if TYPE_CHECKING:
    from inqtrix.server.container import AppContainer

log = logging.getLogger(__name__)

TERMINAL_EVENTS = {
    RUN_COMPLETED_EVENT,
    RUN_FAILED_EVENT,
    RUN_CANCELLED_EVENT,
}

MAX_EVENT_SEQUENCE = 2**63 - 1
"""The largest sequence a run's event log can hold (a signed 64-bit column)."""


def event_sequence(raw: str) -> int | None:
    """*raw* as an event cursor, or ``None`` when it is no sequence number.

    Only ASCII digits up to the largest sequence count: a wrong cursor is
    the client's error and never a replay from the start.
    """
    digits = raw.lstrip("0")
    if not (raw.isascii() and raw.isdigit()) or len(digits) > len(str(MAX_EVENT_SEQUENCE)):
        return None
    cursor = int(digits or "0")
    return cursor if cursor <= MAX_EVENT_SEQUENCE else None


def _event_cursor(req: Request) -> int | None:
    """The sequence a replay starts after, or ``None`` for a cursor that is no sequence number.

    ``?after`` wins over the ``Last-Event-ID`` header; without either the
    replay starts at the beginning.
    """
    raw = req.query_params.get("after")
    if raw is None:
        raw = req.headers.get("last-event-id")
    if raw is None:
        return 0
    return event_sequence(raw)


def live_marker(run_id: str) -> dict[str, object]:
    """The frame between a run's replay and its live frames; it names the event contract version."""
    return {
        "type": STREAM_LIVE_EVENT,
        "run_id": run_id,
        "event_contract_version": EVENT_CONTRACT_VERSION,
    }


_SERVER_SET_RUN_FIELDS = frozenset({"work_profile", "handover", "workflow_input"})
"""Request fields that turn a run into an internal role of another run. Only
server code sets them, on the child submission seam."""

_SERVER_RESOLVED_RUN_FIELDS = frozenset({"report_rules", "report_requirement"})
"""Request fields the server derives from what the client attached. The
rule parts are resolved from the caller's own catalog at submission and
the requirement text is composed from them and the typed guidance; a
client value would name rules or revisions the run never resolved, or
carry text no resolver composed."""


def _parse_agent_source_policy(
    body: Mapping[str, object],
) -> SourcePolicy:
    """Validate the additive Agent Desk source wire contract.

    Web is the session's switch; project knowledge follows the attached
    collections (the composer derives it). Durable replay receives the
    normalized value and validates it again through
    :class:`~inqtrix.harness.contracts.results.RunRequest`.

    Raises:
        ValueError: With a user-facing validation message.
    """
    raw_policy = body.get("source_policy")
    if raw_policy is None:
        return SourcePolicy()
    if not isinstance(raw_policy, dict):
        raise ValueError("source_policy must be an object.")
    unknown = sorted(set(raw_policy) - set(AGENT_SOURCE_IDS))
    if unknown:
        raise ValueError(
            "source_policy allows only: " + ", ".join(AGENT_SOURCE_IDS)
        )
    invalid = [
        key
        for key, value in raw_policy.items()
        if value not in AGENT_SOURCE_ACCESS
    ]
    if invalid:
        raise ValueError(
            "source_policy values must be available or disabled."
        )
    return SourcePolicy.model_validate(raw_policy)


def build_router(container: "AppContainer") -> APIRouter:
    """Bind the native run routes against the container."""
    router = APIRouter()
    settings = container.settings
    resolver = container.resolver
    run_service = container.run_service
    run_store = container.run_store
    principal_dep = container.principal_dependency
    users = getattr(container.auth_provider, "users", None)
    user_context_dep = container.user_context_dependency
    share_service = container.share_service
    workspace_admin = container.workspace_admin
    skill_service = container.skill_service

    @router.post("/v1/runs")
    async def create_run(
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """Create a queued native research run for browser UI clients."""
        try:
            body = await req.json()
        except Exception:
            return error_response(400, "Invalid JSON body", "invalid_request_error")
        if not isinstance(body, dict):
            return error_response(
                400, "Invalid JSON body", "invalid_request_error"
            )
        reserved = sorted(
            (_SERVER_SET_RUN_FIELDS | _SERVER_RESOLVED_RUN_FIELDS) & set(body)
        )
        if reserved:
            # Refused, not ignored: a client that believes it started a
            # role run, or attached rules by naming their parts or their
            # composed text, must learn that it did not.
            return error_response(
                400,
                f"{', '.join(reserved)} can only be set by the server.",
                "invalid_request_error",
            )

        try:
            source_policy = _parse_agent_source_policy(body)
        except ValueError as exc:
            return error_response(
                400, str(exc), "invalid_request_error"
            )

        resolution_body = dict(body)

        try:
            workspace_id = await workspace_id_for_write(req, principal, users, body)
            question, messages = question_and_messages(body, settings.server)
            incognito = incognito_from_request(body)
            resolved = resolver.resolve(resolution_body)
            ui_language = ui_language_from_request(
                body, resolved.mode, modes=("knowledge", "agent_kernel")
            )
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        except StackResolutionError as exc:
            return stack_error_response(exc)

        is_agent = resolved.mode in AGENT_MODE_IDS

        try:
            await pin_run_collections(container, resolved, visible_to)
            check_run_choices(
                question, resolved.agent_settings.max_question_length, body.get("autonomy") if is_agent else None,
                settings.agent_platform.allow_autonomous,
            )
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)

        history = format_history(
            messages, max_messages=settings.server.max_messages_history
        )

        # Agent submission extras: validated here, inert for every
        # other mode. The agent kind drives the additive summary keys and
        # the cancel cascade.
        autonomy = body.get("autonomy")
        if autonomy is not None and autonomy not in (
            "strict",
            "balanced",
            "autonomous",
        ):
            return error_response(
                400,
                "autonomy must be strict, balanced or autonomous.",
                "invalid_request_error",
            )
        session_id = body.get("session_id")
        if session_id is not None and (
            not isinstance(session_id, str) or not session_id.strip()
        ):
            return error_response(
                400,
                "session_id must be a non-empty string.",
                "invalid_request_error",
            )
        document_id = body.get("document_id")
        if document_id is not None and (
            not isinstance(document_id, str) or not document_id.strip()
        ):
            return error_response(
                400,
                "document_id must be a non-empty string.",
                "invalid_request_error",
            )
        response_form = body.get("response_form")
        if response_form is not None and response_form not in (
            "auto",
            "chat",
            "canvas",
        ):
            return error_response(
                400,
                "response_form must be auto, chat or canvas.",
                "invalid_request_error",
            )
        if incognito and resolved.mode != "knowledge":
            return error_response(
                400,
                "incognito applies only to knowledge mode.",
                "invalid_request_error",
            )
        if incognito and session_id is not None:
            # A saved session keeps its answers; an incognito ask keeps none.
            return error_response(
                400,
                "An incognito ask cannot belong to a saved session.",
                "invalid_request_error",
            )
        is_saved_session_run = is_agent or resolved.mode == "knowledge"
        if session_id is not None and not is_saved_session_run:
            return error_response(
                400,
                "session_id applies only to agent or knowledge mode.",
                "invalid_request_error",
            )
        if response_form is not None and not is_agent:
            return error_response(
                400,
                "response_form applies only to agent modes.",
                "invalid_request_error",
            )
        if "source_policy" in body and not is_agent:
            return error_response(
                400,
                "source_policy applies only to agent modes.",
                "invalid_request_error",
            )
        # Canvas attachment: validated strictly, and only where it
        # is actually consumed — the kernel user message. Any other mode
        # REJECTS instead of silently dropping the attachment.
        raw_canvas_context = body.get("canvas_context")
        canvas_context = None
        if raw_canvas_context is not None:
            if resolved.mode != "agent_kernel":
                return error_response(
                    400,
                    "canvas_context applies only to agent kernel mode.",
                    "invalid_request_error",
                )
            try:
                canvas_context = CanvasContext.model_validate(
                    raw_canvas_context
                )
            except ValidationError as exc:
                first = exc.errors()[0]
                location = ".".join(str(part) for part in first["loc"])
                return error_response(
                    400,
                    "Invalid canvas_context"
                    + (f" ({location}: {first['msg']})" if location else "")
                    + f' — Limits: max. {CANVAS_CONTEXT_MAX_COMMENTS} comments; quote {CANVAS_QUOTE_MAX_CHARS}, context {CANVAS_QUOTE_CONTEXT_MAX_CHARS}, comment {CANVAS_COMMENT_MAX_CHARS} characters. Content is never truncated during transfer.',
                    "invalid_request_error",
                )
        # Result requirement set BEFORE the run, its only entry point.
        # Ids only: the server resolves
        # label, revision and body from the CALLER's own catalog, so a
        # client can never put unchecked text into the writing prompts.
        raw_report_guidance = body.get("report_guidance")
        raw_report_rule_ids = body.get("report_rule_ids")
        report_requirement = ""
        report_rules: list[dict[str, object]] = []
        if raw_report_guidance is not None or raw_report_rule_ids is not None:
            if not is_agent:
                return error_response(
                    400,
                    "report_guidance/report_rule_ids apply only to agent modes.",
                    "invalid_request_error",
                )
            if raw_report_guidance is not None and (
                not isinstance(raw_report_guidance, str)
                or len(raw_report_guidance) > REPORT_GUIDANCE_MAX_CHARS
            ):
                return error_response(
                    400,
                    f'report_guidance must be a string of at most {REPORT_GUIDANCE_MAX_CHARS} characters.',
                    "invalid_request_error",
                )
            # The shape only: the rule cap counts DISTINCT rules and is
            # enforced by the resolver both entry points share.
            if raw_report_rule_ids is not None and (
                not isinstance(raw_report_rule_ids, list)
                or any(
                    not isinstance(item, str) or not item.strip()
                    for item in raw_report_rule_ids
                )
            ):
                return error_response(
                    400,
                    "report_rule_ids must be a list of rule IDs.",
                    "invalid_request_error",
                )
            try:
                # The composed text is what the writers read; the parts
                # ({template_id, label, title, revision}) are what the user chose.
                # Both ride the durable request, the parts server-set only:
                # they bind the run's transcript to the revisions it is
                # frozen under.
                report_requirement, report_rules = await resolve_report_requirement(
                    free_text=(raw_report_guidance or "").strip(),
                    template_ids=raw_report_rule_ids or [],
                    prompt_templates=container.prompt_template_service,
                    visible_to=visible_to,
                )
            except ReportRequirementError as exc:
                # Loud, never silent: a run that quietly starts without
                # the requirements the user attached is the exact failure
                # this feature exists to prevent.
                return error_response(
                    400,
                    " ".join(exc.messages),
                    "invalid_request_error",
                )
        # Attached research reports: ids only. Existence, completion
        # and the name are read server-side under the CALLER's visibility,
        # like the prompt-library rules — a run whose attachments silently
        # vanished is the failure this channel exists to prevent.
        raw_report_ids = body.get("report_ids")
        attached_reports: list[dict[str, object]] = []
        if raw_report_ids is not None:
            if resolved.mode != "agent_kernel":
                return error_response(
                    400,
                    "report_ids applies only to agent kernel mode.",
                    "invalid_request_error",
                )
            if not isinstance(raw_report_ids, list) or any(
                not isinstance(item, str) or not item.strip()
                for item in raw_report_ids
            ):
                return error_response(
                    400,
                    "report_ids must be a list of run IDs.",
                    "invalid_request_error",
                )
            try:
                attached_reports = await resolve_attached_reports(
                    raw_report_ids,
                    run_store=run_store,
                    visible_to=visible_to,
                )
            except AttachedReportError as exc:
                return error_response(
                    400, " ".join(exc.messages), "invalid_request_error"
                )
        if is_agent and autonomy is None:
            autonomy = settings.agent_platform.default_autonomy

        # Skill admission is strict like collections: ONE invisible
        # skill denies the whole submission (a run that
        # silently ran with fewer skills than attached would change
        # behavior without a trace), and the count cap is enforced
        # here, never prompted.
        raw_skill_ids = body.get("skill_ids")
        skill_ids: list[str] = []
        skill_revisions: dict[str, int] = {}
        if raw_skill_ids is not None:
            if not is_agent:
                return error_response(
                    400,
                    "skill_ids applies only to agent modes.",
                    "invalid_request_error",
                )
            if not isinstance(raw_skill_ids, list) or any(
                not isinstance(item, str) or not item.strip()
                for item in raw_skill_ids
            ):
                return error_response(
                    400,
                    "skill_ids must be a list of non-empty strings.",
                    "invalid_request_error",
                )
            skill_ids = list(
                dict.fromkeys(item.strip() for item in raw_skill_ids)
            )
            max_attached = settings.agent_platform.skills_max_attached
            if len(skill_ids) > max_attached:
                return error_response(
                    400,
                    f'At most {max_attached} skills per run.',
                    "invalid_request_error",
                )
            if skill_ids and skill_service is None:
                return error_response(
                    400,
                    "Skills are not configured on this server.",
                    "invalid_request_error",
                )
            for skill_id in skill_ids:
                try:
                    record, _shared = await skill_service.get_visible(
                        skill_id,
                        tenant_id=principal.tenant_id,
                        visible_to=visible_to,
                    )
                    skill_revisions[skill_id] = record.revision
                except SkillNotFound:
                    return error_response(
                        404,
                        f'Skill not found: {skill_id}',
                        "not_found",
                    )
        raw_directives = body.get("tool_directives")
        tool_directives: list[str] = []
        if raw_directives is not None:
            if not is_agent:
                return error_response(
                    400,
                    "tool_directives applies only to agent modes.",
                    "invalid_request_error",
                )
            if not isinstance(raw_directives, list) or any(
                item not in AGENT_TOOL_DIRECTIVES for item in raw_directives
            ):
                return error_response(
                    400,
                    "tool_directives allows only: "
                    + ", ".join(AGENT_TOOL_DIRECTIVES),
                    "invalid_request_error",
                )
            tool_directives = list(dict.fromkeys(raw_directives))

        if is_agent and session_id is not None:
            try:
                await container.agent_sessions_service.claim_session(
                    session_id,
                    title=question[:120],
                    caller_user_id=(
                        principal.user_id
                        if principal.kind in ("oidc_session", "pat")
                        else None
                    ),
                    workspace_id=workspace_id,
                    visible_to=visible_to,
                )
            except AgentSessionNotFound:
                return error_response(
                    404, "Session not found", "not_found"
                )
        elif resolved.mode == "knowledge" and session_id is not None:
            try:
                await container.knowledge_sessions_service.claim_session(
                    session_id,
                    title=question[:120],
                    caller_user_id=(
                        principal.user_id
                        if principal.kind in ("oidc_session", "pat")
                        else None
                    ),
                    workspace_id=workspace_id,
                    visible_to=visible_to,
                )
            except KnowledgeSessionNotFound:
                return error_response(
                    404, "Session not found", "not_found"
                )

        try:
            remaining = (
                await container.quota_service.check(principal, QuotaDimension.LLM_TOKENS)
                if container.quota_service is not None else None
            )
            # A sync service on its way to the store: not on the loop, which
            # the store needs, and not on the short-work lane.
            summary = await aio.run_legacy_segment(partial(
                run_service.submit,
                remaining_tokens=remaining,
                question=question,
                history=history,
                messages=messages,
                resolved=resolved,
                workspace_id=workspace_id,
                principal=principal,
                kind="agent" if is_agent else "standard",
                session_id=session_id,
                autonomy=(autonomy or "") if is_agent else "",
                document_id=(document_id or "") if is_agent else "",
                # "auto" is the wire default — stored as "" (no choice;
                # the run's Stufe and the model decide the deliverable form).
                response_form=(
                    ""
                    if not is_agent or response_form in (None, "auto")
                    else str(response_form)
                ),
                skill_ids=skill_ids,
                skill_revisions=skill_revisions,
                tool_directives=tool_directives,
                source_policy=source_policy if is_agent else None,
                canvas_context=canvas_context,
                report_requirement=report_requirement,
                report_rules=report_rules,
                attached_reports=attached_reports,
                incognito=incognito,
                ui_language=ui_language,
                time_zone=time_zone_from_request(body),
            ))
        except QuotaExceeded as exc:
            return quota_error_response(exc)
        except RunQueueFull as exc:
            personal = isinstance(exc, RunPerUserLimit)
            reason = "per_user_limit" if personal else "queue_full"
            record_admission_rejected(reason)
            if not personal:
                capacity_monitor().record("queue_full", limit=settings.server.run_queue_max_size)
            response = error_response(
                429,
                ("Your personal concurrent research limit has been reached. Please wait until your own jobs finish."
                 if personal else "Too many queued research jobs. Please wait."),
                "rate_limit_error", reason=reason,
            )
            response.headers["Retry-After"] = str(ADMISSION_RETRY_SECONDS)
            return response
        except RunSessionActive:
            return error_response(
                409,
                "An agent run is active or a follow-up is pending in this session.",
                "session_run_active",
            )
        capacity_monitor().record("queue_full", recovered=True, limit=settings.server.run_queue_max_size)
        return JSONResponse(status_code=202, content=summary)

    @router.post("/v1/runs/import")
    async def import_run(
        req: Request,
        principal: Principal = Depends(principal_dep),
    ):
        """Persist a COMPLETED report carried in from a loaded project file.

        A report in a project file is a terminal-run snapshot with no
        server-side execution; importing stores it durably under the caller so
        it survives reload + follows the user across devices (the runs analogue
        of the chat/editor/prompt import-up). ``source_run_id`` is idempotent
        only inside the caller's scope; the server always allocates the public
        ``run_id``. The import never executes the agent (no quota cost).
        """
        try:
            body = await req.json()
        except Exception:
            return error_response(
                400, "Invalid JSON body", "invalid_request_error"
            )
        if not isinstance(body, dict):
            return error_response(
                400, "Invalid JSON body", "invalid_request_error"
            )
        try:
            workspace_id = await workspace_id_for_write(req, principal, users, body)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)

        source_run_id = body.get("source_run_id")
        if not isinstance(source_run_id, str) or not source_run_id.strip():
            return error_response(
                400, "source_run_id is required.", "invalid_request_error"
            )

        def _epoch(value: object) -> float | None:
            return float(value) if isinstance(value, (int, float)) else None

        try:
            imported_snapshot = merge_knowledge_result_payload(
                body.get("snapshot")
                if isinstance(body.get("snapshot"), dict)
                else {}
            )
            imported_result = merge_knowledge_result_payload(
                body.get("result")
                if isinstance(body.get("result"), dict)
                else {},
                imported_snapshot,
            )
            summary = await run_store.aimport_completed_run(
                source_run_id=source_run_id,
                question=str(body.get("question") or ""),
                stack_name=str(body.get("stack") or "default"),
                result=imported_result,
                status=str(body.get("status") or "completed"),
                # Part of the route's contract: a report from a project file
                # may leave out its mode and is then a research report.
                mode=str(body.get("mode") or "research"),
                agent_overrides=body.get("agent_overrides")
                if isinstance(body.get("agent_overrides"), dict)
                else {},
                snapshot=imported_snapshot,
                error=body.get("error")
                if isinstance(body.get("error"), dict)
                else None,
                created_at=_epoch(body.get("created_at")),
                workspace_id=workspace_id,
                created_by_user_id=principal.user_id,
                created_by_tenant_id=principal.tenant_id,
            )
        except ValueError as exc:
            return error_response(400, str(exc), "invalid_request_error")
        return JSONResponse(status_code=200, content=summary)

    @router.get("/v1/runs")
    async def list_runs(
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """List native runs, newest first, keyset-paginated.

        ``?limit`` (default 50, max 200) and ``?cursor`` page a long run
        history instead of materialising it whole on every poll. The
        envelope gains an additive ``next_cursor`` (``null`` on the last
        page); a client that ignores it and reads only ``data`` sees the
        newest page — the full working set for typical active-run counts.
        """
        try:
            workspace_id = workspace_id_from_request(req)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        try:
            after = decode_cursor(req.query_params.get("cursor"))
        except InvalidCursor:
            return error_response(400, "Invalid cursor", "invalid_cursor")
        limit = clamp_limit(req.query_params.get("limit"))
        summaries, next_cursor = await run_store.alist_page(
            limit=limit,
            after=after,
            workspace_id=workspace_id,
            visible_to=visible_to,
        )
        return list_envelope(summaries, next_cursor)

    @router.get("/v1/runs/{run_id}")
    async def get_run(
        run_id: str,
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """Return the current public summary for one native run."""
        try:
            workspace_id = workspace_id_from_request(req)
            return await run_store.aget(
                run_id,
                workspace_id=workspace_id,
                visible_to=visible_to,
            )
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        except RunNotFound:
            return error_response(404, "Run not found", "not_found")

    @router.get("/v1/runs/{run_id}/result")
    async def get_run_result(
        run_id: str,
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """Return the final report payload for a completed native run."""
        try:
            workspace_id = workspace_id_from_request(req)
            summary = await run_store.aget(
                run_id,
                workspace_id=workspace_id,
                visible_to=visible_to,
            )
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        except RunNotFound:
            return error_response(404, "Run not found", "not_found")
        if summary["status"] != "completed":
            return error_response(
                409,
                "Run has not completed yet",
                "run_not_completed",
                status=summary["status"],
            )
        try:
            stored_result = await run_store.aresult(
                run_id,
                workspace_id=workspace_id,
                visible_to=visible_to,
            )
            # The private handoff is available only through the bound child port.
            if "workflow_output" in stored_result:
                stored_result = {key: value for key, value in stored_result.items() if key != "workflow_output"}
            from inqtrix.evidence import project_web_search_payload

            return await aio.run_blocking(
                lambda: merge_knowledge_result_payload(
                    project_web_search_payload(stored_result),
                    summary.get("snapshot")
                    if isinstance(summary.get("snapshot"), dict)
                    else None,
                )
            )
        except RunNotFound:
            return error_response(404, "Run result not found", "not_found")

    @router.post("/v1/runs/{run_id}/cancel")
    async def cancel_run(
        run_id: str,
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """Request cancellation for a queued or running native run."""
        try:
            workspace_id = workspace_id_from_request(req)
            summary, affected_run_ids = await run_store.acancel_tree(
                run_id,
                workspace_id=workspace_id,
                visible_to=visible_to,
            )
            # Waiting/queued runs become terminal synchronously and will not
            # re-enter the algorithm to close their control rows. Running
            # runs retain their worker; its cancellation boundary performs
            # the same domain transition without racing this request.
            control_service = container.agent_control_service
            if control_service is not None:
                await control_service.reconcile_terminal_run_tree(
                    affected_run_ids
                )
            return summary
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        except RunNotFound:
            return error_response(404, "Run not found", "not_found")

    @router.delete("/v1/runs/{run_id}", status_code=204)
    async def delete_run(
        run_id: str,
        req: Request,
        principal: Principal = Depends(principal_dep),
    ):
        """Permanently delete one terminal run (owner-only).

        Durable deletion is the only thing a reload respects: a run removed
        client-side alone re-hydrates from the store on the next list. The
        gate is creator identity (stronger than cancel, which a shared-in
        editor may call); only terminal runs delete (an active run is
        cancelled first). Deleting also revokes any shares so a recipient's
        regular resource list stops naming a run that no longer exists.
        """
        try:
            workspace_id = workspace_id_from_request(req)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        try:
            await run_store.adelete(
                run_id,
                workspace_id=workspace_id,
                requester_user_id=principal.user_id,
            )
        except RunCleanupFailed:
            return error_response(503, "Run cleanup failed; the run is retained for retry.", "run_cleanup_failed")
        except RunNotFound:
            return error_response(404, "Run not found", "not_found")
        except RunActive:
            return error_response(
                409,
                "Run is still active; cancel it first.",
                "run_active",
            )
        if (
            workspace_admin is not None
            and share_service is not None
            and not getattr(run_store, "atomic_resource_effects", False)
        ):
            revoked = await workspace_admin.revoke_shares_for_resource(
                tenant_id=principal.tenant_id,
                resource_type="run",
                resource_id=run_id,
                revoked_by_user_id=principal.user_id,
            )
            if revoked:
                log.info(
                    "Run %s deleted; %d shares revoked", run_id, revoked
                )

    @router.get("/v1/runs/{run_id}/children")
    async def run_children(
        run_id: str,
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """List an agent run's direct child runs, newest first.

        Access is decided on the PARENT (view-share suffices for
        reading); children inherit that visibility through this route
        only — their direct URLs stay owner-scoped.
        """
        try:
            workspace_id = workspace_id_from_request(req)
            await run_store.aget(
                run_id,
                workspace_id=workspace_id,
                visible_to=visible_to,
            )
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        except RunNotFound:
            return error_response(404, "Run not found", "not_found")
        children = await run_store.achildren(run_id)
        return {"object": "list", "data": children}

    @router.get("/v1/runs/{run_id}/events")
    async def run_events(
        run_id: str,
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """Stream a run's stored and live events as SSE.

        The replay starts after a cursor: ``?after=<sequence>``, else the
        ``Last-Event-ID`` header, else the start; a cursor that is no
        sequence number answers 400. Every frame carries ``prev_sequence``
        (see :class:`~inqtrix.runs.shared.FrameChain`). The stream ends
        after the replay when the run's row says the run has ended. The
        live frames come from the run store's tail, one read per run for
        every viewer of this process: its stored events, its progress and
        its answer as the model writes it. Each passes the frame gate.
        """
        after = _event_cursor(req)
        if after is None:
            return error_response(
                400,
                f"The event cursor must be a sequence number from 0 to {MAX_EVENT_SEQUENCE}.",
                "invalid_request_error",
            )
        # Decided BEFORE the subscribe: the JSON polling fallback is a
        # one-shot replay read — subscribing it as a live viewer would join
        # the tail for nothing and count every ~3s poll as a join in the
        # inqtrix_stream_concurrent_viewers histogram.
        wants_json = req.query_params.get("format") == "json"
        try:
            workspace_id = workspace_id_from_request(req)
            subscription = await run_store.asubscribe(
                run_id,
                workspace_id=workspace_id,
                visible_to=visible_to,
                stream=not wants_json,
                after=after,
                limit=clamp_limit(
                    req.query_params.get("limit"),
                    default=EVENT_PAGE_LIMIT,
                    maximum=EVENT_PAGE_LIMIT,
                ),
            )
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        except RunNotFound:
            return error_response(404, "Run not found", "not_found")

        async def _full_frame_check() -> bool:
            try:
                live_visible_to = await live_user_context(
                    principal_dep, req, principal, container.permission_service
                )
                await run_store.aget(
                    run_id,
                    workspace_id=workspace_id,
                    visible_to=live_visible_to,
                )
            except (HTTPException, PrincipalChangedError, RunNotFound):
                # A sign-in as another user ends the stream as quietly as a revocation does.
                return False
            return True

        # One shared gate with the indexing and bundled twins: a decision
        # holds for a quarter of a second, and the full chain above re-runs
        # only when the user's commit-ordered authorization generation moved
        # or the bounded ceiling elapsed. Principals without a generation run
        # the full chain at each decision. A revocation thus ends a flowing
        # stream within a quarter of a second, at the first frame after it.
        _frame_gate = viewer_frame_gate(
            container.permission_service, principal, _full_frame_check
        )

        async def _authorized_frame() -> bool:
            return await _frame_gate.allowed()

        # The polling fallback returns the SAME replay through
        # ``?format=json`` as an immediate JSON page instead of a stream —
        # for clients behind SSE-buffering proxies. One event pipeline, one
        # auth path. ``next_after`` is the cursor of the next page,
        # ``has_more`` says one follows at once, and ``terminal`` (never
        # together with ``has_more``) tells the poller to stop.
        if wants_json:
            try:
                # One-shot request: a fresh gate would run the full chain
                # anyway, so the generation read would be pure added cost.
                if not await _full_frame_check():
                    return error_response(
                        404, "Run not found", "not_found"
                    )
                events = [subscription.link(event) for event in subscription.replay]
            finally:
                subscription.close()
            return {
                "object": "list",
                "data": events,
                "terminal": subscription.terminal,
                "has_more": subscription.has_more,
                "next_after": events[-1]["sequence"] if events else after,
            }

        async def _event_generator():
            try:
                for event in subscription.replay:
                    if not await _authorized_frame():
                        return
                    yield format_sse_event(subscription.link(event))
                # The run's row decides: a reconnect at or past the terminal
                # event replays nothing and still ends here at once.
                if subscription.terminal:
                    return
                # Replay/live boundary marker. Everything before this frame
                # was served from the buffer — HISTORY the client renders in
                # place; everything after arrives live and may animate. Pure
                # transport state: not persisted, carries no ``sequence`` (so
                # resume cursors ignore it), and terminal streams that end
                # right after the replay never emit it. Without the marker a
                # reload into a running run replayed its whole event history
                # one frame at a time and the UI animated every line as if it
                # were new. It names the event contract version, so a page
                # left open while the server was rolled out learns on its
                # next stream that its frames no longer fit.
                yield format_sse_event(live_marker(run_id))
                async for frame in live_frames(subscription, req, _authorized_frame, TERMINAL_EVENTS):
                    yield frame
            finally:
                subscription.close()

        return event_stream_response(_event_generator(), on_end=subscription.close)

    return router
