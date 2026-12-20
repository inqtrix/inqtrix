"""Native run submission through the workflow registry.

Owns the run work-callable behind the ``POST /v1/runs`` route: it
dispatches the resolved mode through
the registry, translates the algorithm result into the export payload,
and drives the run-handle lifecycle (events, answer publication, snapshot,
completion). Read-side operations stay on the
:class:`~inqtrix.runs.memory_store.RunStore` and are called directly by the
runs router — the store already is the in-memory repository.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable
from contextlib import nullcontext
from functools import partial
from typing import TYPE_CHECKING, Any, Callable

from inqtrix import aio
from inqtrix.citation_labels import open_citation_tail
from inqtrix.core.context import RunContext, RuntimeContext
from inqtrix.harness import AccountGuard, AnswerStreamWriter, BUDGET_TRANSITIONS, InMemoryBudgetLedger
from inqtrix.harness.contracts.budget import BudgetLimits, bind_budget_guard
from inqtrix.runs.memory_store import RunStore
from inqtrix.services.provider_budget import SegmentBudgetReport, ephemeral_guard, root_budget
from inqtrix.usage.models import attempt_price_micros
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
from inqtrix.harness.contracts.errors import AgentCancelled, BudgetExhausted
from inqtrix.execution_authority import guard_provider_context
from inqtrix.services.execution_context import SegmentAuthority, finished_answer_outlet, segment_binding, segment_events
from inqtrix.execution_failures import (
    RunExecutionFailure,
    classify_execution_failure,
    terminate_native_run,
)
from inqtrix.quota.models import QuotaDimension, QuotaExceeded, QuotaSubject
from inqtrix.runs.shared import event_catalog, run_segment_id
from inqtrix.result import ResearchResult, reported_usage
from inqtrix.services.agent_answer_publisher import AgentAnswerPublisher
from inqtrix.services.agent_context import AgentContextResolver, ResolvedAgentContext, StackResolutionError, check_run_choices
from inqtrix.project.agent_sessions_ports import AgentSessionStore, Followup
from inqtrix.state import build_run_snapshot
from inqtrix.harness.contracts.events import (
    FINAL_ANSWER_STEP,
    RUN_TRACE_EVENT,
    MessageRef,
    answer_message_id,
    message_attempt,
)
from inqtrix.text import iter_word_chunks

if TYPE_CHECKING:
    from inqtrix.harness.contracts.control import AgentControlStore
    from inqtrix.auth.principal import Principal
    from inqtrix.harness.contracts.workflows import WorkflowDefinition
    from inqtrix.harness.contracts.workflows import WorkflowRegistry
    from inqtrix.runs.postgres_store import PostgresRunStore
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
    budget_store: RunStore | PostgresRunStore | None = None,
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
    drives the handle lifecycle (answer publication, snapshot, completion).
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
        quota_service: Optional monthly quota service. A managed run charges the
            executing actor's measured share as part of the segment settlement.
        budget_store: The admitting store of this run, shared across claims.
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
            budget_store=budget_store,
            quota_subject=quota_subject,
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
        if segment is not None and segment.closing.events is not None:
            # The segment's last flush, and the end of its flusher.
            await segment.closing.events.aclose()
        if segment is not None and segment.closing.progress is not None:
            # The segment's last progress; the segment that ended its run takes the run's progress with it.
            await segment.closing.progress(handle.terminal_landed)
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
    budget_store: RunStore | PostgresRunStore | None = None,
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
        # so the run shape (mode, tier, profile) is queryable
        # across runs without opening each trace. Child runs share the
        # parent's trace and must not overwrite its shape.
        trace_metadata = {
            semconv.trace_metadata_key("mode"): run_mode,
            semconv.trace_metadata_key("tier"): (
                str(getattr(resolved.agent_settings, "tier", "")) if run_mode == "agent_kernel" else ""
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

    guard = None
    report = None
    if budget_store is not None and segment is not None:
        subject = quota_service.subject_for(principal) if quota_service is not None else None
        if quota_subject is not None and quota_subject != subject:
            raise ValueError("The quota subject must match the actor executing this segment.")
        if isinstance(budget_store, RunStore):
            ledger = InMemoryBudgetLedger(budget_store.budget_accounts, lock=budget_store.budget_lock)
            if subject is not None:
                ledger = ledger.for_segment(quota_service.memory_segment_charge(subject))
        else:
            ledger = budget_store.budget_ledger_factory(transitions=BUDGET_TRANSITIONS, subject=subject)
        remaining = None
        if subject is not None and segment.segment_id != run_segment_id(handle.run_id, 1):
            # A parked run can return in a different month or under another actor.
            try:
                remaining = await quota_service.check(principal, QuotaDimension.LLM_TOKENS)
            except QuotaExceeded:
                if answer_publisher is None or not await answer_publisher.has_terminal_choice(handle.run_id):
                    return await _end_failed(handle, RunExecutionFailure(
                        "quota_exceeded", "The monthly model token allowance is exhausted.",
                    ))
                remaining = 0
        segment_events(segment, handle.run_id, budget_store, event_catalog())
        guard = await AccountGuard.start(
            ledger, handle.run_id, segment.segment_id, segment.attempt, price_fn=attempt_price_micros,
            remaining_tokens=remaining,
            # Only the agent loop can turn a refused exploration into an answer.
            reasoning_timeout=resolved.agent_settings.reasoning_timeout if run_request.mode == "agent_kernel" else None,
        )
        report = SegmentBudgetReport(guard, handle.emit, previous=handle.previous_budget)
    elif quota_service is not None:
        # Without a run store the host still charges measured attempts of this execution.
        guard = await ephemeral_guard(run_request.mode, BudgetLimits(
            total_tokens=runtime.settings.quota.max_tokens_per_run or None,
        ))

    async def book() -> None:
        if guard is None:
            return

        async def settle() -> None:
            nonlocal snapshot
            if report is None:
                result = await aio.on_process_loop(guard.fold())
                assert quota_service is not None
                subject = quota_subject if quota_subject is not None else quota_service.subject_for(principal)
                await quota_service.record_subject(subject, QuotaDimension.LLM_TOKENS, result.llm_tokens)
            else:
                snapshot = await guard.fold_snapshot()
                report.finish(snapshot)

        await _closing_step(handle.run_id, "budget" if report is not None else "quota", settle)

    snapshot = None
    # The body runs as a task of its own: a stop of the run cancels the body, never this frame.
    # While the body waits on the transition lane, the stop reaches it only through the signal.
    with bind_budget_guard(guard, subject=principal, report=report) if guard is not None else nullcontext():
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
        ended = await _end_stopped(
            handle, closing, book, budget=None, answer_publisher=answer_publisher, run_request=run_request
        )
    except (AgentCancelled, BudgetExhausted) as exc:
        # A stop the body saw itself: on the transition lane, or at a model boundary.
        ended = await _end_stopped(
            handle, closing, book,
            budget=exc if isinstance(exc, BudgetExhausted) and not handle.cancel_event.is_set() else None,
            answer_publisher=answer_publisher, run_request=run_request,
        )
    except Exception as exc:  # noqa: BLE001 — the frame writes every end of the body
        await book()
        ended = await _end_failed(handle, exc)
    else:
        await book()
        if snapshot is not None:
            agent_result.raw["result_state"] = {
                **(agent_result.raw.get("result_state") or {}), "usage_total": snapshot.measured_usage,
            }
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
            if closing.outcome_record is not None and classify_execution_failure(exc) == "client_requested_cancel":
                # A stop while the answer was published: the body's record said completed, and the stop's
                # follows it before the terminal write (readers take the last).
                await _closing_step(handle.run_id, "outcome", partial(closing.outcome_record, "cancelled"))
            ended = await _end_failed(handle, exc)
    if closing.close_thread is not None and not handle.parked and handle.terminal_landed:
        await _close_after_terminal(handle.run_id, closing.close_thread)
    return ended


async def _end_stopped(
    handle: "RunHandle",
    closing: SegmentClosing,
    book: Callable[[], Awaitable[None]],
    *,
    budget: BudgetExhausted | None,
    answer_publisher: AgentAnswerPublisher | None,
    run_request: RunRequest,
) -> str:
    """The run was stopped: its open calls end, the answer it was writing stays, its spend counts, its record
    goes out, then its end.

    The text of the answer the model was writing becomes the run's interrupted answer, written here in the
    frame after the stopped body has ended, so a second stop finds nothing left to cut. An exhausted budget fails
    the run unless a client stop is already pending. The record comes before the terminal write: the run's event
    log ends with its terminal event.
    """
    from inqtrix.observability import semconv
    from inqtrix.observability.otel import enrich_current_span

    final = "failed" if budget else "cancelled"
    if closing.open_calls is not None:
        await _closing_step(handle.run_id, "open_calls", closing.open_calls)
    if closing.stopped_answer is not None and answer_publisher is not None:
        stopped_answer, publisher = closing.stopped_answer, answer_publisher

        async def keep_stopped_answer() -> None:
            await publisher.interrupt(
                handle,
                stopped_answer(),
                question=str(getattr(run_request, "question", "") or ""),
                ui_language=str(getattr(run_request, "ui_language", "") or ""),
            )

        await _closing_step(handle.run_id, "stopped_answer", keep_stopped_answer)
    await book()
    if closing.outcome_record is not None:
        await _closing_step(handle.run_id, "outcome", partial(closing.outcome_record, final))
    if budget is not None:
        return await _end_failed(handle, budget)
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
    # Managed work includes all folded children. The trace and the export
    # name a standalone result without an account as one segment.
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
    if not workflow.root_allowed:
        # A child-only workflow hands its typed output to its caller without publishing an answer.
        payload["workflow_output"] = result["workflow_output"]
    elif getattr(run_request, "work_profile", ""):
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
        # A run without model turns: its finished answer goes into the run's
        # live answer stream inside the bracket of its publication. A segment
        # no dispatch bound has no stream to send it to.
        with operation_span(
            "inqtrix.answer.publish",
            {semconv.INQTRIX_ANSWER_BYTES: len((answer or "").encode("utf-8"))},
        ):
            await handle.emit_answer(
                answer,
                send_text=(
                    None if segment is None else partial(_send_finished_answer, segment, handle.run_id, answer)
                ),
            )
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


async def _send_finished_answer(segment: SegmentBinding, run_id: str, answer: str, follows: int) -> None:
    """Send the finished answer of a run without model turns into the run's live answer stream: the frames of one
    message, in the answer writer's bundles, after the stored start of its publication (*follows*).

    Nothing leaves where the segment has no outlet (:func:`finished_answer_outlet`). The writer's hold-back keeps a
    citation label inside one frame.
    """
    outlet = await finished_answer_outlet(segment, run_id, follows)
    if outlet is None:
        return
    writer = AnswerStreamWriter(outlet, hold_back=open_citation_tail, guard=_checked_whole)
    try:
        # A worker that took the run over publishes it again: a later attempt of the same message.
        await writer.begin(
            MessageRef(
                message_id=answer_message_id(run_id, segment.segment_id, FINAL_ANSWER_STEP),
                attempt=message_attempt(segment.attempt, 1),
            )
        )
        for piece in iter_word_chunks(answer):
            # The answer as its algorithm produced it: that algorithm checked
            # the body whole before the publication is handed it, as for the
            # run's result.
            writer.stream_answer_text(piece)
        await writer.end_turn("answer")
    finally:
        writer.close()


def _checked_whole(text: str) -> str:
    """The reader guard of a finished answer's frames: its algorithm checked the whole answer before it was
    published, so a bundle passes as it is."""
    return text


async def _book_despite_cancel(book: Callable[[], Awaitable[None]]) -> None:
    """Book the segment's usage while its frame is being cancelled (a shutdown).

    Shielded, so a second cancel cannot cut the write short; such a cancel still ends the frame at
    once, and the frame re-raises the first one right after the booking.
    """
    try:
        await asyncio.shield(book())
    except Exception:  # noqa: BLE001 — the booking step logs its own failure; the cancel goes on
        log.warning("Usage of a segment cancelled by a shutdown could not be booked.", exc_info=True)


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


def _effective_budget(*limits: int | None) -> int:
    """The tightest positive allowance. Admission already rejected an exhausted quota."""
    return min((value for value in limits if value is not None and value > 0), default=0)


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
        session_store: AgentSessionStore | None = None,
        resolver: AgentContextResolver | None = None,
        knowledge_service: Any = None,
        scoped_accounts: bool = False,
    ) -> None:
        self._session_store = session_store
        self._resolver = resolver
        self._control = answer_artifact_store
        self.knowledge_service = knowledge_service
        self._scoped_accounts = scoped_accounts
        self._registry = registry
        self._runtime = runtime
        self._run_store = run_store
        run_store.budget_transitions = BUDGET_TRANSITIONS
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
        expected_parent_attempt: int | None = None,
        session_id: str | None = None,
        autonomy: str = "",
        document_id: str = "",
        response_form: str = "",
        remaining_tokens: int | None = None,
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
        child_batch_size: int = 1,
        parent_task_attempt: int = 0,
        workflow_input: dict[str, Any] | None = None,
        work_profile: str = "",
        handover: WorkHandover | None = None,
        incognito: bool = False,
        ui_language: str = "",
        time_zone: str = "",
    ) -> tuple[dict[str, Any], RunRequest]:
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
            expected_parent_attempt: The claim attempt the spawning parent's
                segment holds; the durable run store refuses the child when
                the parent no longer runs at it (``RunAttemptFenced``).
            session_id: Saved Agent or Knowledge session grouping the run.
            autonomy: Agent permission mode, carried on the run request
                and the worker replay payload; empty for non-agent modes.
            document_id: Target editor document of an agent run's patch
                proposal (``propose_editor_patch``); empty when the run has
                no edit target. Carried like ``autonomy``.
            response_form: Agent output-form choice (``chat``/``canvas``);
                empty leaves the form to the run's Stufe and the model.
                Carried like ``autonomy``.
            remaining_tokens: Current monthly allowance at admission, kept out of the replay body.
            token_budget: Trusted ceiling applied to the root at admission. A child
                spends only the capacity its parent has allocated to it.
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
            child_batch_size: Number of assignments in the parent delegation.
            parent_task_attempt: Logical attempt corresponding to the
                child. Independent of the run-row claim/fencing attempt.
            workflow_input: Input of a workflow with a declared input schema.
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
        if kind == "agent":
            platform = self._runtime.settings.agent_platform
            check_run_choices(question, resolved.agent_settings.max_question_length,
                              autonomy or platform.default_autonomy, platform.allow_autonomous)
        workflow = self._registry.workflow(resolved.mode)
        normalized_source_policy = (
            source_policy
            if isinstance(source_policy, SourcePolicy)
            else SourcePolicy.model_validate(source_policy or {})
        )
        effective_agent_overrides = dict(resolved.agent_overrides)
        if kind in {"agent", "agent_child"}:
            effective_agent_overrides["tier"] = resolved.agent_settings.tier
        run_request = RunRequest(
            workflow_input=workflow.checked_input(
                {} if workflow_input is None else workflow_input,
                child=kind == "agent_child" and bool(parent_run_id),
            ),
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
                budget_store=self._run_store,
                quota_service=self._quota_service,
                workspace_id=workspace_id,
                authority_check=authority.check if authority.scoped else None,
                answer_publisher=self._answer_publisher,
                trace_root=not (parent_run_id or parent_task_id),
                segment=segment_binding(handle, authority),
            )

            if handle.terminal_landed and handle.closing is not None and handle.closing.full_answer:
                await self.start_followups(session_id)

        # Everything a worker process needs to re-resolve and execute
        # this run from the persisted row alone; the in-memory backend
        # ignores it (the work closure stays in-process).
        request_payload: dict[str, Any] = {
            "question": question,
            "history": history,
            "messages": messages,
            "body": {
                **({"workflow_input": run_request.workflow_input} if run_request.workflow_input else {}),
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
        allocation = None
        if kind != "agent_child":
            settings = self._runtime.settings
            run_ceiling = _effective_budget(settings.quota.max_tokens_per_run, token_budget)
            allocation = root_budget(
                resolved.mode, resolved.agent_settings, settings,
                token_limit=_effective_budget(run_ceiling, remaining_tokens), run_token_ceiling=run_ceiling,
                checkpoint=resolved.budget_checkpoint,
            )
        return dict(
            question=question,
            stack_name=resolved.stack_name or "default",
            work=_work,
            root_budget=allocation,
            run_quota=(
                self._quota_service.run_quota(principal)
                if self._quota_service is not None and kind != "agent_child" else None
            ),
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
            expected_parent_attempt=expected_parent_attempt,
            session_id=session_id,
            child_batch_size=child_batch_size,
            origin_key=origin_key or None,
        ), run_request

    def submit(self, **kwargs: Any) -> dict[str, Any]:
        """Queue one native run from a thread and return its public summary.

        The arguments are those of :meth:`_submission`.

        Raises:
            inqtrix.runs.records.RunQueueFull: When the waiting queue
                has no free slot (the router maps this to HTTP 429).
        """
        fields, _ = self._submission(**kwargs)
        return self._run_store.submit(**fields)

    async def asubmit(self, **kwargs: Any) -> dict[str, Any]:
        """Queue one native run from a coroutine on the process loop; see :meth:`submit`."""
        fields, _ = self._submission(**kwargs)
        return await self._run_store.asubmit(**fields)

    async def start_followups(self, session_id: str | None = None) -> None:
        """Wake a completed session, or recover one bounded batch after interrupted dispatch."""
        if self._session_store is None:
            return
        from fastapi import HTTPException

        from inqtrix.exceptions import RunNotFound
        from inqtrix.harness.contracts.errors import AuthorizationRevoked
        from inqtrix.harness.contracts.ports import ArtifactNotFound
        from inqtrix.quota.models import QuotaAdjustmentConflict
        from inqtrix.runs.records import RunQueueFull, RunSessionActive

        try:
            orders = await self._session_store.due_followups(session_id)
        except Exception as exc:
            log.warning("Follow-up discovery failed (%s).", type(exc).__name__)
            return
        for order in orders:
            try:
                await self._start_order(order)
                continue
            except RunSessionActive:
                # A competing submit or withdrawal already decided the position.
                continue
            except (AuthorizationRevoked, ArtifactNotFound, RunNotFound):
                reason = "authorization_revoked"
            except QuotaExceeded:
                reason = "quota_exceeded"
            except QuotaAdjustmentConflict:
                reason = "unconfirmed"
            except RunQueueFull:
                reason = "capacity"
            except (StackResolutionError, HTTPException, ValueError):
                reason = "settings_unavailable"
            except Exception as exc:
                # A commit may already have landed. Holding verifies the original head again.
                log.warning("Follow-up admission failed (%s).", type(exc).__name__)
                reason = "unconfirmed"
            try:
                await self._session_store.hold_followups(order, reason)
            except Exception as exc:
                log.warning("Follow-up hold could not be recorded (%s).", type(exc).__name__)

    async def _start_order(self, order: Followup) -> None:
        from inqtrix.auth.principal import Principal
        from inqtrix.execution_authority import knowledge_store_required
        from inqtrix.harness.contracts.errors import AuthorizationRevoked
        from inqtrix.observability.otel import operation_span
        from inqtrix.services.request_parsing import question_and_messages, time_zone_from_request
        from inqtrix.services.system_runtime import knowledge_availability

        if self._resolver is None or self._dependency_authorizer is None or self._control is None:
            raise RuntimeError("Follow-up admission is not configured.")
        if self._scoped_accounts != (order.author is not None):
            raise AuthorizationRevoked("The session account is no longer available.")
        body = order.options
        principal = None
        if order.author is not None:
            scopes = body.get("execution_scopes")
            if not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes):
                raise AuthorizationRevoked("The original execution scopes cannot be established.")
            principal = Principal(user_id=order.author, kind="oidc_session", tenant_id=order.tenant_id,
                                  role="member", scopes=frozenset(scopes))
        resolved = self._resolver.resolve(body)
        if (resolved.mode != "agent_kernel" or resolved.stack_name != body["stack"]
                or resolved.followup_choices() != body["choices"]):
            raise ValueError("The chosen agent stack is unavailable.")
        question, messages = question_and_messages({"question": order.row.text}, self._runtime.settings.server)
        remaining = (
            await self._quota_service.check(principal, QuotaDimension.LLM_TOKENS)
            if self._quota_service is not None else None
        )
        fields, request = self._submission(
            remaining_tokens=remaining,
            question=question, messages=messages, history="", resolved=resolved, principal=principal,
            session_id=order.row.session_id, kind="agent", workspace_id=order.workspace_id,
            autonomy=body["autonomy"], source_policy=body["source_policy"],
            response_form="" if body.get("response_form", "auto") == "auto" else body["response_form"],
            ui_language=body.get("ui_language", ""), time_zone=time_zone_from_request(body),
        )
        if knowledge_store_required(mode=request.mode, explicit_scope=request.knowledge_filters.get("explicit", False)):
            available, _ = await knowledge_availability(self)
            if not available:
                raise ValueError("Knowledge is unavailable.")
        await self._dependency_authorizer.acheck(request, principal)
        for ref in order.row.source_refs:
            await self._control.get_session_artifact_by_id(
                order.row.session_id, ref.artifact_id, require_revision=ref.revision,
            )
        fields["request_payload"]["followup_choices"] = body["choices"]
        # The store persists the active trace for every segment of this
        # independent assignment, even when its predecessor is still in scope.
        with operation_span("inqtrix.followup.submit", root=True):
            await self._run_store.asubmit(**fields, followup=order)
