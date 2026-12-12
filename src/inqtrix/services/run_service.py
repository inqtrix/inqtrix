"""Native run submission through the workflow registry.

Owns the run work-callable behind the ``POST /v1/runs`` route: it
dispatches the resolved mode through
the registry, translates the algorithm result into the export payload,
and drives the run-handle lifecycle (events, answer deltas, snapshot,
completion). Read-side operations stay on the
:class:`~inqtrix.runs.memory_store.RunStore` and are called directly by the
runs router — the store already is the in-memory repository.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable
from functools import partial
from typing import TYPE_CHECKING, Any, Callable

from inqtrix import aio
from inqtrix.core.context import RunContext, RuntimeContext
from inqtrix.harness.contracts.segments import (
    FINALIZE_TIMEOUT_SECONDS,
    BodyStop,
    SegmentBinding,
    SegmentClosing,
)
from inqtrix.harness.contracts.results import (
    CanvasContext,
    RunRequest,
    SourcePolicy,
    WorkHandover,
)
from inqtrix.harness.contracts.evidence import WebRecency
from inqtrix.exceptions import AgentCancelled, AgentTokenBudgetExceeded
from inqtrix.execution_authority import guard_provider_context
from inqtrix.services.execution_context import SegmentAuthority, segment_binding
from inqtrix.execution_failures import (
    RunExecutionFailure,
    classify_execution_failure,
    terminate_native_run,
)
from inqtrix.quota.models import QuotaDimension, QuotaSubject, consumed_tokens
from inqtrix.result import ResearchResult, reported_usage
from inqtrix.services.agent_answer_publisher import AgentAnswerPublisher
from inqtrix.services.agent_context import ResolvedAgentContext
from inqtrix.state import build_run_snapshot
from inqtrix.harness.contracts.events import RUN_TRACE_EVENT

if TYPE_CHECKING:
    from inqtrix.agents.control_ports import AgentControlStore
    from inqtrix.auth.principal import Principal
    from inqtrix.harness.contracts.workflows import WorkflowDefinition
    from inqtrix.harness.contracts.workflows import WorkflowRegistry
    from inqtrix.runs.memory_store import RunStore
    from inqtrix.runs.records import RunHandle
    from inqtrix.services.execution_dependency_authority import (
        ExecutionDependencyAuthorizer,
    )
    from inqtrix.services.quota_service import QuotaService

log = logging.getLogger(__name__)


async def execute_run_request(
    handle: "RunHandle",
    *,
    workflow: "WorkflowDefinition",
    run_request: RunRequest,
    resolved: ResolvedAgentContext,
    runtime: RuntimeContext,
    principal: "Principal | None",
    quota_service: "QuotaService | None" = None,
    quota_subject: "QuotaSubject | None" = None,
    token_budget: int | None = None,
    workspace_id: str | None = None,
    authority_check: Callable[[], None] | None = None,
    answer_publisher: AgentAnswerPublisher | None = None,
    trace_root: bool = True,
    segment: SegmentBinding | None = None,
) -> None:
    """Execute one resolved run request against its algorithm.

    The single execution body shared by the run stores' in-process dispatch
    and the queue worker, awaited on the process loop: dispatches the algorithm, honours cancellation
    observed at graph node boundaries, shapes the export payload, and
    drives the handle lifecycle (answer deltas, snapshot, completion).
    From the body on, the frame writes every end itself, a failure
    included, books the segment's usage and then runs what the body left
    for the segment's end (:class:`SegmentClosing`). A failure before the
    body propagates to the caller, which writes it.

    Args:
        handle: Store-backed run handle (events, complete, cancel).
        algorithm: The registry entry for the request's mode.
        run_request: The validated run request to execute.
        resolved: Stack/override/mode resolution for this request.
        runtime: App-level runtime context.
        principal: Submitting identity; ``None`` in worker processes,
            which carry the explicit quota account in *quota_subject*
            instead.
        quota_service: Optional usage meter. When wired (quotas on), the
            run's real LLM-token consumption is booked AFTER execution
            (non-fatal — a recording
            failure never loses the run), and the per-run token budget
            aborts a runaway run at a node boundary. ``None`` for
            unmetered deployments — byte-identical to the historical
            path.
        quota_subject: Explicit quota account for the worker path,
            reconstructed from the run row's persisted effective-actor UUID
            and tenant. When ``None`` (the in-process path), the account is
            derived from *principal*. This makes token accounting fire
            regardless of which process executes the run.
        workspace_id: Persisted project namespace of the native run. Agent
            algorithms pass it unchanged to delegated children; it is not an
            authorization decision.
        answer_publisher: Shared durable publisher for native Agent Desk
            modes.  Those modes fail loudly when it is absent; other modes
            retain the event-only answer lifecycle.
        segment: The segment the dispatch started, with its awaited authority
            probe; ``None`` where no run store dispatched the execution, which
            then carries no *authority_check*.
    """
    mode = str(getattr(run_request, "mode", "") or "") or "-"
    log.info("Run %s segment started (mode=%s).", handle.run_id, mode)
    started = time.monotonic()
    ended = "status=failed"
    try:
        ended = await _execute_run_segment(
            handle,
            workflow=workflow,
            run_request=run_request,
            resolved=resolved,
            runtime=runtime,
            principal=principal,
            quota_service=quota_service,
            quota_subject=quota_subject,
            token_budget=token_budget,
            workspace_id=workspace_id,
            authority_check=authority_check,
            answer_publisher=answer_publisher,
            trace_root=trace_root,
            segment=segment,
        )
    except BaseException as exc:
        code = classify_execution_failure(exc)
        ended = (
            "status=cancelled"
            if code == "client_requested_cancel"
            else f"status=failed, failure_code={code}, error_type={type(exc).__name__}"
        )
        raise
    finally:
        log.info(
            "Run %s segment ended (%s, mode=%s, seconds=%.1f).",
            handle.run_id,
            ended,
            mode,
            time.monotonic() - started,
        )


async def _execute_run_segment(
    handle: "RunHandle",
    *,
    workflow: "WorkflowDefinition",
    run_request: RunRequest,
    resolved: ResolvedAgentContext,
    runtime: RuntimeContext,
    principal: "Principal | None",
    quota_service: "QuotaService | None" = None,
    quota_subject: "QuotaSubject | None" = None,
    token_budget: int | None = None,
    workspace_id: str | None = None,
    authority_check: Callable[[], None] | None = None,
    answer_publisher: AgentAnswerPublisher | None = None,
    trace_root: bool = True,
    segment: SegmentBinding | None = None,
) -> str:
    """The body of :func:`execute_run_request`.

    Returns how the segment ended, for its end line; an exception before
    the body leaves the classification to the caller.
    """
    t0 = time.monotonic()

    # Enrich the run root span (opened by the execution boundary —
    # worker _execute or in-process _run_worker) with the Langfuse trace
    # fields: explicit langfuse.* keys are REQUIRED because this span is
    # a child of the submitter's context, and Langfuse takes trace-level
    # fields only from the root span or these keys.
    from inqtrix.auth.log_redaction import stable_pseudonym
    from inqtrix.observability import semconv
    from inqtrix.observability.otel import (
        current_trace_id_hex,
        enrich_current_span,
        record_current_span_content,
    )

    subject_user_id = (
        getattr(principal, "user_id", None)
        or getattr(quota_subject, "user_id", None)
    )
    # getattr throughout: telemetry must never impose fields on the
    # request/handle doubles embedded callers and tests pass in.
    run_mode = str(getattr(run_request, "mode", "") or "")
    trace_metadata: dict[str, Any] = {}
    if trace_root:
        # Filterable trace metadata: Langfuse promotes ONLY the
        # ``langfuse.trace.metadata.*`` keys to top-level trace metadata,
        # so the run shape (mode, depth, tier, profile) is queryable
        # across runs without opening each trace. Child runs share the
        # parent's trace and must not overwrite its shape.
        trace_metadata = {
            semconv.trace_metadata_key("mode"): run_mode,
            semconv.trace_metadata_key("depth"): str(
                getattr(resolved.agent_settings, "depth", "") or ""
            ),
            semconv.trace_metadata_key("tier"): str(
                getattr(resolved.agent_settings, "agent_tier", "") or ""
            ),
            semconv.trace_metadata_key("profile"): str(
                getattr(resolved.agent_settings, "report_profile", "") or ""
            ),
            semconv.trace_metadata_key("stack"): (
                getattr(resolved, "stack_name", "") or ""
            ),
        }
    # Metrics feature label + ledger subject for every provider call
    # inside this segment (token counters per product feature; raw
    # booking identity for llm_usage rows). Both end with the segment,
    # which runs in a context of its own.
    from inqtrix.observability.context import (
        bind_feature,
        bind_usage_subject,
    )

    bind_feature(run_mode)
    bind_usage_subject(
        getattr(principal, "tenant_id", None)
        or getattr(quota_subject, "tenant_id", None),
        subject_user_id,
        workspace_id,
    )
    enrich_current_span(
        {
            # Only the run the user started names the trace its children share.
            **({semconv.LANGFUSE_TRACE_NAME: f"run:{run_mode}"} if trace_root else {}),
            semconv.LANGFUSE_USER_ID: (
                stable_pseudonym("usr", subject_user_id)
                if subject_user_id is not None
                else ""
            ),
            semconv.LANGFUSE_SESSION_ID: (
                getattr(run_request, "session_id", "") or ""
            ),
            semconv.INQTRIX_WORKSPACE: workspace_id or "",
            semconv.INQTRIX_MODE: run_mode,
            semconv.INQTRIX_STACK: getattr(resolved, "stack_name", "") or "",
            # A role child shares its parent's trace; its span names the role.
            **(
                {semconv.INQTRIX_WORK_PROFILE: work_profile}
                if (work_profile := str(getattr(run_request, "work_profile", "") or ""))
                else {}
            ),
            **_requirement_span_attributes(run_request),
            **trace_metadata,
        }
    )
    # The question, a child's assignment: the segment's input and, for the run the
    # user started, the trace's. Content, so only under the content policy.
    question = str(getattr(run_request, "question", "") or "")
    record_current_span_content(
        {
            semconv.LANGFUSE_OBSERVATION_INPUT: question,
            **({semconv.LANGFUSE_TRACE_INPUT: question} if trace_root else {}),
        }
    )
    # Persist the trace id as a durable run event so the admin surface
    # and the trace-export API can find the trace WITHOUT a lookup —
    # emitted once per execution segment (retries overwrite by recency).
    trace_id_hex = current_trace_id_hex()
    emit_event = getattr(handle, "aemit", None)
    if trace_id_hex is not None and callable(emit_event):
        await emit_event(RUN_TRACE_EVENT, {"trace_id": trace_id_hex})

    providers = resolved.providers
    if authority_check is not None:
        await _check_authority(segment)
        providers = guard_provider_context(
            providers,
            authority_check,
            acheck=segment.authority if segment is not None else None,
        )

    run_context = RunContext(
        providers=providers,
        strategies=resolved.strategies,
        agent_settings=resolved.agent_settings,
        principal=principal,
        run_id=handle.run_id,
        workspace_id=workspace_id,
        cancel_token=handle.cancel_event,
        event_sink=handle.emit,
        aevent_sink=handle.aemit,
        # Opt-in hard per-run token cap (0 = off). Independent of the
        # monthly token quota: it bounds a single run, the quota blocks
        # the next one. The optional narrowing comes only from trusted
        # server callers; a budget stored in an agent child's replay body
        # is never input (the worker drops it).
        token_budget=_effective_budget(
            runtime.settings.quota.max_tokens_per_run, token_budget
        ),
        park=handle.wait,
        authority_check=authority_check,
        segment=segment,
        # Children inherit the parent's provider stack through the
        # resolver — same inheritance rule as workspace_id.
        stack_name=getattr(resolved, "stack_name", "") or "",
        child_workflows=workflow.child_workflows,
    )
    closing = segment.closing if segment is not None else SegmentClosing()
    stop = segment.stop if segment is not None else BodyStop()

    async def book(reported: Any) -> None:
        # The body fills the usage slot while it runs: read it at the end.
        await _book_segment_usage(
            handle.run_id, quota_service, quota_subject, principal, closing.usage, reported
        )

    # The body runs as a task of its own: a stop of the run cancels the body, never this frame.
    # While the body waits on the transition lane, the stop reaches it only through the signal.
    body = asyncio.get_running_loop().create_task(
        workflow.runner.run(run_request, runtime=runtime, context=run_context),
        name=f"inqtrix-run-body-{handle.run_id}",
        context=aio.with_lane_entry(stop.on_legacy_lane),
    )
    stop.bind(body)
    unwatch = handle.cancel_event.watch(stop)
    try:
        try:
            agent_result = await body
        finally:
            unwatch()
    except asyncio.CancelledError:
        # Only the stop this frame made ends the run here; any other cancel leaves the
        # segment as it is (a shutdown keeps the checkpoint for the redelivery), but what
        # the segment spent still counts: a redelivered segment books only its own spend.
        current = asyncio.current_task()
        if not stop.requested or (current is not None and current.cancelling()):
            await _book_despite_cancel(book)
            raise
        ended = await _end_stopped(handle, closing, book, budget=False)
    except AgentCancelled as exc:
        # A stop the body saw itself: on the transition lane, or at a model boundary.
        ended = await _end_stopped(handle, closing, book, budget=isinstance(exc, AgentTokenBudgetExceeded))
    except Exception as exc:  # noqa: BLE001 — the frame writes every end of the body
        await book(None)
        ended = await _end_failed(handle, exc)
    else:
        await book(agent_result.raw.get("usage"))
        try:
            ended = await _end_returned(
                handle,
                agent_result,
                workflow=workflow,
                run_request=run_request,
                resolved=resolved,
                authority_check=authority_check,
                segment=segment,
                answer_publisher=answer_publisher,
                trace_root=trace_root,
                started=t0,
            )
        except Exception as exc:  # noqa: BLE001 — the frame writes every end of the body
            ended = await _end_failed(handle, exc)
    if closing.close_thread is not None and not handle.parked and handle.terminal_landed:
        await _close_after_terminal(handle.run_id, closing.close_thread)
    return ended


async def _end_stopped(
    handle: "RunHandle",
    closing: SegmentClosing,
    book: Callable[[Any], Awaitable[None]],
    *,
    budget: bool,
) -> str:
    """The run was stopped: its open calls end, its spend counts, its record goes out, then its end.

    A token budget stops the run as failed, every other stop cancels it. The record comes
    before the terminal write: the run's event log ends with its terminal event.
    """
    from inqtrix.observability import semconv
    from inqtrix.observability.otel import enrich_current_span, mark_current_span_error

    final = "failed" if budget else "cancelled"
    if closing.open_calls is not None:
        await _closing_step(handle.run_id, "open_calls", closing.open_calls)
    await book(None)
    if closing.outcome_record is not None:
        await _closing_step(handle.run_id, "outcome", partial(closing.outcome_record, final))
    if budget:
        await handle.fail(
            "The run reached the server-side token budget.",
            error_type="token_budget_exceeded",
        )
        mark_current_span_error("token_budget_exceeded")
        enrich_current_span({semconv.INQTRIX_OUTCOME: semconv.OUTCOME_FAILED})
        return "status=failed, failure_code=token_budget_exceeded"
    await handle.cancel("client_requested_cancel")
    enrich_current_span({semconv.INQTRIX_OUTCOME: semconv.OUTCOME_CANCELLED})
    return "status=cancelled"


async def _closing_step(run_id: str, name: str, step: Callable[[], Awaitable[None]]) -> None:
    """One step of a segment's end, in a span of its own; a failure is named and the next step runs."""
    from inqtrix.observability.otel import operation_span

    try:
        with operation_span(f"inqtrix.run.{name}"):
            await step()
    except Exception:  # noqa: BLE001 — a closing step never stops the next one
        log.warning("Run %s: closing step %s failed.", run_id, name, exc_info=True)


