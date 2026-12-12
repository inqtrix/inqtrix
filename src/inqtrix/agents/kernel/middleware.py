"""Inqtrix middleware enforcing kernel-owned execution contracts."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
from collections.abc import Mapping
from functools import partial
from typing import Annotated, Any, NotRequired

from langchain.agents.middleware import AgentMiddleware, HumanInTheLoopMiddleware
from langchain.agents.middleware.types import AgentState, ExtendedModelResponse, PrivateStateAttr
from langchain_core.messages import AIMessage, HumanMessage

from inqtrix import aio
from inqtrix.agents.prompts import HARNESS_NOTE_PREFIX
from inqtrix.agents.kernel.chat_bridge import (
    KERNEL_USAGE_STATE,
    collect_model_usage,
    counted_usage_of_message,
)
from inqtrix.agents.narration import emit_narration
from inqtrix.i18n import t
from inqtrix.untrusted_content import untrusted_fence
from inqtrix.harness import PluginRegistry, interrupt_config, requires_gate, tool_of, tool_rules
from inqtrix.harness.contracts.operations import ApprovalRule, GateState, ToolCallView
from inqtrix.harness.contracts.events import (
    ACTIVITY_EVENT,
    CHILD_BATCH_GUARDED_EVENT,
    SUFFICIENCY_JUDGED_EVENT,
    TOOL_LIMIT_REACHED_EVENT,
)

log = logging.getLogger(__name__)


SUFFICIENCY_NUDGE_FLAG = "inqtrix_sufficiency_nudge"
"""``additional_kwargs`` key of one advisory sufficiency nudge message.

