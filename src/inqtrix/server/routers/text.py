"""Text-improvement endpoint (``/v1/text/improvements``).

One LLM call per request, no agent run. Body moved verbatim from the
monolithic route factory.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from inqtrix import aio
from inqtrix.auth.principal import Principal
from inqtrix.harness.contracts.budget import BudgetPurpose
from inqtrix.observability.context import bind_feature, bind_usage_subject, clear_usage_subject, reset_feature
from inqtrix.providers.gateway import ModelGateway
from inqtrix.quota.models import QuotaDimension
from inqtrix.server.routers import (
    quota_admission,
    quota_record,
    stack_error_response,
)
from inqtrix.server.text_improvements import (
    TextImprovementError,
    build_text_improvement_prompt,
    parse_text_improvement_payload,
    parse_text_improvement_response,
)
from inqtrix.services.agent_context import StackResolutionError
from inqtrix.services.provider_budget import standalone_budget
from inqtrix.services.request_parsing import (
    error_response,
    read_json_object,
    text_wait_seconds,
    workspace_id_from_request,
)
from inqtrix.urls import sanitize_error

if TYPE_CHECKING:
    from inqtrix.server.container import AppContainer

log = logging.getLogger(__name__)


def build_router(container: "AppContainer") -> APIRouter:
    """Bind the text-improvement route against the container."""
    router = APIRouter()
    resolver = container.resolver
    quota_service = container.quota_service

    @router.post("/v1/text/improvements")
    async def improve_text(
        req: Request,
        principal: Principal = Depends(container.principal_dependency),
    ):
        """Improve one browser text field without creating an agent run."""
        body, error = await read_json_object(req)
        if error is not None:
            return error

        try:
            workspace_id_from_request(req, body)
            resolved = resolver.resolve(body)
            improvement_request = parse_text_improvement_payload(
                body,
                max_text_chars=resolved.agent_settings.max_question_length,
            )
        except ValueError as exc:
            return error_response(400, str(exc), "invalid_request_error")
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        except StackResolutionError as exc:
            return stack_error_response(exc)

        denied = await quota_admission(
            quota_service, principal, QuotaDimension.LLM_TOKENS
        )
        if denied is not None:
            return denied

        sem = container.semaphore_factory()
        if sem.locked():
            return error_response(
                429,
                "Too many concurrent requests. Please wait.",
                "rate_limit_error",
            )

        prompt = build_text_improvement_prompt(improvement_request)
        gateway = ModelGateway(resolved.providers.llm, timeout_seconds=resolved.agent_settings.claim_extract_timeout)

        async def improve():
            feature = bind_feature("editor")
            bind_usage_subject(principal.tenant_id, principal.user_id)
            try:
                with await standalone_budget(principal, BudgetPurpose.ANSWER):
                    return await gateway.complete_text("editor_assist", prompt, max_output_tokens=2500, text_only=True)
            finally:
                clear_usage_subject()
                reset_feature(feature)

        async with sem:
            try:
                response = await asyncio.wait_for(
                    aio.on_process_loop(improve()), timeout=text_wait_seconds(resolved.agent_settings),
                )
                result = parse_text_improvement_response(response.content)
            except asyncio.TimeoutError:
                log.warning(
                    "Text improvement timed out (consider increasing "
                    "CLAIM_EXTRACT_TIMEOUT/MAX_TOTAL_SECONDS).",
                )
                return error_response(
                    504,
                    "Text improvement timed out",
                    "timeout_error",
                )
            except TextImprovementError as exc:
                log.warning(
                    "Text improvement could not be parsed (error_type=%s).",
                    type(exc).__name__,
                )
                return error_response(502, str(exc), "server_error")
            except Exception as exc:  # noqa: BLE001 — provider failures map to 502
                log.error(
                    "Text improvement error (error_type=%s)",
                    type(exc).__name__,
                )
                return error_response(
                    502,
                    f'Text improvement error: {sanitize_error(exc)}',
                    "server_error",
                )

        await quota_record(
            quota_service,
            principal,
            QuotaDimension.LLM_TOKENS,
            response.prompt_tokens + response.completion_tokens,
        )
        return result.to_payload()

    return router