async def _end_returned(
    handle: "RunHandle",
    agent_result: Any,
    *,
    workflow: "WorkflowDefinition",
    run_request: RunRequest,
    resolved: ResolvedAgentContext,
    authority_check: Callable[[], None] | None,
    segment: SegmentBinding | None,
    answer_publisher: AgentAnswerPublisher | None,
    trace_root: bool,
    started: float,
) -> str:
    """The end of a body that returned: park, cancel, failure or the published answer and its completion."""
    from inqtrix.observability import semconv
    from inqtrix.observability.otel import (
        enrich_current_span,
        mark_current_span_error,
        operation_span,
        record_current_span_content,
    )

    result = agent_result.raw
    result_state = result.get("result_state", {}) or {}
    # The LLM tokens (plus folded search-agent tokens) go to trace
    # metadata: Langfuse skips usage on ``invoke_agent`` spans, so the
    # standard usage keys would be dropped silently here. The per-call
    # generations still carry their own usage; the trace total in the UI
    # is their sum. Only the trace root writes it — a child run's total
    # is not the trace total.
    #
    # WHICH number it is, is the point of ``usage_scope``. ``usage`` is
    # this SEGMENT's delta, because the quota books it after every
    # segment and re-booking a cumulative total would double-count. A
    # run that parked — every deep run does, roles park their parent —
    # therefore has several of them, and the last one is not the run.
    # The engines that keep a cumulative count publish it as
    # ``usage_total``; where it exists the metadata names the run, and
    # where it does not the metadata says it names a segment instead of
    # calling a part a whole.
    run_usage, usage_scope = reported_usage(result, result_state)
    enrich_current_span(
        {
            **(
                {
                    semconv.trace_metadata_key("usage_prompt_tokens"): int(
                        run_usage.get("prompt_tokens", 0) or 0
                    ),
                    semconv.trace_metadata_key("usage_completion_tokens"): int(
                        run_usage.get("completion_tokens", 0) or 0
                    ),
                    semconv.trace_metadata_key("usage_scope"): usage_scope,
                }
                if trace_root
                else {}
            ),
            semconv.INQTRIX_OUTCOME: (
                semconv.OUTCOME_CANCELLED
                if (
                    agent_result.cancelled
                    or handle.cancel_event.is_set()
                )
                else (
                    semconv.OUTCOME_PARKED
                    if handle.parked
                    else semconv.OUTCOME_COMPLETED
                )
            ),
        }
    )
    if handle.parked:
        # The algorithm parked the run (agent interrupt): the segment is
        # over, the store retained the closure/payload for the resume —
        # completing or cancelling here would destroy the wait.
        enrich_current_span({semconv.INQTRIX_WAITING_FOR: handle.waiting_for})
        return "status=parked"
    if handle.cancel_event.is_set():
        await handle.cancel("client_requested_cancel")
        return "status=cancelled"
    if agent_result.cancelled:
        if agent_result.cancel_reason == "token_budget_exceeded":
            await handle.fail(
                "The run reached the server-side token budget.",
                error_type="token_budget_exceeded",
            )
            mark_current_span_error("token_budget_exceeded")
            enrich_current_span({semconv.INQTRIX_OUTCOME: semconv.OUTCOME_FAILED})
            return "status=failed, failure_code=token_budget_exceeded"
        await handle.cancel(
            agent_result.cancel_reason or "client_requested_cancel"
        )
        return "status=cancelled"

    if agent_result.failure_code:
        raise RunExecutionFailure(agent_result.failure_code, agent_result.failure_message)

    research_result = ResearchResult.from_raw(
        result,
        source_tiering=getattr(resolved.strategies, "source_tiering", None),
    )
    segment_elapsed = round(time.monotonic() - started, 2)
    total_elapsed_reader = getattr(handle, "total_elapsed_seconds", None)
    total_elapsed = (
        round(float(await total_elapsed_reader()), 2)
        if callable(total_elapsed_reader)
        else segment_elapsed
    )
    # The durable store starts the timer before dispatch and never resets it
    # on resume. It therefore includes queued-visible execution and explicit
    # waiting segments. The monotonic segment value remains a lower bound for
    # custom non-store handles used by embedded callers and tests.
    research_result.metrics.elapsed_seconds = max(segment_elapsed, total_elapsed)
    answer = research_result.answer
    payload = research_result.to_export_payload()
    # The wire ``usage`` is the run total wherever the engine keeps one;
    # the segment delta stays the quota's own channel (booked exactly
    # once per segment above). Same resolution as the trace metadata, so
    # the two surfaces cannot report different numbers.
    usage, scope = reported_usage(result, result.get("result_state") or {})
    payload["usage"] = {
        "prompt_tokens": usage.get("prompt_tokens", 0),
        "completion_tokens": usage.get("completion_tokens", 0),
        "total_tokens": (
            usage.get("prompt_tokens", 0)
            + usage.get("completion_tokens", 0)
        ),
        # The scope travels with the number on THIS surface too. The
        # trace carried it and the wire did not, although the wire is the
        # one a person exports into a Markdown file and reads later - the
        # surface where "is this the run or one segment" can no longer be
        # asked of anyone.
        "scope": scope,
    }
    if authority_check is not None:
        await _check_authority(segment)
    mode = str(getattr(run_request, "mode", "") or "")
    if not workflow.research_metrics:
        _prune_uncollected_agent_metrics(payload)
    if getattr(run_request, "work_profile", ""):
        # An internal role run: its outcome is the typed work result in the
        # payload. It has no answer to publish and none to stream — a role
        # that reached a user surface would be a second, unreviewed voice.
        pass
    elif mode == "agent_kernel":
        if answer_publisher is None:
            raise RunExecutionFailure(
                "answer_publication_unavailable",
                "Persistent agent answer publication is unavailable.",
            )
        exported_references = payload.get("references", [])
        if not isinstance(exported_references, list):
            raise RunExecutionFailure(
                "answer_publication_invalid_references",
                "The exported answer references cannot be serialized.",
            )
        # The end of a run gets spans of its own: publishing the answer and
        # storing the result were seconds under the bare run span.
        with operation_span(
            "inqtrix.answer.publish",
            {semconv.INQTRIX_ANSWER_BYTES: len((answer or "").encode("utf-8"))},
        ):
            await answer_publisher.publish(
                handle,
                answer,
                references=exported_references,
                question=run_request.question,
                ui_language=run_request.ui_language,
            )
    else:
        with operation_span(
            "inqtrix.answer.publish",
            {semconv.INQTRIX_ANSWER_BYTES: len((answer or "").encode("utf-8"))},
        ):
            await handle.emit_answer(answer)
    if authority_check is not None:
        await _check_authority(segment)
    with operation_span("inqtrix.run.complete"):
        await handle.complete(
            payload,
            # The run completed: its last snapshot says so, whatever its engine kept in its state.
            snapshot=build_run_snapshot(
                {**result_state, "done": True},
                current_node=workflow.terminal_node,
                last_message="completed",
            ),
        )
    # The answer the segment published: its output and, for the run the user started,
    # the trace's. Content, so only under the content policy.
    record_current_span_content(
        {
            semconv.LANGFUSE_OBSERVATION_OUTPUT: answer,
            **({semconv.LANGFUSE_TRACE_OUTPUT: answer} if trace_root else {}),
        }
    )
    from inqtrix.observability.trace_scores import record_run_scores

    if getattr(handle, "terminal_landed", True):
        record_run_scores(mode, result_state, trace_root=trace_root)
    return "status=completed"