Carries the evidence state (successful source-tool count) the verdict
was formed over. Both idempotency anchors key on it: the same state is
never judged twice (park/resume replays included), and the flagged
messages ARE the run-wide judgement count — checkpointed with the
transcript, unforgeable through user content (the same pattern as
``SKILL_INPUTS_RESOLVED_FLAG``)."""


class KernelSufficiencyMiddleware(AgentMiddleware):
    """Advisory evidence-sufficiency nudge before the next model turn.

    After enough successful source-tool calls (adaptive threshold, deep
    raises it), one cheap fast-tier judgement summarizes coverage and a
    flagged ``HumanMessage`` advises the model to either answer now or
    search ONLY for the named gaps. Advisory by design: the hard stops
    stay the tool budget and the recursion ceiling. The nudge can never
    become the final answer (``_final_answer`` accepts only AI
    messages) and runs ``before_model``, so it never breaks a pending
    tool call. Simple runs below the threshold NEVER pay a judge call.
    The judge is a synchronous model call and runs on the transition lane.
    """

    name = "KernelSufficiencyMiddleware"
    """The name of its node, which checkpoints and the workflow contract carry."""

    async def abefore_model(
        self, state: dict[str, Any], runtime: Any
    ) -> dict[str, Any] | None:
        del runtime
        from inqtrix.agents.kernel.deps import kernel_deps

        try:
            deps = kernel_deps()
        except RuntimeError:
            # Low-level harness contract tests intentionally assemble a
            # throwaway graph without per-run deps.
            return None
        platform = deps.platform
        if not platform.kernel_sufficiency_gate or deps.tier == "schnell":
            return None
        uses = deps.tool_use_counts.get("web", 0) + deps.tool_use_counts.get(
            "knowledge", 0
        )
        threshold = (
            platform.kernel_sufficiency_min_tool_calls_deep
            if deps.depth == "deep"
            else platform.kernel_sufficiency_min_tool_calls
        )
        if uses < threshold:
            return None
        judged_states = [
            kwargs.get(SUFFICIENCY_NUDGE_FLAG)
            for message in (state.get("messages") or [])
            if (
                kwargs := getattr(message, "additional_kwargs", None) or {}
            ).get(SUFFICIENCY_NUDGE_FLAG)
            is not None
        ]
        if len(judged_states) >= platform.kernel_sufficiency_max_judgements:
            return None
        if uses in judged_states:
            # This evidence state was already judged — a park/resume
            # replay or a turn without new source evidence.
            return None
        from inqtrix.agents.kernel.cognition import judge_kernel_sufficiency
        from inqtrix.exceptions import AgentCancelled

        from inqtrix.observability import semconv
        from inqtrix.observability.otel import operation_span

        try:
            # Real span around the judge LLM call: its generation child
            # nests here, and the verdict marker lands on the span.
            with operation_span(
                "kernel.judge", {semconv.INQTRIX_STEP: "sufficiency_judge"}
            ) as judge_span:
                outcome = await aio.run_legacy_segment(partial(judge_kernel_sufficiency, deps))
                if judge_span is not None:
                    judge_span.set_attribute(
                        semconv.INQTRIX_JUDGE_MARKER,
                        str(getattr(outcome, "marker", "") or ""),
                    )
        except AgentCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 — advisory, never fatal
            # A hard provider failure must not fail a run the judge only
            # ADVISES: visible in the event stream, then unadvised on.
            log.warning(
                "Sufficiency judge failed (error_type=%s); the run continues without "
                "its advice.",
                type(exc).__name__,
            )
            await deps.aemit(
                SUFFICIENCY_JUDGED_EVENT,
                {"marker": "error", "nudge": False, "tool_uses": uses},
            )
            return None
        verdict = outcome.value
        if verdict is None:
            # No-silent-fallback: the failed judgement stays visible in
            # the event stream; the loop continues UNADVISED (budget and
            # recursion remain the hard stops).
            await deps.aemit(
                SUFFICIENCY_JUDGED_EVENT,
                {"marker": outcome.marker, "nudge": False, "tool_uses": uses},
            )
            return None
        coverage = str(getattr(verdict, "coverage", "") or "")
        missing = [
            str(item) for item in (getattr(verdict, "missing", None) or [])
        ]
        # Sources the model started reading and has not finished:
        # derived from the checkpointed coverage ledger, never from the
        # judge's prose. Advice never overrides the assignment, so a
        # "covered" verdict must not order the model to abandon them.
        # A document the server read for an analysis is read: its ranges
        # close the remainder the model's own windows left.
        from inqtrix.agents.document_table import also_read

        analysed = also_read(deps.document_analyses)
        open_sources = deps.source_coverage.open_entries(also_read=analysed)
        remainders = deps.source_coverage.remainder_summary(also_read=analysed)
        await deps.aemit(
            SUFFICIENCY_JUDGED_EVENT,
            {
                "marker": outcome.marker,
                "nudge": True,
                "tool_uses": uses,
                "coverage": coverage,
                "missing": missing,
                "open_continuations": len(open_sources),
                "open_sources": [
                    f"{entry['kind']}:{entry['source_id']}" for entry in open_sources
                ],
            },
        )
        if coverage == "covered" and open_sources:
            text = (
                "Interim evidence state: the registered evidence covers the "
                f"assignment, but these sources have unread remainders: {remainders}. "
                "Continue reading if the assignment requires the complete source; "
                "otherwise answer now and name the unread remainder visibly in the answer."
            )
        elif coverage == "covered":
            text = (
                "Interim evidence state: sufficient for the assignment. "
                "Stop researching and formulate the answer now on the "
                "basis of the evidence at hand."
            )
        else:
            gaps = "; ".join(missing) if missing else "none named"
            text = (
                "Interim evidence state: still incomplete "
                f"(missing: {gaps}). Search ONLY for these gaps, or "
                "answer now and name the gaps visibly in the answer."
            )
            if open_sources:
                text += f" Unread source remainders: {remainders}."
        text = HARNESS_NOTE_PREFIX + text
        return {
            "messages": [
                HumanMessage(
                    content=text,
                    additional_kwargs={SUFFICIENCY_NUDGE_FLAG: uses},
                )
            ]
        }


class KernelToolBudgetExceeded(RuntimeError):
    """The model requested a tool-call batch beyond the run limit."""

    def __init__(self, *, attempted: int, limit: int, batch_size: int) -> None:
        self.attempted = attempted
        self.limit = limit
        self.batch_size = batch_size
        super().__init__(
            f'Kernel tool budget exceeded: {attempted} requested, maximum {limit}.'
        )


def requested_tool_calls(
    messages: Any, *, uncounted: frozenset[str] = frozenset()
) -> int:
    """Count the tool calls the model requested, from checkpointed AI messages.

    THE one count behind the pre-dispatch budget and the segment-start
    rehydration, so the two can never disagree. Rejected argument batches
    count (they spent a model turn on a tool request). A call named in
    *uncounted* does not: a role's typed result rides the tool-call channel
    of the framework but executes nothing, and a role that spent its whole
    budget on reading must still be able to deliver what it found.
    """
    total = 0
    for message in messages or []:
        if isinstance(message, dict):
            role = message.get("role") or message.get("type")
            calls = [*(message.get("tool_calls") or []), *(message.get("invalid_tool_calls") or [])]
        else:
            role = getattr(message, "type", "")
            calls = [
                *(getattr(message, "tool_calls", None) or []),
                *(getattr(message, "invalid_tool_calls", None) or []),
            ]
        if role in {"ai", "assistant"}:
            total += sum(1 for call in calls if str(call.get("name") or "") not in uncounted)
    return total


class KernelToolBudgetMiddleware(AgentMiddleware):
    """Reject an overflowing model batch before any tool is dispatched.

    Counts are derived from checkpointed AI messages rather than mutable
    process state.  Re-entry and park/resume therefore produce the same total
    without double-counting, including multiple calls in one assistant turn.

    Args:
        max_tool_calls: Positive run-wide call ceiling.  The entire model
            batch is rejected when its cumulative total exceeds this value.
        uncounted_tools: Call names that execute nothing and therefore spend
            no budget (a role's typed result).
    """

    name = "KernelToolBudgetMiddleware"
    """The name of its node, which checkpoints and the workflow contract carry."""

    def __init__(
        self, max_tool_calls: int, *, uncounted_tools: frozenset[str] = frozenset()
    ) -> None:
        if max_tool_calls < 1:
            raise ValueError("max_tool_calls must be at least 1")
        self.max_tool_calls = max_tool_calls
        self.uncounted_tools = frozenset(uncounted_tools)

    async def aafter_model(
        self, state: dict[str, Any], runtime: Any
    ) -> dict[str, Any] | None:
        """Validate the latest model batch at the pre-dispatch boundary."""
        del runtime
        messages = state.get("messages") or []
        ai_messages = [
            message for message in messages if isinstance(message, AIMessage)
        ]
        if not ai_messages:
            return None
        latest_calls = [
            *(ai_messages[-1].tool_calls or []),
            *(ai_messages[-1].invalid_tool_calls or []),
        ]
        attempted = requested_tool_calls(ai_messages, uncounted=self.uncounted_tools)
        if attempted <= self.max_tool_calls:
            return None

        payload = {
            "attempted": attempted,
            "limit": self.max_tool_calls,
            "batch_size": len(latest_calls),
        }
        log.warning(
            "Kernel tool budget exceeded: attempted=%d limit=%d batch_size=%d; the "
            "entire batch is not executed.",
            attempted,
            self.max_tool_calls,
            len(latest_calls),
        )
        from inqtrix.agents.kernel.deps import kernel_deps

        try:
            deps = kernel_deps()
        except RuntimeError:
            deps = None
        if deps is not None:
            await deps.aemit(TOOL_LIMIT_REACHED_EVENT, payload)
        raise KernelToolBudgetExceeded(
            attempted=attempted,
            limit=self.max_tool_calls,
            batch_size=len(latest_calls),
        )


MODEL_TURN_OPERATION = "agent.model.turn"
MODEL_TURN_ACTIVITY_ID = "model-turn"


class KernelModelTurnState(AgentState):
    kernel_usage: NotRequired[Annotated[dict[str, int], PrivateStateAttr]]


class KernelModelTurnMiddleware(AgentMiddleware):
    """Make the model boundary visible as ONE upserting activity row.

    The kernel's longest silent stretches are model turns (deep reasoning
    can run minutes without any event). ``awrap_model_call`` runs INSIDE
    the model node — it adds no graph node, so the pinned superstep price
    (``test_supersteps_per_tool_turn_is_pinned``) stays untouched; a
    ``before_model``/``after_model`` hook would each cost a superstep.
    The constant ``activity_id`` makes every turn upsert the SAME desk
    row (started -> completed) instead of stacking one row per turn.
    """

    state_schema = KernelModelTurnState

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        from inqtrix.agents.kernel.deps import kernel_deps
        from inqtrix.exceptions import AgentCancelled

        try:
            deps = kernel_deps()
        except RuntimeError:
            deps = None

        async def emit(status: str) -> None:
            if deps is None:
                return
            await deps.aemit(
                ACTIVITY_EVENT,
                {
                    "activity_id": MODEL_TURN_ACTIVITY_ID,
                    "kind": "working",
                    "scope": "run",
                    "phase": "execution",
                    "operation": MODEL_TURN_OPERATION,
                    "status": status,
                },
            )

        await emit("started")
        from inqtrix.agents.kernel.chat_bridge import THREAD_CALL_IDS, used_call_ids

        # The bridge sees the model's view, which a compaction narrows; the
        # tool-call ids it must not repeat are those of the whole thread.
        request = request.override(
            model_settings={
                **(request.model_settings or {}),
                THREAD_CALL_IDS: frozenset(used_call_ids(request.state.get("messages") or [])),
            }
        )
        try:
            with collect_model_usage() as generated:
                response = await handler(request)
            from inqtrix.agents.kernel.algorithm import _checkpointed_usage
            from types import SimpleNamespace
            from langgraph.types import Command

            prior = _checkpointed_usage(SimpleNamespace(values=request.state))
            runtime_usage = deps.run_usage() if deps is not None else {}
            receipts = {key: 0 for key in prior}
            for message in response.result:
                input_tokens, output_tokens = counted_usage_of_message(message)
                receipts["prompt_tokens"] += input_tokens
                receipts["completion_tokens"] += output_tokens
            # Both values cover overlapping calls. Runtime accounting additionally
            # includes work in other kernel nodes; never add the two totals.
            usage = {
                key: max(
                    prior[key] + max(generated[key], receipts[key]),
                    int(runtime_usage.get(key, 0)),
                )
                for key in prior
            }
            result = ExtendedModelResponse(
                model_response=response,
                command=Command(update={KERNEL_USAGE_STATE: usage}),
            )

        except (asyncio.CancelledError, AgentCancelled):
            # A stopped turn did not fail. The row's end never replaces the stop.
            with contextlib.suppress(Exception):
                await emit("cancelled")
            raise
        except Exception:
            await emit("failed")
            raise
        await emit("completed")
        return result


_tool_span_warned: set[str] = set()
"""Tool-span WARNINGs already logged in this process (each once)."""


def _tool_span_first_warning(key: str) -> bool:
    """``True`` the first time the tool-span WARNING *key* is due."""
    if key in _tool_span_warned:
        return False
    _tool_span_warned.add(key)
    return True


def _tool_span_safely(work: Any, *args: Any) -> Any:
    """Run span telemetry; a failure warns once and never reaches the call."""
    try:
        return work(*args)
    except Exception:  # noqa: BLE001 — telemetry never breaks a tool call
        if _tool_span_first_warning("telemetry"):
            log.warning(
                "Tool span telemetry failed; the tool call proceeds but its trace "
                "observation may be incomplete.",
                exc_info=True,
            )
        return None


def _tool_span_bubble_up_warning(exception_name: str) -> None:
    if _tool_span_first_warning("bubble_up"):
        log.warning(
            "Tool span recorded no outcome: the tool call raised %s, which is "
            "neither an interrupt nor a failure, and it passes unchanged.",
            exception_name,
        )


def _tool_span_capture_policy() -> Any:
    """The content policy when it captures content, else ``None``."""
    from inqtrix.observability import content

    policy = content.active_content_policy()
    return policy if policy.capture_content else None


def _tool_span_outcome(span: Any, outcome: str, status_message: str | None = None) -> None:
    from inqtrix.observability import semconv

    span.set_attribute(semconv.INQTRIX_OUTCOME, outcome)
    if status_message is not None:
        span.set_attribute(
            semconv.LANGFUSE_OBSERVATION_LEVEL, semconv.OBSERVATION_LEVEL_WARNING
        )
        span.set_attribute(semconv.LANGFUSE_OBSERVATION_STATUS_MESSAGE, status_message)


def _tool_span_error(span: Any, exc: Exception) -> None:
    from inqtrix.observability import semconv
    from inqtrix.observability.otel import record_projected_exception

    span.set_attribute(semconv.INQTRIX_OUTCOME, semconv.OUTCOME_ERROR)
    span.set_attribute(semconv.ERROR_TYPE, type(exc).__name__)
    record_projected_exception(span, exc)


def _executed_tool_message(result: Any, call_id: Any) -> Any:
    """The ToolMessage answering *call_id* in a tool node result, or ``None``.

    The tool node returns a ToolMessage, a Command whose mapping update
    carries the messages (dict entries stay unconverted there) or a list of
    either. Any other shape is unreadable, which the caller reports.
    """
    from collections.abc import Mapping

    from langchain_core.messages import ToolMessage, convert_to_messages
    from langgraph.types import Command

    if isinstance(result, ToolMessage):
        return result if result.tool_call_id == call_id else None
    if isinstance(result, Command):
        update = result.update
        if not isinstance(update, Mapping):
            return None
        entries = update.get("messages")
        if not isinstance(entries, (list, tuple)):
            return None
        for message in convert_to_messages(entries):
            if isinstance(message, ToolMessage) and message.tool_call_id == call_id:
                return message
        return None
    if isinstance(result, list):
        for item in result:
            message = _executed_tool_message(item, call_id)
            if message is not None:
                return message
    return None


def _tool_span_result(span: Any, result: Any, call_id: Any, policy: Any) -> None:
    """Classify an executed call's result and record its output."""
    from inqtrix.harness.contracts.errors import SOURCE_TOOL_FAILURE_PREFIXES
    from inqtrix.observability import content, semconv

    message = _executed_tool_message(result, call_id)
    if message is None:
        span.set_attribute(semconv.INQTRIX_TOOL_RESULT_UNREADABLE, True)
        if _tool_span_first_warning("result_unreadable"):
            log.warning(
                "Tool span could not read a ToolMessage for its call in the tool "
                "result; the trace observation records no outcome (%s).",
                semconv.INQTRIX_TOOL_RESULT_UNREADABLE,
            )
        return
    # ``text`` reads a str content and the text blocks of a block list alike.
    text = message.text
    prefix = next(
        (item for item in SOURCE_TOOL_FAILURE_PREFIXES if text.startswith(item)),
        None,
    )
    if prefix is not None:
        _tool_span_outcome(span, semconv.OUTCOME_FAILED, prefix)
    elif message.status == "error":
        _tool_span_outcome(
            span, semconv.OUTCOME_FAILED, semconv.STATUS_MESSAGE_ERROR_STATUS
        )
    else:
        _tool_span_outcome(span, semconv.OUTCOME_COMPLETED)
    if policy is not None:
        _tool_span_safely(
            content.record_content,
            span,
            semconv.LANGFUSE_OBSERVATION_OUTPUT,
            message.content,
            policy,
        )


