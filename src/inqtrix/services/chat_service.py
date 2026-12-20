"""Non-streaming chat-completion execution via the workflow registry.

The streaming path stays in :mod:`inqtrix.server.streaming` (its
generator owns the SSE lifecycle, disconnect watcher, and semaphore
hold); this service owns the request/response path. Wire payloads are
built from the algorithm's raw result dict — contract-locked by
``tests/contract/test_chat_contract.py``.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from fastapi.responses import JSONResponse

from inqtrix import aio
from inqtrix.constants import MODEL_NAME
from inqtrix.core.context import RunContext, RuntimeContext
from inqtrix.harness.contracts.budget import BudgetAccount, bind_budget_guard
from inqtrix.quota.models import QuotaDimension
from inqtrix.harness.contracts.results import RunRequest
from inqtrix.harness.contracts.errors import AgentCancelled, BudgetExhausted
from inqtrix.services.agent_context import ResolvedAgentContext
from inqtrix.services.provider_budget import chat_budget_limits, ephemeral_guard
from inqtrix.services.request_parsing import request_timeout_seconds
from inqtrix.settings import AgentSettings
from inqtrix.urls import sanitize_error

if TYPE_CHECKING:
    from concurrent.futures import Executor

    from inqtrix.auth.principal import Principal
    from inqtrix.harness.contracts.results import RunResult
    from inqtrix.harness.contracts.workflows import WorkflowDefinition, WorkflowRegistry
    from inqtrix.services.quota_service import QuotaService

log = logging.getLogger(__name__)


class ChatLanes(Protocol):
    """The lane a chat turn runs its provider call on."""

    ai: "Executor"


@dataclass(frozen=True)
class ChatWork:
    """The deadline covers execution. Usage is settled even if the caller leaves."""

    execution: asyncio.Future[RunResult]
    settled: asyncio.Task[BudgetAccount]

    async def result(self, timeout: float) -> RunResult:
        """Wait for a timely result and its booking without cancelling either."""
        done, _ = await asyncio.wait((self.execution,), timeout=timeout)
        if not done:
            raise asyncio.TimeoutError
        account = await asyncio.shield(self.settled)
        result = self.execution.result()
        result.raw["usage"] = account.measured_usage
        return result


async def start_chat_work(
    workflow: WorkflowDefinition, request: RunRequest, *, runtime: RuntimeContext, context: RunContext,
    lanes: ChatLanes, quota_service: QuotaService | None, streamed: bool, incognito: bool,
) -> ChatWork:
    """Run and account for one chat request even when its HTTP waiter times out."""
    from inqtrix.observability.otel import chat_thread_call

    limits = chat_budget_limits(
        request.mode, token_limit=runtime.settings.quota.max_tokens_per_run if runtime is not None else 0,
        settings=runtime.settings if runtime is not None else None,
    )
    guard = await ephemeral_guard(request.mode, limits)

    def run() -> RunResult:
        # The executor does not copy the request's context variables.
        with bind_budget_guard(guard, subject=context.principal):
            return workflow.runner.run_sync(request, runtime=runtime, context=context)

    execution = asyncio.get_running_loop().run_in_executor(
        lanes.ai,
        chat_thread_call(
            run, mode=request.mode, principal=context.principal, streamed=streamed, incognito=incognito,
        ),
    )

    async def settle() -> BudgetAccount:
        try:
            await asyncio.wait((execution,))
            if not execution.cancelled():
                execution.exception()  # A departed waiter cannot retrieve a late failure.
        finally:
            account = await aio.on_process_loop(guard.fold_snapshot())
            receipt = account.last_settlement
            if quota_service is not None and receipt.llm_tokens:
                await quota_service.record(context.principal, QuotaDimension.LLM_TOKENS, receipt.llm_tokens)
        return account

    task = asyncio.create_task(settle(), name="inqtrix-chat")
    # A caller that left the connection will not retrieve the task's exception.
    task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
    return ChatWork(execution, task)


class ChatService:
    """Execute non-streaming chat completions through the registry.

    Args:
        registry: The workflow registry; the resolved request mode
            selects the workflow.
        runtime: App-level runtime context handed through to the
            algorithm.
    """

    def __init__(
        self,
        *,
        registry: "WorkflowRegistry",
        runtime: RuntimeContext,
    ) -> None:
        self._registry = registry
        self._runtime = runtime

    async def complete(
        self,
        *,
        question: str,
        history: str,
        messages: list[dict[str, Any]],
        resolved: ResolvedAgentContext,
        chat_agent_settings: AgentSettings,
        semaphore: asyncio.Semaphore,
        lanes: ChatLanes,
        principal: "Principal | None" = None,
        cancel_event: "threading.Event | None" = None,
        incognito: bool = False,
        ui_language: str = "",
        quota_service: QuotaService | None = None,
    ) -> JSONResponse | dict[str, Any]:
        """Run the agent and build the OpenAI-compatible payload.

        Args:
            question: Normalized current user question.
            history: Pre-formatted conversation history block.
            messages: Raw chat messages (carried on the run request).
            resolved: Stack/override/mode resolution for this request.
            chat_agent_settings: Settings after the direct-chat
                question-length adjustment.
            lanes: Named thread lanes; the AI call runs on the lane
                sized to match *semaphore*, so an admitted request never
                waits for a thread.
            semaphore: The shared concurrency limiter; held for the
                duration of the agent execution.
            principal: Verified request identity, threaded into the
                run context for attribution.
            cancel_event: Optional client-disconnect signal (the route
                owns the watcher). The algorithm observes it at its
                checkpoints and provider probes; an aborted request
                answers 499 — visibly, though nobody receives it.
            incognito: Keep the turn's content out of every span it
                records (metadata, usage and codes only).
            quota_service: Books usage when the worker finishes, independently of the HTTP deadline.
            ui_language: Interface language of a knowledge ask, the
                answer language where the question leaves it open.

        Returns:
            The chat-completion payload dict on success, or a
            :class:`JSONResponse` carrying the historical error
            envelope on timeout/agent failure/client abort.
        """
        workflow = self._registry.workflow(resolved.mode)
        run_request = RunRequest(
            mode=resolved.mode,
            question=question,
            history=history,
            messages=messages,
            agent_overrides=resolved.agent_overrides,
            knowledge_filters=resolved.knowledge_filters,
            ui_language=ui_language,
        )
        run_context = RunContext(
            providers=resolved.providers,
            strategies=resolved.strategies,
            agent_settings=chat_agent_settings,
            principal=principal,
            cancel_token=cancel_event,
        )

        async with semaphore:
            work = await start_chat_work(
                workflow, run_request, runtime=self._runtime, context=run_context, lanes=lanes,
                quota_service=quota_service, streamed=False, incognito=incognito,
            )
            try:
                agent_result = await work.result(request_timeout_seconds(chat_agent_settings))
            except asyncio.CancelledError:
                if cancel_event is not None:
                    cancel_event.set()
                raise
            except asyncio.TimeoutError:
                if cancel_event is not None:
                    cancel_event.set()
                log.warning(
                    "Chat request timed out after %ds (mode=%s); the client gets 504.",
                    int(request_timeout_seconds(chat_agent_settings)),
                    resolved.mode,
                )
                return JSONResponse(
                    status_code=504,
                    content={"error": {
                        "message": "Chat request timed out.",
                        "type": "timeout_error",
                    }},
                )
            except BudgetExhausted as exc:
                response = JSONResponse(status_code=502, content={"error": exc.public_error()})
                response.inqtrix_usage = work.settled.result().measured_usage  # type: ignore[attr-defined]
                return response
            except AgentCancelled as exc:
                if cancel_event is None or not cancel_event.is_set():
                    # No disconnect happened — an AgentCancelled from
                    # another source must not masquerade as one.
                    log.error(
                        "Agent error (error_type=%s)",
                        type(exc).__name__,
                    )
                    return JSONResponse(
                        status_code=502,
                        content={"error": {
                            "message": f'Agent error: {sanitize_error(exc)}',
                            "type": "server_error",
                        }},
                    )
                log.warning(
                    "Chat request cancelled after client disconnect. Reported usage is retained."
                )
                return JSONResponse(
                    status_code=499,
                    content={"error": {
                        "message": "The client closed the connection.",
                        "type": "client_closed_request",
                    }},
                )
            except Exception as exc:  # noqa: BLE001 — agent failures map to 502
                log.error(
                    "Agent error (error_type=%s)",
                    type(exc).__name__,
                )
                return JSONResponse(
                    status_code=502,
                    content={"error": {
                        "message": f'Agent error: {sanitize_error(exc)}',
                        "type": "server_error",
                    }},
                )

            result = agent_result.raw
            usage = result.get("usage", {})
            prompt_tokens = usage.get("prompt_tokens", 0)
            completion_tokens = usage.get("completion_tokens", 0)
            result_state = result.get("result_state", {}) or {}
            if agent_result.cancelled:
                # Graph modes return a cancelled result (with real usage)
                # instead of raising. Nobody receives this response —
                # the 499 exists so logs and quota stay truthful.
                response = JSONResponse(
                    status_code=499,
                    content={"error": {
                        "message": "The client closed the connection.",
                        "type": "client_closed_request",
                    }},
                )
                response.inqtrix_usage = dict(usage)  # type: ignore[attr-defined]
                return response
            if agent_result.failure_code:
                # The algorithm deliberately returned usage plus a safe
                # diagnostic, not a successful completion.  Do not package it
                # as choices[0]/finish_reason=stop: that would erase the shared
                # native-run failure contract on the chat surface.
                response = JSONResponse(
                    status_code=502,
                    content={
                        "error": {
                            "message": agent_result.failure_message,
                            "type": agent_result.failure_code,
                        }
                    },
                )
                # The route needs usage for the audit row, outside the public envelope.
                response.inqtrix_usage = dict(usage)  # type: ignore[attr-defined]
                return response
            model_resolution = (
                result_state
                .get("node_model_resolutions", {})
                .get("direct_chat")
            )
            payload: dict[str, Any] = {
                "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": MODEL_NAME,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": result["answer"],
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                },
            }
            if isinstance(model_resolution, dict):
                payload["inqtrix"] = {"model_resolution": model_resolution}
            return payload