async def _book_despite_cancel(book: Callable[[Any], Awaitable[None]]) -> None:
    """Book the segment's usage while its frame is being cancelled (a shutdown).

    Shielded, so a second cancel cannot cut the write short; such a cancel still ends the frame at
    once, and the frame re-raises the first one right after the booking.
    """
    try:
        await asyncio.shield(book(None))
    except Exception:  # noqa: BLE001 — the booking step logs its own failure; the cancel goes on
        log.warning("Usage of a segment cancelled by a shutdown could not be booked.", exc_info=True)


async def _book_segment_usage(
    run_id: str,
    quota_service: "QuotaService | None",
    quota_subject: "QuotaSubject | None",
    principal: "Principal | None",
    usage: Any,
    reported: Any,
) -> None:
    """Closing step ``quota``: what the segment spent counts, however it ended.

    A parked, cancelled or failed segment spent what it spent, and that spend blocks
    the next submission. The body's live count comes first; without one, the usage
    its result reports. A body that raised without a live count books nothing.
    """
    if quota_service is None:
        return

    async def record() -> None:
        spent = usage() if usage is not None else reported
        if spent is None:
            return
        account = (
            quota_subject if quota_subject is not None else quota_service.subject_for(principal)
        )
        await quota_service.record_subject(
            account, QuotaDimension.LLM_TOKENS, consumed_tokens(spent)
        )

    await _closing_step(run_id, "quota", record)