class KernelToolSpanMiddleware(AgentMiddleware):
    """One trace observation per tool call the kernel's tool node executes.

    Each executed call gets an ``execute_tool <name>`` span (Langfuse type
    tool) carrying the call id, so its timeline row finds it. The span is
    the first kernel middleware and so wraps every layer that can change a
    result; HITL edits happen before dispatch, so it records the executed
    call. Only ``awrap_tool_call`` is overridden: a ``before_*``/``after_*``
    hook would add a graph node and re-price the pinned supersteps.

    The span never changes the call: the result object and any exception
    leave unchanged, and a telemetry failure warns once per process instead
    of failing the tool. Arguments and result text reach the span only
    through the content policy, read only behind a recording span. The SDK's
    exception recording is off; an unexpected exception is recorded
    projected (type, stable code, frame locations), never with its text.

    Outcomes: ``completed``; ``failed`` at WARNING for a visible failure (a
    :data:`~inqtrix.harness.contracts.errors.SOURCE_TOOL_FAILURE_PREFIXES` text
    or an error-status ToolMessage); ``parked`` for an interrupt (the
    resumed execution is a second span with the same call id);
    ``cancelled``; ``budget_exceeded`` at WARNING; ``error`` with ERROR
    status for any other exception.
    """

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        from langgraph.errors import GraphBubbleUp, GraphInterrupt

        from inqtrix.exceptions import AgentCancelled, AgentTokenBudgetExceeded
        from inqtrix.observability import content, semconv
        from inqtrix.observability.otel import operation_span

        call = request.tool_call
        registered = request.tool is not None
        # A name the model invented is model output: it stays out of the
        # span name and attributes, and reaches the trace only as captured
        # input.
        name = str(call.get("name") or "") if registered else semconv.UNKNOWN_TOOL_NAME
        call_id = call.get("id")
        attributes: dict[str, Any] = {
            semconv.GEN_AI_OPERATION_NAME: semconv.OPERATION_EXECUTE_TOOL,
            semconv.GEN_AI_TOOL_NAME: name,
            semconv.GEN_AI_TOOL_TYPE: semconv.TOOL_TYPE_FUNCTION,
        }
        if call_id:
            attributes[semconv.GEN_AI_TOOL_CALL_ID] = str(call_id)
        with operation_span(
            semconv.execute_tool_span_name(name),
            attributes,
            record_exceptions=False,
        ) as span:
            if span is None or not span.is_recording():
                return await handler(request)
            policy = _tool_span_safely(_tool_span_capture_policy)
            if policy is not None:
                _tool_span_safely(
                    content.record_content,
                    span,
                    semconv.LANGFUSE_OBSERVATION_INPUT,
                    call.get("args")
                    if registered
                    else {"name": call.get("name"), "args": call.get("args")},
                    policy,
                )
            try:
                result = await handler(request)
            except GraphInterrupt:
                _tool_span_safely(_tool_span_outcome, span, semconv.OUTCOME_PARKED)
                raise
            except GraphBubbleUp as exc:
                _tool_span_safely(_tool_span_bubble_up_warning, type(exc).__name__)
                raise
            except AgentTokenBudgetExceeded:
                _tool_span_safely(
                    _tool_span_outcome,
                    span,
                    semconv.OUTCOME_BUDGET_EXCEEDED,
                    semconv.STATUS_MESSAGE_TOKEN_BUDGET_EXCEEDED,
                )
                raise
            except (asyncio.CancelledError, AgentCancelled):
                _tool_span_safely(_tool_span_outcome, span, semconv.OUTCOME_CANCELLED)
                raise
            except Exception as exc:
                _tool_span_safely(_tool_span_error, span, exc)
                raise
            _tool_span_safely(_tool_span_result, span, result, call_id, policy)
            return result


KERNEL_SUMMARY_PROMPT = (
    "Summarise the following older conversation of a research agent "
    "compactly. MANDATORY: carry over every reference_id value (ref_...), "
    "every evidence label ([K1], [W2], ...), every artifact_id value and "
    "every open task VERBATIM — they are part of the contract, not prose. "
    "Summarise tool outputs by their information content, not by their "
    "wording.\n\n"
    + untrusted_fence("{messages}", "older-conversation")
)
"""Kernel summary prompt: citation tokens survive compaction verbatim.

The evidence ledger itself is persisted separately (``evidence_bundle``
artifact, rehydrated on resume), so compaction can never destroy the
citation TRUTH — this prompt additionally keeps the citation TOKENS in
the summarized transcript so the model keeps citing correctly.

The conversation it condenses is fenced as data: it holds tool outputs
and source text, and ``summary_request`` serializes it as XML, which escapes the
fences those outputs carried — without this fence the summary model
would read source text on the same footing as its instructions. The
serialization escapes ``<`` inside every message, so nothing in the
conversation can close this fence."""

def run_assignment(messages: Any) -> str:
    """The run's assignment: its thread's leading messages, verbatim.

    Everything before the first model turn — the first user message and
    the skill block the skill middleware adds before the first call. Read
    from the thread state, which compaction never mutates, so every
    compaction of a run finds the same assignment, never a prior summary.
    """
    lead: list[str] = []
    for message in messages or []:
        if getattr(message, "type", "") == "ai":
            break
        if getattr(message, "type", "") == "human":
            text = message_text(message).strip()
            if text:
                lead.append(text)
    return "\n\n".join(lead)