async def _end_failed(handle: "RunHandle", exc: Exception) -> str:
    """The body, or the end after it, raised: the frame writes the run's end itself.

    A stop that reached the end after the body returned (the answer's publication) and a
    changed contract cancel the run; neither is a failure, and neither is logged as one.
    """
    code = await terminate_native_run(handle, exc)
    if code in ("client_requested_cancel", "workflow_contract_changed"):
        return f"status=cancelled, error_type={type(exc).__name__}"
    log.error("Run %s failed.", handle.run_id, exc_info=exc)
    return f"status=failed, failure_code={code}, error_type={type(exc).__name__}"


#: The rest of ended segments that outlived the frame's wait; drained at shutdown.
_SEGMENT_REST: set[asyncio.Task[None]] = set()


async def _close_after_terminal(run_id: str, close_thread: Callable[[], Awaitable[None]]) -> None:
    """Closing step ``close_thread``, after the run's terminal write has landed.

    It runs as a task of its own: the frame waits for it up to
    ``FINALIZE_TIMEOUT_SECONDS``, then lets it go on, and the shutdown waits for it. The
    run has ended; where closing fails, its thread stays until removal.
    """
    task = asyncio.get_running_loop().create_task(
        _closing_step(run_id, "close_thread", close_thread), name=f"inqtrix-segment-rest-{run_id}"
    )
    _SEGMENT_REST.add(task)
    task.add_done_callback(_SEGMENT_REST.discard)
    done, _pending = await asyncio.wait({task}, timeout=FINALIZE_TIMEOUT_SECONDS)
    if not done:
        log.warning(
            "Run %s: closing step close_thread still runs after %.0f s; it goes on in the background.",
            run_id,
            FINALIZE_TIMEOUT_SECONDS,
        )