def render_todo_state(todos: Any) -> str:
    """Render the write_todos state for recitation inside a summary."""
    if not isinstance(todos, list) or not todos:
        return ""
    lines = []
    for todo in todos:
        if not isinstance(todo, dict):
            continue
        status = str(todo.get("status") or "pending")
        content = str(todo.get("content") or "").strip()
        if content:
            lines.append(f"- [{status}] {content}")
    return "\n".join(lines)


def message_text(message: Any) -> str:
    """Plain text of a LangChain message (string or content blocks)."""
    content = getattr(message, "content", message)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            str(block.get("text", "")) if isinstance(block, dict) else str(block)
            for block in content
        )
    return str(content or "")


def halting_tools(kind: Any) -> frozenset[str]:
    """The tools whose call halts the segment for *kind* (``InterruptKind``), as the catalog declares them.

    Child tools submit child runs and wait for them; a tool that asks the user parks for input.
    At most one call that halts may dispatch per model turn: a child submission next to a
    question to the user would trip the multi-interrupt backstop AFTER the submission, an
    orphaned child burning quota behind a crashed parent. Without a bound segment only the kernel's
    own manifest stands for the catalog, so a plugin's tool that halts, such as ``load_skill``, is
    not among them; the graph always runs bound.
    """
    from inqtrix import harness
    from inqtrix.agents.kernel.deps import kernel_deps

    try:
        registry = getattr(kernel_deps(), "plugin_registry", None)
    except RuntimeError:
        registry = None
    specs = registry.operations() if registry is not None and registry.frozen else harness.builtins_manifest().operations
    return frozenset(
        spec.model_tool.name for spec in specs if spec.model_tool is not None and spec.model_tool.interrupts is kind
    )


def held_calls(last_ai: Any) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """The calls of a turn that halt the segment but do not run, in call order, and the one that runs.

    At most one call that halts runs per turn. A call that waits for the user wins over a call
    that starts children, and of several such calls the first one runs. One child call alone
    runs; several child calls without a call that waits for the user all stay held, because the
    batch tool starts several children at once. The batch guard answers the held calls, and the
    approval rules ask nothing about them: one authority per call.
    """
    from inqtrix.harness.contracts.operations import InterruptKind

    calls = list(getattr(last_ai, "tool_calls", None) or [])
    asking = halting_tools(InterruptKind.INPUT)
    children = halting_tools(InterruptKind.CHILDREN)
    inputs = [call for call in calls if call.get("name") in asking]
    child_calls = [call for call in calls if call.get("name") in children]
    if inputs:
        kept: dict[str, Any] | None = inputs[0]
    elif len(child_calls) == 1:
        kept = child_calls[0]
    else:
        kept = None
    held = [call for call in calls if (call in inputs or call in child_calls) and call is not kept]
    return held, kept


def last_turn_child_calls(
    messages: list[Any],
) -> tuple[Any | None, list[dict[str, Any]]]:
    """The last AIMessage and its child-tool calls (the current turn).

    THE shared reading of "how many child dispatches does this turn
    carry" — the batch guard voids multi-child turns with it, and the
    approval rules ask nothing about the calls it holds
    (:func:`held_calls`, ``ToolCallView.runs``; one authority per call:
    gating a doomed batch would park an approval whose actions never
    execute, and a reject would answer the calls twice — once by HITL,
    once by the guard).
    """
    last_ai = next(
        (
            message
            for message in reversed(messages or [])
            if isinstance(message, AIMessage)
        ),
        None,
    )
    if last_ai is None:
        return None, []
    from inqtrix.harness.contracts.operations import InterruptKind

    children = halting_tools(InterruptKind.CHILDREN)
    return last_ai, [
        call
        for call in (last_ai.tool_calls or [])
        if call["name"] in children
    ]


def _held_text(
    call: dict[str, Any], kept: dict[str, Any] | None, ask_turn: bool, child_calls: list[dict[str, Any]]
) -> str:
    """Why a held call did not run, in words the model reads."""
    from inqtrix.agents.kernel.deps import named_tools

    if not ask_turn:
        return named_tools(
            "Several subtask tools in ONE turn are not allowed. Use "
            "{tool:agent.delegate} with up to 3 assignments for parallel "
            "subtasks — or call the single tools one after another."
        )
    assert kept is not None
    if call in child_calls:
        return (
            "A clarifying question and a subtask do not fit into ONE "
            f"turn: {kept['name']} runs now; start the subtask only in the "
            "next turn, once the answer is available."
        )
    return (
        "Only one call that waits for the user fits into ONE turn: "
        f"{kept['name']} runs now; call {call['name']} again in the next "
        "turn if it is still needed."
    )


# -- the kernel's side of the approval gates --------------------------------- #

KNOWLEDGE_SEARCH = "knowledge.search"
"""The operation whose grant for the run a batch over the knowledge boundary reads as consent."""


def gate_state(knowledge_search_tool: str) -> GateState:
    """What the bound segment knows that a rule reads.

    Without a segment the state is empty: nothing counts as granted, picked or read, so the
    state frees no call.
    """
    from inqtrix.agents.kernel.deps import collaboration_documents, kernel_deps

    try:
        deps = kernel_deps()
    except RuntimeError:
        return GateState()
    grants = frozenset(getattr(deps, "tool_grants", None) or ())
    return GateState(
        granted_tools=grants,
        knowledge_scope_picked=bool(getattr(deps, "knowledge_scope_explicit", False)),
        knowledge_search_granted=bool(knowledge_search_tool) and knowledge_search_tool in grants,
        knowledge_batch_granted=bool(getattr(deps, "knowledge_batch_granted", False)),
        collaboration_documents=collaboration_documents(deps),
    )


def call_view(tool_name: str, request: Any) -> ToolCallView:
    """The call the approval middleware asks about, as a rule reads it.

    The name is the table entry's: the middleware asks the entry of the tool the model called.
    Whether the call runs is read from the last model turn of the state the middleware hands
    over, as the batch guard reads it: one authority per call.
    """
    call = getattr(request, "tool_call", None) or {}
    args = call.get("args")
    state = getattr(request, "state", None) or {}
    last_ai, _child_calls = last_turn_child_calls(state.get("messages") or [])
    held, _kept = held_calls(last_ai)
    return ToolCallView(
        name=tool_name,
        args=args if isinstance(args, Mapping) else {},
        runs=str(call.get("id")) not in {str(item.get("id")) for item in held},
    )


def _asks(tool_name: str, rule: ApprovalRule, autonomy: str, knowledge_search_tool: str) -> Any:
    """The predicate the approval middleware asks for the calls of one tool.

    The state is per segment and must not enter the compiled table (the graph cache keys on the
    mode): it is folded when the predicate is asked, from the segment bound to the context.
    """

    def _when(request: Any) -> bool:
        return requires_gate(rule, call_view(tool_name, request), gate_state(knowledge_search_tool), autonomy)

    return _when


APPROVAL_NOT_ASKED = (
    "A call of the parked turn needs an approval its card did not ask for; "
    "the run cannot resume on this decision."
)
"""Why a resume fails when the rule gates a call of the parked turn that its card did not show, and
the segment cannot hold that call back (it has no place for calls nobody was asked about)."""