async def drain_segment_rest() -> None:
    """Wait until the rest of every ended segment on this loop has run."""
    loop = asyncio.get_running_loop()
    while pending := {task for task in _SEGMENT_REST if task.get_loop() is loop}:
        await asyncio.wait(pending)


async def _check_authority(segment: SegmentBinding | None) -> None:
    """One safepoint of the segment: the awaited probe of the segment its dispatch started."""
    if segment is None:
        raise RuntimeError("An authority check needs the segment its dispatch started.")
    await segment.authority()


#: Research metrics an AGENT run genuinely produces. Everything else in
#: ``ResearchMetrics`` is computed by the research-desk graph, which an
#: agent run never executes.
_AGENT_REAL_METRIC_KEYS = frozenset(
    {"elapsed_seconds", "prompt_tokens", "completion_tokens"}
)


def _prune_uncollected_agent_metrics(payload: dict[str, Any]) -> None:
    """Drop research metrics an agent run never measured.

    Agent results ride the shared research serialization, so without
    this every research counter would reach the wire as a hard zero: a
    run with sixteen knowledge searches and seven citations would report
    ``total_queries: 0`` and ``total_citations: 0``. Zeros are a claim,
    not an absence — omitting the keys says "not measured here", which
    is the truth. What an agent run does measure (wall clock, tokens)
    stays.
    """
    metrics = payload.get("metrics")
    if not isinstance(metrics, dict):
        return
    payload["metrics"] = {
        key: value
        for key, value in metrics.items()
        if key in _AGENT_REAL_METRIC_KEYS
    }