APPROVAL_RULES_CHANGED = "The approval rules changed while the run waited for this decision; start the run again."
"""Why a resume fails when its card was asked under other rules than the ones in force, or carries no stamp of them."""


def _as_shown(when: Any) -> Any:
    """Gate predicate wrapper: the decision of a resumed turn meets the calls its card showed.

    The approval middleware asks the rule again when a parked turn resumes and expects one
    decision per call it then gates, in the order of the calls. The rule can answer
    differently by then: the resuming segment folds its own actor's run-wide grants. Asked
    again, a rejected call ran when the new fold freed it, and a decision met another call
    when the fold gated a different one.

    A call the card showed stays gated, whatever the rule says by now. A call of that turn
    the card did not show stays free while the rule frees it. Where the rule gates it by now,
    nobody was asked about it and the card holds no decision for it: the middleware does not
    count it, the segment holds it back (``KernelDeps.not_asked``), and the call is answered
    without running in the same update as the decision
    (:class:`~inqtrix.agents.kernel.middleware.KernelApprovalMiddleware`), so the model calls
    the tool again and that call asks. Every other call is judged by *when*, or always gated
    without one.
    """

    def _rule(request: Any) -> bool:
        return True if when is None else bool(when(request))

    def _when(request: Any) -> bool:
        from inqtrix.agents.kernel.deps import kernel_deps

        try:
            deps = kernel_deps()
        except RuntimeError:
            deps = None
        shown = getattr(deps, "shown_gate", None)
        # Ids in the form :func:`shown_gate` keeps them.
        call_id = str((getattr(request, "tool_call", None) or {}).get("id"))
        if shown is None or call_id not in shown[0]:
            return _rule(request)
        if call_id in shown[1]:
            return True
        if _rule(request):
            held_back = getattr(deps, "not_asked", None)
            if held_back is None:
                raise RuntimeError(APPROVAL_NOT_ASKED)
            held_back.add(call_id)
        return False

    return _when


def decided_as_shown(config: dict[str, Any] | None) -> dict[str, Any] | None:
    """The gate table as the graph asks it: each entry's predicate behind :func:`_as_shown`.

    :func:`interrupt_config_for` stays the published table of one mode; this is the form the
    approval middleware receives.
    """
    if config is None:
        return None
    return {name: {**entry, "when": _as_shown(entry.get("when"))} for name, entry in config.items()}


def shown_gate(messages: Any, action_requests: Any) -> tuple[frozenset[str], frozenset[str]]:
    """The calls of the parked turn and those its card showed, as tool-call ids.

    The card lists its actions in the order of the turn's calls, so each action is the next
    call with its name and arguments.

    Raises:
        RuntimeError: The parked turn does not hold the calls the card showed; resuming
            would decide calls nobody saw.
    """
    calls = next(
        (list(getattr(message, "tool_calls", None) or []) for message in reversed(list(messages or []))
         if getattr(message, "type", "") == "ai"),
        [],
    )
    shown = list(action_requests or [])
    gated: set[str] = set()
    for call in calls:
        index = len(gated)
        if index < len(shown) and shown[index].get("name") == call.get("name") and shown[index].get("args") == call.get("args"):
            gated.add(str(call.get("id")))
    if len(gated) != len(shown):
        raise RuntimeError("The parked turn does not hold the calls its approval card showed; the run cannot resume.")
    return frozenset(str(call.get("id")) for call in calls), frozenset(gated)


def interrupt_config_for(autonomy: str, catalog: PluginRegistry | None) -> dict[str, Any] | None:
    """The approval middleware's table of the mode *autonomy*: :func:`inqtrix.harness.interrupt_config` with the kernel's condition on every entry.

    Every entry carries the predicate: a call the turn's batch guard holds asks nothing, in every
    mode, and the rule decides the others. ``None`` gates nothing.

    Raises:
        ValueError: *autonomy* is no mode.
    """
    table = interrupt_config(autonomy, catalog)
    if table is None:
        return None
    rules = tool_rules(catalog)
    knowledge_search_tool = tool_of(catalog, KNOWLEDGE_SEARCH)
    return {
        tool_name: {**entry, "when": _asks(tool_name, rules[tool_name], autonomy, knowledge_search_tool)}
        for tool_name, entry in table.items()
    }


class KernelApprovalMiddleware(HumanInTheLoopMiddleware):
    """The approval middleware that answers, in its own update, the calls a resumed turn holds back.

    When a decision resumes a parked turn, the gate predicate holds back a call of that turn
    that the card did not show and that the rule gates by now
    (:func:`decided_as_shown`, ``KernelDeps.not_asked``). The
    segment knows that call; a later segment does not. So the answer to it goes into the same
    state update as the decision, and the checkpoint carries it: when the run parks again
    before its tools run (tool limit, step limit) or the process ends there, the tool node of
    a later segment finds the call answered and never runs it. The calls stay on the
    ``AIMessage``, as the library's own reject answers them.

    The node keeps the library's name: the graph's pinned topology and the checkpoints of runs
    parked before this class existed name it so. Only the awaited hook is the class's own: the
    library's synchronous one decides, and the kernel graph never runs it alone.
    """

    name = HumanInTheLoopMiddleware.__name__
    """The name of its node, which checkpoints and the workflow contract carry."""

    async def aafter_model(
        self, state: dict[str, Any], runtime: Any
    ) -> dict[str, Any] | None:
        update = super().after_model(state, runtime)
        from inqtrix.agents.kernel.deps import kernel_deps

        try:
            held_back = kernel_deps().not_asked
        except RuntimeError:
            return update
        if not held_back:
            return update
        written = list((update or {}).get("messages") or [])
        last_ai = next(
            (message for message in reversed([*(state.get("messages") or []), *written]) if isinstance(message, AIMessage)),
            None,
        )
        if last_ai is None:
            return update
        from langchain_core.messages import ToolMessage

        from inqtrix.agents.kernel.deps import NOT_ASKED_TEXT

        answered = {str(message.tool_call_id) for message in written if isinstance(message, ToolMessage)}
        answers = [
            ToolMessage(content=NOT_ASKED_TEXT, name=call["name"], tool_call_id=call["id"], status="error")
            for call in last_ai.tool_calls or []
            if str(call.get("id")) in held_back and str(call.get("id")) not in answered
        ]
        if not answers:
            return update
        log.info(
            "The resumed turn holds %d call(s) nobody was asked about (%s); answered without running.",
            len(answers),
            ", ".join(sorted({str(answer.name) for answer in answers})),
        )
        return {**(update or {}), "messages": [*written, *answers]}


class KernelChildBatchGuardMiddleware(AgentMiddleware):
    """At most one call per model turn that halts the segment reaches dispatch.

    Each child tool and each call that waits for the user interrupts inside
    its body; two of them dispatched in one segment would trip the
    multi-interrupt guard AFTER both ran — orphaned children burning quota
    behind a crashed parent. :func:`held_calls` keeps at most one of them;
    this guard answers every other one PRE-dispatch with an error
    ToolMessage (pointing at ``delegate_batch`` for a batch of children,
    and at the call that runs now where one waits for the user), so none
    of them ran. The calls stay on the AIMessage: the tool node skips answered
    calls, the HITL middleware's own reject mechanics. The algorithm's
    multi-interrupt RuntimeError stays as the loud backstop for unknown
    future interrupt sources.

    The approval rules ask nothing about the calls this guard holds
    (:func:`held_calls`, ``ToolCallView.runs``), so the guard is the ONE
    answering authority; the already-answered skip below stays as the
    structural double-answer backstop should middleware ordering ever
    change (a second ToolMessage per call id corrupts the transcript
    and providers reject the next model call).
    """

    name = "KernelChildBatchGuardMiddleware"
    """The name of its node, which checkpoints and the workflow contract carry."""

    async def aafter_model(
        self, state: dict[str, Any], runtime: Any
    ) -> dict[str, Any] | None:
        del runtime
        messages = state.get("messages") or []
        last_ai, child_calls = last_turn_child_calls(messages)
        if last_ai is None:
            return None
        # ask_user + child in ONE turn is the same orphan trap as two
        # children: the child submits, then BOTH bodies interrupt. The
        # clarification wins; the child is voided pre-dispatch. So does a
        # second call that waits for the user: both would interrupt.
        held, kept = held_calls(last_ai)
        if not held:
            return None
        ask_turn = kept is not None and kept not in child_calls
        answered: set[str] = set()
        for message in reversed(messages):
            if message is last_ai:
                break
            if getattr(message, "type", "") == "tool":
                answered.add(
                    str(getattr(message, "tool_call_id", "") or "")
                )
        open_calls = [
            call for call in held if call["id"] not in answered
        ]
        if not open_calls:
            return None
        from langchain_core.messages import ToolMessage

        # The calls STAY on the AIMessage — an artificial ToolMessage per
        # call answers them (the tool node skips answered calls), exactly
        # the HITL middleware's reject mechanics. Removing them would
        # leave orphan ToolMessages the next model call rejects.
        corrective = [
            ToolMessage(
                content=_held_text(call, kept, ask_turn, child_calls),
                name=call["name"],
                tool_call_id=call["id"],
                status="error",
            )
            for call in open_calls
        ]
        subject = child_calls or held
        payload = {
            "batch_size": len(subject),
            "tools": sorted({call["name"] for call in subject}),
        }
        log.warning(
            "Kernel child batch guard answered %d halting call(s) of one turn without running "
            "them (%s); kept: %s.",
            len(open_calls),
            ", ".join(sorted(call["name"] for call in open_calls)),
            kept["name"] if kept is not None else "none",
        )
        from inqtrix.agents.kernel.deps import kernel_deps

        try:
            deps = kernel_deps()
        except RuntimeError:
            deps = None
        if deps is not None:
            await deps.aemit(CHILD_BATCH_GUARDED_EVENT, payload)
            # Visible interception (No Silent Fallbacks): a guarded batch
            # flows through the same narration channel as compaction, so
            # the user sees WHY nothing was dispatched. Content-hash id
            # over the answered call ids keeps a replayed segment stable.
            digest = hashlib.sha1(
                ",".join(sorted(call["id"] for call in open_calls)).encode(
                    "utf-8"
                )
            ).hexdigest()[:8]
            await emit_narration(
                deps.aemit,
                narration_id=f"batchguard_{digest}",
                kind="status",
                text=t(
                    {"language": deps.answer_language.code},
                    "kernel_batchguard_ask_first"
                    if ask_turn
                    else "kernel_batchguard_bundled",
                ),
                phase="execution",
                guard=deps.guard_reader_text,
            )
        return {"messages": [last_ai, *corrective]}