def _requirement_span_attributes(run_request: Any) -> dict[str, Any]:
    """The run span's record of its submit-time result requirement.

    Template ids and the revisions the run is frozen under, in attachment
    order, and the composed size — never a label or any text, which are
    user content. Empty when the run carries no requirement; read through
    ``getattr`` like every field here, because telemetry must not impose
    fields on request doubles.
    """
    from inqtrix.observability import semconv

    composed = str(getattr(run_request, "report_requirement", "") or "")
    if not composed:
        return {}
    rules = tuple(getattr(run_request, "report_rules", ()) or ())
    attributes: dict[str, Any] = {
        semconv.INQTRIX_REQUIREMENT_COMPOSED_CHARS: len(composed),
    }
    if rules:
        attributes[semconv.INQTRIX_REQUIREMENT_RULE_TEMPLATE_IDS] = [
            str(part["template_id"]) for part in rules
        ]
        attributes[semconv.INQTRIX_REQUIREMENT_RULE_REVISIONS] = [
            int(part["revision"]) for part in rules
        ]
    return attributes


def _effective_budget(run_cap: int, override: int | None) -> int:
    """The tighter of the deployment cap and a caller override."""
    if not override or override <= 0:
        return run_cap
    if not run_cap or run_cap <= 0:
        return override
    return min(run_cap, override)


class RunService:
    """Submit native runs that execute via the workflow registry.

    Args:
        registry: The workflow registry; the resolved request mode
            selects the workflow the run worker executes.
        runtime: App-level runtime context handed through to the
            algorithm.
        run_store: The in-memory run registry/queue that owns
            dispatch, events, and retention.
        dependency_authorizer: Safepoint checker for the segment actor
            and every dependency pinned into the request. Required for a
            scoped actor — execution fails closed without it. It owns the
            actor directory, so the run thread never reaches the HTTP
            loop's pooled identity engine.
        answer_artifact_store: Authoritative agent-control store used by the
            shared answer publisher. Native Agent Desk modes fail loudly when
            this dependency is absent.
    """

    def __init__(
        self,
        *,
        registry: "WorkflowRegistry",
        runtime: RuntimeContext,
        run_store: "RunStore",
        quota_service: "QuotaService | None" = None,
        dependency_authorizer: "ExecutionDependencyAuthorizer | None" = None,
        answer_artifact_store: "AgentControlStore | None" = None,
    ) -> None:
        self._registry = registry
        self._runtime = runtime
        self._run_store = run_store
        self._quota_service = quota_service
        self._dependency_authorizer = dependency_authorizer
        self._answer_publisher = (
            AgentAnswerPublisher(answer_artifact_store)
            if answer_artifact_store is not None
            else None
        )

    @property
    def dependency_authorizer(self) -> "ExecutionDependencyAuthorizer | None":
        """Shared pinned-dependency checker for API and queue workers."""
        return self._dependency_authorizer

    @property
    def run_store(self) -> "RunStore":
        """The underlying run store (read-side surface for the router)."""
        return self._run_store

    @property
    def answer_publisher(self) -> AgentAnswerPublisher | None:
        """Shared native Agent Desk answer publisher, when configured."""
        return self._answer_publisher

    def _submission(
        self,
        *,
        question: str,
        history: str,
        messages: list[dict[str, Any]],
        resolved: ResolvedAgentContext,
        workspace_id: str | None,
        principal: "Principal | None" = None,
        kind: str = "standard",
        parent_run_id: str | None = None,
        root_run_id: str | None = None,
        session_id: str | None = None,
        autonomy: str = "",
        document_id: str = "",
        response_form: str = "",
        token_budget: int | None = None,
        origin_key: str = "",
        skill_ids: list[str] | None = None,
        skill_revisions: dict[str, int] | None = None,
        tool_directives: list[str] | None = None,
        source_policy: dict[str, str] | SourcePolicy | None = None,
        web_recency: WebRecency | None = None,
        canvas_context: "CanvasContext | None" = None,
        report_requirement: str = "",
        report_rules: list[dict[str, Any]] | None = None,
        attached_reports: list[dict[str, Any]] | None = None,
        parent_task_id: str = "",
        parent_task_attempt: int = 0,
        work_profile: str = "",
        handover: WorkHandover | None = None,
        incognito: bool = False,
        ui_language: str = "",
        time_zone: str = "",
    ) -> dict[str, Any]:
        """Everything the run store needs to queue one native run.

        Args:
            question: Normalized research question.
            history: Pre-formatted conversation history block.
            messages: Raw chat messages (carried on the run request).
            resolved: Stack/override/mode resolution for this request.
            workspace_id: Client-side UI namespace (NOT an
                authorization input).
            principal: Verified request identity, threaded into the
                run context for attribution.
            kind: Role in an agent tree (``standard`` — the default,
                emits no extra summary keys — or ``agent`` /
                ``agent_child``).
            parent_run_id: Direct parent for ``agent_child`` runs; the
                parent's cancel cascades over this link.
            root_run_id: Tree root (equals ``parent_run_id`` for depth-1
                trees); lets deep descendants resolve their root run
                without walking parents.
            session_id: Saved Agent or Knowledge session grouping the run.
            autonomy: Agent permission mode, carried on the run request
                and the worker replay payload; empty for non-agent modes.
            document_id: Target editor document of an agent run's patch
                proposal (``propose_editor_patch``); empty when the run has
                no edit target. Carried like ``autonomy``.
            response_form: Agent output-form choice (``chat``/``canvas``);
                empty leaves the form to the run's Stufe and the model.
                Carried like ``autonomy``.
            token_budget: Optional trusted per-run LLM-token ceiling that
                narrows the deployment cap. The kernel submits its children
                without one, and the worker ignores a budget stored in an
                agent child's replay body (with a WARNING and an activity
                row).
            origin_key: Idempotency key of the submitting kernel tool call.
                Persisted in the replay body and exposed on child summaries
                so checkpoint re-execution finds the already-submitted run.
                Empty for every other caller.
            skill_ids: Router-admitted skill ids; visibility
                and count cap already enforced; carried on the request
                and the worker replay payload.
            skill_revisions: Admission-time integer revision for each
                attached skill; runtime loading fails closed on drift.
            tool_directives: Whitelisted composer tool hints,
                carried like ``skill_ids``.
            source_policy: Availability of web and project-knowledge tools.
                ``None`` preserves the historical both-available surface.
                The normalized policy is persisted for worker replay and
                inherited by agent children.
            web_recency: Provider-neutral recency filter for delegated web
                research. ``None`` leaves recency inference to the research
                graph. Persisted for worker replay.
            report_requirement: Server-composed result requirement set
                before the run (free text plus attached library rules,
                each with its origin marker). Empty when none was set.
            report_rules: The parts ``report_requirement`` was composed
                from — ``{template_id, label, title, revision}`` per distinct
                attached rule, resolved server-side from the caller's
                catalog. Persisted in the replay body (only when present,
                so a run without rules replays byte-identically); the run
                is frozen under exactly these revisions and its transcript
                is bound to them. Server-set only: the HTTP route refuses
                a client value.
            attached_reports: Research reports the user attached,
                already resolved server-side to
                ``{report_id, title, reference_count}``. Only the names
                travel; the kernel tool fetches the bodies.
            canvas_context: Router-validated canvas attachment of an
                agent-kernel submission (open document + queued selection
                comments). Persisted in the replay body, injected into
                the kernel user message, frozen with the first segment's
                checkpoint. Never inherited by child runs and never part
                of summaries; ``None`` everywhere else.
            parent_task_id: Correlation key of an agent child in its
                parent (the kernel passes the submitting call's origin key).
                Persisted only in the durable replay payload so the run
                store can project child progress onto the parent's row.
            parent_task_attempt: Logical attempt corresponding to the
                child. Independent of the run-row claim/fencing attempt.
            work_profile: Internal work profile of a role child. Exists on
                this server-side seam only — no HTTP route passes it.
                Persisted in the replay body; such a run stores a typed
                work result and publishes no answer.
            handover: Typed assignment of that role child; persisted with
                the profile and rendered into the child's first model input.
            incognito: An incognito knowledge ask. Marked in the replay
                body, which every execution boundary reads: its spans
                carry no content, and the run store deletes it after the
                short incognito retention.
            ui_language: Interface language of a knowledge ask or an agent
                run (``de``/``en``), the answer language where the
                question's own language is unclear; for a knowledge child
                of an agent run the parent run's decided language.
                Persisted in the replay body only when set; empty for
                every other run.
            time_zone: IANA time zone of the run's user as the server
                checked it, for a child run its parent's zone; the date
                in the run's prompts follows it. Persisted in the replay
                body only when set; empty means the operator's zone.

        """
        workflow = self._registry.workflow(resolved.mode)
        normalized_source_policy = (
            source_policy
            if isinstance(source_policy, SourcePolicy)
            else SourcePolicy.model_validate(source_policy or {})
        )
        effective_agent_overrides = {
            **resolved.agent_overrides,
            **(
                {
                    "depth": resolved.agent_settings.depth,
                    # The selected Stufe travels with the run (worker
                    # replay, summaries) exactly like depth. Only echoed when selected: a no-tier run
                    # replays byte-identically to today, and a tier run
                    # replays the CONSISTENT (tier, bridged depth) pair,
                    # which the override validator accepts.
                    **(
                        {"agent_tier": tier_value}
                        if (
                            tier_value := getattr(
                                resolved.agent_settings, "agent_tier", ""
                            )
                        )
                        else {}
                    ),
                }
                if kind in {"agent", "agent_child"}
                else {}
            ),
        }
        run_request = RunRequest(
            mode=resolved.mode,
            question=question,
            history=history,
            messages=messages,
            agent_overrides=effective_agent_overrides,
            knowledge_filters=resolved.knowledge_filters,
            autonomy=autonomy,
            session_id=session_id or "",
            document_id=document_id,
            response_form=response_form,
            skill_ids=tuple(skill_ids or ()),
            skill_revisions=dict(skill_revisions or {}),
            tool_directives=tuple(tool_directives or ()),
            source_policy=normalized_source_policy,
            web_recency=web_recency,
            canvas_context=canvas_context,
            report_requirement=report_requirement,
            report_rules=tuple(dict(part) for part in (report_rules or ())),
            attached_reports=tuple(attached_reports or ()),
            work_profile=work_profile,
            handover=handover,
            ui_language=ui_language,
            time_zone=time_zone,
        )

        async def _work(handle: "RunHandle") -> None:
            effective_principal = await handle.effective_principal(principal)
            # The worker's probe: the run is checked also without an actor,
            # and a segment with an actor never runs without the authorizer.
            authority = SegmentAuthority(
                run_store=self._run_store,
                run_id=handle.run_id,
                authorizer=self._dependency_authorizer,
                request=run_request,
                principal=effective_principal,
                owner_user_id=await self._run_store.aowner_user_id(handle.run_id),
            )

            await execute_run_request(
                handle,
                workflow=workflow,
                run_request=run_request,
                resolved=resolved,
                runtime=self._runtime,
                principal=effective_principal,
                quota_service=self._quota_service,
                token_budget=token_budget,
                workspace_id=workspace_id,
                authority_check=authority.check if authority.scoped else None,
                answer_publisher=self._answer_publisher,
                trace_root=not (parent_run_id or parent_task_id),
                segment=segment_binding(handle, authority),
            )

        # Everything a worker process needs to re-resolve and execute
        # this run from the persisted row alone; the in-memory backend
        # ignores it (the work closure stays in-process).
        request_payload: dict[str, Any] = {
            "question": question,
            "history": history,
            "messages": messages,
            "body": {
                "mode": resolved.mode,
                "agent_overrides": effective_agent_overrides,
                "knowledge_filters": resolved.knowledge_filters,
                **({"autonomy": autonomy} if autonomy else {}),
                **({"session_id": session_id} if session_id else {}),
                **({"incognito": True} if incognito else {}),
                **({"ui_language": ui_language} if ui_language else {}),
                **({"time_zone": time_zone} if time_zone else {}),
                **({"document_id": document_id} if document_id else {}),
                **(
                    {"response_form": response_form}
                    if response_form
                    else {}
                ),
                **(
                    {"token_budget": token_budget}
                    if token_budget
                    else {}
                ),
                **({"origin_key": origin_key} if origin_key else {}),
                **(
                    {"parent_task_id": parent_task_id}
                    if parent_task_id
                    else {}
                ),
                **(
                    {"parent_task_attempt": int(parent_task_attempt)}
                    if parent_task_attempt > 0
                    else {}
                ),
                **({"skill_ids": list(skill_ids)} if skill_ids else {}),
                **(
                    {"skill_revisions": dict(skill_revisions)}
                    if skill_revisions
                    else {}
                ),
                **(
                    {"tool_directives": list(tool_directives)}
                    if tool_directives
                    else {}
                ),
                **(
                    {
                        "source_policy": normalized_source_policy.model_dump(
                            mode="json"
                        )
                    }
                    if source_policy is not None
                    else {}
                ),
                **(
                    {"web_recency": web_recency}
                    if web_recency is not None
                    else {}
                ),
                **(
                    {
                        "canvas_context": canvas_context.model_dump(
                            mode="json"
                        )
                    }
                    if canvas_context is not None
                    else {}
                ),
                **(
                    {"report_requirement": report_requirement}
                    if report_requirement
                    else {}
                ),
                **(
                    {"report_rules": [dict(part) for part in report_rules]}
                    if report_rules
                    else {}
                ),
                **(
                    {
                        "attached_reports": [
                            dict(report) for report in attached_reports
                        ]
                    }
                    if attached_reports
                    else {}
                ),
                **(
                    {"stack": resolved.stack_name}
                    if resolved.stack_name
                    else {}
                ),
                **(
                    {
                        "work_profile": work_profile,
                        "handover": run_request.handover.model_dump(mode="json")
                        if run_request.handover is not None
                        else None,
                    }
                    if work_profile
                    else {}
                ),
            },
        }
        return dict(
            question=question,
            stack_name=resolved.stack_name or "default",
            work=_work,
            # One effective override contract feeds in-process execution,
            # worker replay, and summaries. The summary additionally carries
            # UI/session metadata that already travels as dedicated replay
            # fields.
            agent_overrides={
                **effective_agent_overrides,
                **({"autonomy": autonomy} if autonomy else {}),
                **(
                    {"response_form": response_form}
                    if response_form
                    else {}
                ),
                **(
                    {
                        "source_policy": normalized_source_policy.model_dump(
                            mode="json"
                        )
                    }
                    if source_policy is not None
                    else {}
                ),
            },
            mode=resolved.mode,
            workflow_contract=workflow.contract_version,
            workspace_id=workspace_id,
            created_by_user_id=principal.user_id if principal is not None else None,
            created_by_tenant_id=(
                principal.tenant_id if principal is not None else None
            ),
            execution_scopes=(
                principal.scopes if principal is not None else frozenset()
            ),
            request_payload=request_payload,
            kind=kind,
            parent_run_id=parent_run_id,
            root_run_id=root_run_id,
            session_id=session_id,
            origin_key=origin_key or None,
        )

    def submit(self, **kwargs: Any) -> dict[str, Any]:
        """Queue one native run from a thread and return its public summary.

        The arguments are those of :meth:`_submission`.

        Raises:
            inqtrix.runs.records.RunQueueFull: When the waiting queue
                has no free slot (the router maps this to HTTP 429).
        """
        return self._run_store.submit(**self._submission(**kwargs))

    async def asubmit(self, **kwargs: Any) -> dict[str, Any]:
        """Queue one native run from a coroutine on the process loop; see :meth:`submit`."""
        return await self._run_store.asubmit(**self._submission(**kwargs))
