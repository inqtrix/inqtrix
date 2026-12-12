"""The cognitive kernel algorithm.

``mode=agent_kernel`` is the registered agent workflow: an LLM
tool-calling loop on LangChain's agent loop, executed strictly through the
platform seams — same RunService -> queue -> worker path, park/resume
against control rows, the graph awaited on the process loop
(``graph.astream``) with the synchronous model passes on the transition
lane, the agent checkpointer with ``thread_id=run_id``.

Tool surface: the ``ask_user`` tool with a full park/resume round trip,
read tools, policy gates (compiled ``interrupt_on`` variants), canvas
writes, and child runs. The system prompt is built by
``build_agent_kernel_system_prompt``.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import hashlib
import logging
import math
import re
import threading
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator, Mapping
from datetime import datetime, timezone
from functools import partial
from typing import TYPE_CHECKING, Any

from inqtrix import aio

from inqtrix.prompt_language import AnswerLanguage, resolve_answer_language
from inqtrix.constants import REASONING_TIMEOUT
from inqtrix.agents.checkpoint_guard import ensure_checkpoint_restart_safe
from inqtrix.agents.checkpointing import CheckpointTypeBlocked, blocked_checkpoint_types
from inqtrix.agents.clarification import run_clarifications
from inqtrix.harness.contracts.ports import ApprovalNotFound, ApprovalRecord
from inqtrix.agents.kernel.chat_bridge import (
    KERNEL_USAGE_STATE,
    REJECTED_TOOL_ARGUMENTS_FLAG,
    build_tool_chat_model,
    counted_usage_of_message,
)
from inqtrix.agents.document_table import (
    ANALYSIS_TOOL_NAME,
    analysed_documents,
    records_of,
    windows_granted,
)
from inqtrix.agents.context_sources import (
    SourceCoverageLedger,
    coverage_records_from_artifact,
)
from inqtrix.agents.kernel.deps import (
    KernelDeps,
    acall_operation,
    kernel_deps,
    named_tools,
    kernel_policy,
    run_coro,
    set_kernel_deps,
)
from inqtrix.agents.kernel.interrupts import (
    TOOL_APPROVAL_INTERRUPT,
    translate_kernel_interrupt,
)
from inqtrix.harness import (
    UnknownOperation,
    always_gated_tools,
    clip,
    gate_stamp,
    intent_preview,
    operation_of,
    tool_guidance,
    tool_names_by_operation,
    tool_presentations,
    tool_rules,
)
from inqtrix.harness.contracts.errors import AuthorizationRevoked
from inqtrix.harness.contracts.operations import Presentation, PreviewContext
from inqtrix.harness.contracts.ports import CLARIFICATION_INTERRUPT
from inqtrix.harness.contracts.sources import is_run_archive
from inqtrix.harness.contracts.workflows import CHILDREN_INTERRUPT, WorkflowDefinition
from inqtrix.agents.kernel.review_pass import (
    AwaitingReview,
    ModelCall,
    ReviewHost,
    ReviewSubject,
    assess_review,
    findings_activity,
    located_results,
    marked_results,
    report_facts,
    request_review,
    revise_outputs,
    revision_state,
    unapplied_activity,
    unavailable_activity,
    waived_activity,
)
from inqtrix.agents.kernel.projections.children import kernel_child_port
from inqtrix.agents.kernel.tool_host import build_kernel_tools
from inqtrix.agents.kernel.transcript import failed_tool_message
from inqtrix.agents.work_profiles import (
    REVIEW_NODE,
    WORK_RESULT_BUDGET_EXHAUSTED,
    WORK_RESULT_COMPLETED,
    WORK_RESULT_MISSING,
    WORK_RESULT_SCHEMA_INVALID,
    RoleProfile,
    build_work_result,
    handover_answer_language,
    released_pairs,
    render_handover,
    role_source_count,
    resolve_work_profile,
    validate_work_profiles,
)
from inqtrix.agents.limit_contract import (
    LIMIT_CHOICE_CANCEL,
    LIMIT_CHOICE_PARTIAL,
    AgentLimitGate,
    LimitChoice,
    create_or_get_limit_gate,
    disproportionate_budget,
    effective_extended_limit,
    effective_tool_grants,
    knowledge_batch_granted,
    latest_terminal_limit_choice,
    next_extended_limit,
)
from inqtrix.markdown_text import (
    normalize_agent_markdown,
    normalize_writer_markdown,
)
from inqtrix.citation_labels import (
    AGENT_FAMILIES,
    citation_pattern,
    mark_malformed_citations,
)
from inqtrix.agents.narration import emit_narration
from inqtrix.agents.run_outcome import build_outcome, send_outcome
from inqtrix.agents.telemetry import COMPACTION_PURPOSE, model_retry_activity, provider_retry_activity
from inqtrix.agents.skills_runtime import (
    skill_model_pins,
    strictest_requires_plan,
)
from inqtrix.agents.tier_policy import (
    VERIFY_LEVELS,
    resolve_verify_level,
    review_required,
)
from inqtrix.agents.web_execution_policy import derive_web_research_policy
from inqtrix.content.skills import SkillNotFound, model_may_activate
from inqtrix.i18n import t, t_count
from inqtrix.model_routing import (
    describe_resolution,
)
from inqtrix.observability import semconv
from inqtrix.observability.context import bind_purpose, current_purpose
from inqtrix.observability.otel import enrich_current_span
from inqtrix.harness.contracts.model import ModelRequest
from inqtrix.providers.attempts import await_reporting_retries, observe_retries
from inqtrix.providers.gateway import ModelGateway, observe_structured_retries, resolution_event, turn_from_reply
from inqtrix.providers.base import (
    provider_cancel_scope,
)
from inqtrix.urls import normalize_url, scrub_credential_urls
from inqtrix.untrusted_content import neutralize_fence_delimiters
from inqtrix.harness.contracts.events import (
    ACTIVITY_EVENT,
    ANSWER_DRAFT_EVENT,
    APPROVAL_REQUESTED_EVENT,
    ARTIFACT_UPDATED_EVENT,
    CANVAS_CONTEXT_ATTACHED_EVENT,
    CITATION_VALIDATION_EVENT,
    CLARIFICATION_REQUESTED_EVENT,
    LIMIT_DECIDED_EVENT,
    LIMIT_REACHED_EVENT,
    PHASE_CHANGED_EVENT,
    REQUIREMENT_ATTACHED_EVENT,
    TODO_UPDATED_EVENT,
    TOOL_FINISHED_EVENT,
    TOOL_STARTED_EVENT,
    artifact_event_payload,
)

if TYPE_CHECKING:
    from inqtrix.agents.checkpointing import CheckpointerHandle
    from inqtrix.agents.control_ports import AgentControlStore
    from inqtrix.core.context import RunContext, RuntimeContext
    from inqtrix.harness.contracts.results import RunResult, RunRequest, WorkHandover
    from inqtrix.providers.base import ChatTurn
    from inqtrix.settings import AgentPlatformSettings

log = logging.getLogger(__name__)


async def _review_records(control: "AgentControlStore", run_id: str) -> tuple[list[Any], list[Any]]:
    """The run's clarifications and its approvals, as its review reads them in one crossing."""
    return await control.list_clarifications(run_id), await control.list_approvals(run_id)


async def _knowledge_scope_names(
    deps: KernelDeps,
    actions: list[dict[str, Any]],
    presentations: Mapping[str, Presentation],
) -> list[str] | None:
    """Collection names the run's knowledge boundary admits.

    Returns ``None`` when the gate has nothing to do with knowledge,
    or when the catalog cannot be read — an unreadable catalog omits
    the line rather than inventing a name. A call is a knowledge gate
    when its operation declares the run's ``knowledge_scope`` among the
    facts of its card (*presentations*, by tool name); a batch of
    subtasks declares it for a knowledge assignment only, whose children
    search the same boundary.
    """
    from inqtrix.agents.source_policy import BATCH_TOOL_NAME
    from inqtrix.harness import batch_reaches_knowledge

    def reaches_knowledge(action: dict[str, Any]) -> bool:
        shown = presentations.get(str(action.get("tool")))
        if shown is None or "knowledge_scope" not in shown.gate_context:
            return False
        return action.get("tool") != BATCH_TOOL_NAME or batch_reaches_knowledge(action.get("args"))

    if not any(reaches_knowledge(action) for action in actions):
        return None
    if getattr(deps, "plugin_registry", None) is None:
        return None
    try:
        output = await acall_operation(
            deps, "knowledge.collections.list", {}, purpose="approval_scope"
        )
    except AuthorizationRevoked:
        # The read is advisory; a lost authority is not, and ends the run.
        raise
    except Exception:  # noqa: BLE001 - catalog is advisory here
        log.warning(
            "Knowledge scope for approval could not be read; collections are not named "
            "on the gate card."
        )
        return None
    return sorted(
        str(collection.name)
        for collection in getattr(output, "collections", [])
    )


_KERNEL_NODE = "agent_kernel"

_WAITING_STATUS_BY_ORIGIN = {
    CLARIFICATION_INTERRUPT: "waiting_for_input",
    TOOL_APPROVAL_INTERRUPT: "waiting_for_approval",
    CHILDREN_INTERRUPT: "waiting_for_children",
}


#: LangGraph checkpoint durability of every kernel segment. ``"sync"``
#: stores a superstep's checkpoint before the next superstep starts: a
#: tool step always finds the model step that requested it in the stored
#: state, and the loop cannot run ahead of LangGraph's background
#: checkpoint chain. Under the library default ``"async"`` that chain waits
#: on later delta-channel writes inside its own bounded thread pool; with
#: enough fast supersteps every worker waits and the run never ends.
_CHECKPOINT_DURABILITY = "sync"

#: Character cap of a tool-result preview. A result is a raw dump that can
#: carry a whole document body (a read returns the text it read), so it
#: stays tight — the event log must not become a second copy of every
#: artifact.
_RESULT_PREVIEW_LIMIT = 200

def _known_title(deps: KernelDeps, item_id: str) -> str:
    """The title the run knows for *item_id*.

    A reference's title or URL, a search's query, an attached report's title, the title of a
    project document a reference of the run comes from, or the label of a skill the segment's
    catalog offers.
    """
    with deps._evidence_lock:
        reference = deps.evidence_refs.get(item_id)
        if reference is not None:
            title = reference.get("title") or reference.get("url") or ""
            return title if isinstance(title, str) else ""
        search = (deps.web_search_ledger.get("searches") or {}).get(item_id)
        if search is not None:
            query = search.get("query") or ""
            return query if isinstance(query, str) else ""
        document_titles = (
            reference.get("title") for reference in deps.evidence_refs.values() if reference.get("document_id") == item_id
        )
        document_title = next((title for title in document_titles if isinstance(title, str) and title.strip()), "")
    if document_title:
        return document_title
    title = deps.attached_report_titles.get(item_id) or deps.offered_skills.get(item_id, "")
    return title if isinstance(title, str) else ""


def _gate_targets(presentation: Presentation | None, args: Mapping[str, Any], deps: KernelDeps) -> list[str]:
    """What a call names as its targets, for its approval card: every value, uncut.

    The values of the arguments its operation declares (``Presentation.target_args``), in their
    order; a document, report or reference under the title the run knows, anything else as sent.
    """
    if presentation is None:
        return []
    targets: list[str] = []
    for name in presentation.target_args:
        value = args.get(name)
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, str) and item.strip():
                targets.append(_known_title(deps, item) or item)
    return targets


def _row_preview(presentation: Presentation | None, args: dict[str, Any], deps: KernelDeps) -> str:
    """The words a tool's row shows while it runs: its operation's own preview, else its intent argument.

    The run is read only for an operation that names what only the run knows (a title, the
    archive, the reader's language).
    """
    if presentation is None or presentation.preview is None:
        return intent_preview(args)
    context = PreviewContext(
        run_id=deps.run_id,
        language=deps.answer_language.code,
        title_of=lambda item_id: _known_title(deps, item_id),
    )
    return presentation.preview(args, context)


def _row_document_id(presentation: Presentation | None, args: dict[str, Any], deps: KernelDeps) -> str:
    """The document a tool's row names, from the argument its operation declares; an archive id names none."""
    name = presentation.artifact_arg if presentation is not None else ""
    artifact_id = args.get(name) if name else None
    if not isinstance(artifact_id, str) or is_run_archive(artifact_id, deps.run_id):
        return ""
    return artifact_id


_SUPERSTEPS_PER_TOOL_TURN = 8
"""LangGraph super-steps consumed by ONE model turn that calls a tool.

The kernel's ``recursion_limit`` counts super-steps, not model turns, and
every middleware hook is its own graph node: ``before_model`` (skill
inputs, sufficiency) -> model -> ``after_model`` (child-batch guard, tool
budget, todo, and HITL when the policy gates) -> the tool node. Measured
against the compiled production graph: 8 per tool turn in every
conversational policy variant, because each of them gates
``propose_editor_patch`` and so carries the HITL node, which costs one
super-step per turn. A role graph compiles without it and without the
todo planner and spends two less per turn, so a role ceiling priced with
this constant errs on the safe side.

Budgets below are expressed as TOOL TURNS multiplied by this constant,
so the ceilings say what they mean. ``tests/agents/
test_harness_kernel_contract.py::test_supersteps_per_tool_turn_is_pinned``
measures the compiled graph and fails when a middleware change makes this
value wrong — the number is derived, never guessed (the sufficiency
middleware raised it from 7 to 8 exactly this way)."""

def _todo_in_progress_index(todos: list[Any]) -> int | None:
    """Index of the first ``in_progress`` item — ONE rule for the list the
    graph reports and the list a turn's ``write_todos`` call carries."""
    return next(
        (
            index
            for index, item in enumerate(todos)
            if isinstance(item, dict)
            and str(item.get("status", "")) == "in_progress"
        ),
        None,
    )


_ANSWER_TURN_SUPERSTEPS = 8
"""Super-steps of the bare final answer turn (measured alongside the
per-tool-turn price; the answer turn carries the graph's entry and exit
but no tool node, so it costs as much as a tool turn). A ceiling formula
is always ``_ANSWER_TURN_SUPERSTEPS + turns * _SUPERSTEPS_PER_TOOL_TURN``
— pinned by the same contract test."""

_SCHNELL_TOOL_TURNS = 3
"""Tool turns the ``schnell`` tier may spend BESIDE the answer turn:
the ONE published ``web_instant`` call, one knowledge/todo turn (both
allowed in schnell), and one slack turn for a failed or blocked call.
The tier publishes ``web_instant_budget=1``; a clamp that cannot afford
that call plus the answer would make every schnell tool run a
guaranteed ``GraphRecursionError`` (published != enforced) — the
pre-recalibration literal ``8`` did exactly that."""

_SCHNELL_READ_TURNS = 8
"""Read-only turns the ``schnell`` clamp affords ON TOP of
:data:`_SCHNELL_TOOL_TURNS`: reads of evidence the session already
retained (``read_evidence``: one index call plus one call per selected
reference), canvas documents, attached reports and the windows of a named
document. A document of 60,000 characters takes four windows, and citing it
and writing the memo take turns of their own. Together with the tool turns
and the answer this makes twelve model calls. Reads cost no source budget
and are bounded here, so the clamp keeps the tier's search cost class (the
source budgets of the tier table) while affording them."""

def _emit_kernel_model_retry(
    deps: KernelDeps,
    node: str,
    notice: dict[str, Any],
) -> None:
    """Emit one Kernel model retry through the shared activity channel."""
    deps.emit(
        ACTIVITY_EVENT,
        model_retry_activity(
            notice,
            node=node,
            language=deps.answer_language.code,
        ),
    )


async def _kernel_chat(messages: Any, *, tools: Any = None, tool_choice: Any = None) -> "ChatTurn":
    """One model turn of the kernel through the run's gateway, awaited on the process loop.

    The compiled kernel graph is shared across runs and stacks, so the gateway, the route and the
    purpose of a call come from the segment's deps at call time. The model-call boundary is the
    kernel's abort chokepoint (cancel event, source authority, token budget); usage booking happens
    once via the bridge's ``usage_hook``.
    """
    deps = kernel_deps()
    await deps.acheck_abort()
    bound_purpose = current_purpose()
    purpose = (
        # A compaction summary inside a kernel turn keeps its own
        # purpose, so it is billed and traced as what it is.
        bound_purpose.purpose
        if bound_purpose is not None
        and bound_purpose.purpose == COMPACTION_PURPOSE
        # A role's model turns carry the purpose of its routing node, so
        # the review stays findable (and billed) as the review it is.
        else deps.work_profile.routing_node
        if deps.work_profile is not None
        else _KERNEL_NODE
    )
    route = deps.model_route
    if purpose != route.purpose:
        # The summary runs on the segment's model and asks for no
        # verbosity: no reader ever sees it as prose.
        route = dataclasses.replace(route, purpose=purpose, verbosity="")
    request = ModelRequest(route=route, messages=messages, tools=tools or (), tool_choice=tool_choice)
    with observe_retries("model") as retries, bind_purpose(purpose):
        reply = await await_reporting_retries(
            deps.model_gateway.invoke(request),
            retries,
            lambda notice: deps.aemit(
                ACTIVITY_EVENT, model_retry_activity(notice, node=purpose, language=deps.answer_language.code)
            ),
        )
    return turn_from_reply(reply)


def _review_model_call(deps: KernelDeps) -> ModelCall:
    """The review call's own routing — the review node, the user's choice.

    The run's gateway holds the request's and the skill's selection BEFORE
    the Deep effort elevation, and ``model_routing`` states for this node
    that the review follows the selected model and effort while the
    kernel's automatic increase stays local to the reasoning loop and the
    revision.
    """
    route = deps.model_gateway.route(REVIEW_NODE)
    deps.emit("inqtrix.node.model_resolution", resolution_event(route))
    return ModelCall(REVIEW_NODE, route.model or None, route.effort or None, route.context_trigger or 0)


def _kernel_review_report(
    facts: Mapping[str, Any], *, by_cancel: bool
) -> dict[str, Any]:
    """This segment's review in the review-report shape the record reads.

    The shape :func:`~inqtrix.agents.run_outcome.build_outcome` reads
    (``critic`` beside ``last_review``), built by
    :func:`~inqtrix.agents.kernel.review_pass.report_facts`; a kernel run
    reviews once. A located finding no revision decided is named by the exit
    that stopped it: ``cancelled`` when a cancel did (*by_cancel*),
    ``revision_error`` when an error did. The statements are counted on the texts the segment
    delivers (``facts["outputs"]``).
    """
    assessment = facts.get("assessment")
    if assessment is None:
        return {"last_review": dict(facts["last_review"])} if facts.get("last_review") else {}
    settled = list(facts["results"])
    decided = {result.finding_id for result in settled}
    unsettled = (
        located_results(assessment, "cancelled")
        if by_cancel
        else located_results(assessment, "revision_error")
    )
    results = [*settled, *(result for result in unsettled if result.finding_id not in decided)]
    return {
        "critic": {
            "round": 1,
            **report_facts(
                assessment,
                results,
                revision=revision_state(results),
                language=facts["language"],
                outputs=facts.get("outputs"),
            ),
        },
        "last_review": dict(facts["last_review"]),
    }


def _written_outputs(
    outputs: Mapping[str, str], revised: Mapping[str, str], written: Collection[str]
) -> dict[str, str]:
    """The texts a segment delivers once its revision is written: the revised
    answer and every canvas the revision wrote; every other canvas as the
    review read it, since an unchanged canvas is not written again."""
    return {
        **outputs,
        "chat": revised["chat"],
        **{artifact_id: revised[artifact_id] for artifact_id in written},
    }


async def _send_kernel_outcome(
    deps: KernelDeps, *, final: str, by_cancel: bool = False
) -> None:
    """Send this segment's outcome record (:mod:`inqtrix.agents.run_outcome`), once.

    ``final`` is the kernel's decision at this exit; *by_cancel* says a
    cancel stopped the segment (:func:`_kernel_review_report`). A role run
    sends none: it is a child run whose record would cross to its parent.
    The flag keeps a later exit of the same segment (an error after the
    record, a failed checkpoint delete) from sending a second one; a
    redelivered segment may send it again under the same ``outcome_id``,
    and readers take the last.
    """
    if deps.work_profile is not None or deps.outcome_sent:
        return
    deps.outcome_sent = True
    await send_outcome(
        deps.aemit,
        lambda: {
            **_kernel_review_report(deps.review_facts, by_cancel=by_cancel),
            "language": _answer_language(deps),
        },
        run_id=deps.run_id,
        final=final,
        guard_for=lambda _values: deps.guard_reader_text,
    )


def _catalog_text(text: str) -> str:
    """*text* as one stretch of a skill's catalog line: every run of
    whitespace, line breaks included, becomes one space, and no fence
    delimiter survives."""
    return neutralize_fence_delimiters(" ".join(text.split()))


def _answer_language(deps: KernelDeps) -> str:
    """The language of the run's answer: the one its review narration and
    its outcome record speak."""
    return deps.answer_language.code or ""


async def _review_line(deps: KernelDeps, text: str, *, final: bool) -> None:
    """The review pass's one transcript line; a line still in progress stays open until a final one."""
    deps.review_line_open = not final
    await emit_narration(
        deps.aemit,
        narration_id="kernel_deep_review",
        kind="synthesis",
        phase="execution",
        text=t({"language": deps.answer_language.code}, "kernel_review_prefix", text=text),
        final=final,
        guard=deps.guard_reader_text,
    )


async def close_open_calls(deps: KernelDeps) -> None:
    """End every call the stopped segment started and did not end, once, and its open review line.

    A call whose operation is not idempotent may have taken effect before the
    stop and ends ``outcome_unknown``; any other ends ``cancelled``, the kernel's
    own tools among them. The checkpoint keeps no result for these calls: the
    durable end event is their record. A review line still in progress ends
    naming the stop: after a reload the reader replays the stored events only.
    """
    for invocation_id, tool in list(deps.emitted_tool_start_ids.items()):
        if invocation_id in deps.emitted_tool_finish_ids:
            continue
        deps.emitted_tool_finish_ids.add(invocation_id)
        await deps.aemit(
            TOOL_FINISHED_EVENT,
            {
                "tool": tool,
                "tool_call_id": invocation_id,
                "invocation_id": invocation_id,
                "status": "cancelled" if _idempotent_tool(deps, tool) else "outcome_unknown",
                "result_preview": "",
            },
        )
    if deps.review_line_open:
        await _review_line(
            deps, t({"language": deps.answer_language.code}, "kernel_review_stopped"), final=True
        )


async def _send_stopped_outcome(deps: KernelDeps, final: str) -> None:
    """The record of a run its stop or its token budget ended, with the frame's ``final``."""
    await _send_kernel_outcome(deps, final=final, by_cancel=True)


def _idempotent_tool(deps: KernelDeps, tool: str) -> bool:
    """Whether a call of *tool* may run again without a second effect."""
    if deps.plugin_registry is None:
        return True
    try:
        return deps.plugin_registry.operation_for_tool(tool).idempotent
    except UnknownOperation:
        return True


async def _with_outcome_on_failure(
    deps: KernelDeps, call: Callable[[], Awaitable["RunResult"]]
) -> "RunResult":
    """Run one exit path of a segment; an error leaving it still sends the record.

    A stop goes on untouched: the segment's frame sends its record before the
    run's terminal write. Any other error reads as ``failed`` and goes on
    unchanged.
    """
    from inqtrix.exceptions import AgentCancelled

    try:
        return await call()
    except AgentCancelled:
        raise
    except Exception:
        await _send_kernel_outcome(deps, final="failed")
        raise


class KernelAgentAlgorithm:
    """The conversational kernel over the platform seams.

    Args:
        control_store: Clarification/approval rows (park truth).
        checkpointer: The checkpointer handle; REQUIRED — the kernel
            never registers without one (container gate).
        platform: Server-side agent limits (never prompted).
        model_tools: The tools generated from their operations, by name, as the
            composition root built them.
        turn_middleware: The plugins' steps before every model turn, as the
            composition root built them from their turn hooks.
        plugin_registry: The frozen catalog of the plugins' operations; ``None``
            degrades every operation tool to
            a visible not-available result.
        permission_service: Resolves the owner's visibility context per
            segment (the agent's tools see exactly what its OWNER
            sees); ``None`` keeps the historical unscoped view of the
            anonymous/static modes.
        run_service: Where the child tools read their children (research
            and knowledge children, roles); ``None`` degrades the child
            tools to a visible not-available result.
        resolver: Builds child ``ResolvedAgentContext``s; required
            together with *run_service*.
        child_ports: The host's factory of the child-run port of one
            parent run; required together with *run_service*.
        interaction_ports: The host's factory of the interaction port of
            one run, over its control store; ``None`` leaves questions to the
            user unavailable, visibly.
    """

    def __init__(
        self,
        *,
        control_store: "AgentControlStore",
        checkpointer: "CheckpointerHandle",
        platform: "AgentPlatformSettings",
        plugin_registry: Any = None,
        model_tools: Any = None,
        turn_middleware: Any = (),
        tool_catalog: Any = None,
        segment_opener: Any = None,
        run_service: Any = None,
        resolver: Any = None,
        child_ports: Any = None,
        interaction_ports: Any = None,
        skill_service: Any = None,
        agent_memory_service: Any = None,
        source_service: Any = None,
    ) -> None:
        self._control = control_store
        self._checkpointer = checkpointer
        self._platform = platform
        self._plugins = plugin_registry
        # The tools generated from their operations, by name; the composition root builds them.
        self._model_tools = dict(model_tools or {})
        self._turn_middleware = tuple(turn_middleware)
        # The catalog that declares those tools, built or not: their approval rules stand in it.
        self._tool_catalog = tool_catalog
        # How each tool's row shows: its preview and the document it names.
        self._presentations = tool_presentations(tool_catalog)
        unruled = sorted(set(self._model_tools) - set(tool_rules(tool_catalog)))
        if unruled:
            # A tool without its rule would run ungated in every mode.
            raise ValueError(
                f"No approval rule for the generated tools {unruled}: the kernel needs the catalog that declares them."
            )
        # The host builds each segment's frozen context and resolves its
        # subjects once; the kernel never resolves a visibility itself.
        self._segment_opener = segment_opener
        self._run_service = run_service
        self._resolver = resolver
        self._child_ports = child_ports
        self._interaction_ports = interaction_ports
        self._skill_service = skill_service
        self._sources = source_service
        # The platform's ONE long-term memory service: one memory stack,
        # opt-in per user, never evidentiary.
        self._memory = agent_memory_service
        # One compiled graph per policy: interrupt_on is compile-time
        # and the policy is fixed per run.
        self._graphs: dict[tuple[str, str, str, int, str, str], Any] = {}
        # The digest of the gates per autonomy mode; the catalog is frozen, so each is computed once.
        self._gate_stamps: dict[str, str] = {}
        self._graph_lock = threading.Lock()
        validate_work_profiles(
            str(getattr(tool, "name", "")) for tool in build_kernel_tools(self._model_tools)
        )

    # -- execution --------------------------------------------------------- #

    async def run(
        self,
        request: "RunRequest",
        *,
        runtime: "RuntimeContext",
        context: "RunContext",
    ) -> "RunResult":
        """Execute or RESUME one kernel run (segment-aware) on the process loop.

        The run's cancel probe is bound here, once for every provider call of
        the run: model turns, review passes and tool calls (the transition lane
        copies this context), so a cancelled run ends the call it waits for.
        """
        probe = (
            context.cancel_token.is_set if context.cancel_token is not None else None
        )
        with provider_cancel_scope(probe):
            return await self._run_in_cancel_scope(request, runtime=runtime, context=context)

    async def _run_in_cancel_scope(
        self,
        request: "RunRequest",
        *,
        runtime: "RuntimeContext",
        context: "RunContext",
    ) -> "RunResult":
        """The kernel run behind :meth:`run`, inside the run's cancel scope."""

        if context.run_id is None or context.park is None:
            raise RuntimeError(
                ("agent_kernel runs only through /v1/runs (parking support and run_id "
                "required).")
            )
        llm = context.providers.llm
        run_id = context.run_id
        autonomy = (
            request.autonomy or self._platform.default_autonomy
        ).strip() or "balanced"
        depth = context.agent_settings.depth
        profile = resolve_work_profile(request.work_profile)
        if profile is not None and request.handover is None:
            raise RuntimeError(
                f"Role run '{profile.name}' has no handover; refusing to run "
                "it as a conversation."
            )
        if self._segment_opener is None:
            raise RuntimeError(
                "agent_kernel needs the host's segment opener; the composition root wires it."
            )
        opened = await self._segment_opener.aopen(context, request)
        skill_records = await self._load_request_skills(
            request, context, visible_to=opened.visible_to
        )
        pin_tier, pin_effort = skill_model_pins(skill_records)
        deps = await self._build_deps(
            run_id,
            llm,
            context,
            request,
            opened=opened,
            pin_tier=pin_tier,
            pin_effort=pin_effort,
            depth=depth,
            node=profile.routing_node if profile is not None else _KERNEL_NODE,
        )
        if not llm.supports_tool_calls(model=deps.model):
            # The run's own model decides, not the provider's default: a stack may
            # offer a model its adapter cannot run the kernel on. Fail loudly before
            # any call, never degrade to a tool-less loop.
            raise RuntimeError(
                f"The model {deps.model!r} does not support native tool calling; "
                "mode=agent_kernel is unavailable for it."
            )
        # The frame books the segment's spend however the body ends; after a
        # stop it also ends the open calls and sends the run's record.
        closing = context.segment.closing
        closing.usage = lambda: dict(deps.usage)
        closing.open_calls = partial(close_open_calls, deps)
        closing.outcome_record = partial(_send_stopped_outcome, deps)
        deps.depth = depth
        deps.tool_attempts = dict(opened.tool_attempts)
        deps.work_profile = profile
        deps.released_sources = released_pairs(request.handover)
        deps.question = scrub_credential_urls(request.question)
        deps.request_user_text = _request_user_text(request)
        deps.report_requirement = request.report_requirement or ""
        deps.report_rules = tuple(request.report_rules)
        deps.session_id = request.session_id or ""
        deps.run_service = self._run_service
        deps.resolver = self._resolver
        deps.child_ports = self._child_ports
        deps.interaction_ports = self._interaction_ports
        deps.principal = context.principal
        deps.autonomy = autonomy
        deps.skill_service = self._skill_service
        deps.stack_name = getattr(context, "stack_name", "") or ""
        await self._resolve_memory(deps, context)
        from inqtrix.agents.source_policy import effective_source_policy

        deps.source_policy = effective_source_policy(request.source_policy)
        # The submitted scope's provenance rides the durable request, so
        # a resumed segment reads the same intent.
        deps.knowledge_scope_explicit = bool(
            request.knowledge_filters.get("explicit")
        )
        deps.knowledge_scope = request.knowledge_filters.get("scope") or None
        tier = getattr(context.agent_settings, "agent_tier", "") or ""
        research_policy = derive_web_research_policy(
            depth=depth,
            tier=tier or None,
        )
        deps.tier = tier
        # The review gate reads the PUBLISHED level, not the depth flag:
        # a Stufe maps onto depth for budgets, and everything below
        # "tief" maps onto "normal" — reading depth would silently waive
        # the review the Stufe table promises. A request without a Stufe
        # keeps the legacy meaning of depth.
        deps.verify_level = resolve_verify_level(
            tier, legacy="standard" if depth == "deep" else "labels"
        )
        deps.web_research_profile = research_policy.profile
        await deps.hydrate_evidence()
        if profile is not None and request.handover.evidence_run_id:
            # The released ledger, re-authorized at every segment start.
            await deps.hydrate_evidence(request.handover.evidence_run_id)
        for record in skill_records:
            deps.activate_skill(record)
        deps.attached_skills = tuple(skill_records)
        if autonomy == "autonomous" and (
            strictest_requires_plan(deps.skills) == "always"
        ):
            # The kernel has no plan phase — `requires_plan: always`
            # (the one lever a skill author has to force human review)
            # maps onto the gated policy variant instead of silently
            # no-opping in Auto. Deterministic per segment: derived
            # from the persisted request skills, so every resume picks
            # the same compiled graph.
            log.info(
                "Run %s: a skill with requires_plan=always enforces the standard "
                "approval mode (autonomous -> balanced).",
                run_id,
            )
            autonomy = "balanced"
            deps.autonomy = autonomy
        (
            base_tool_limit,
            tool_ceiling,
            base_step_limit,
            step_ceiling,
        ) = configured_kernel_limits(
            self._platform,
            depth=depth,
            tier=tier,
            # Role-ness stays the profile's decision, exactly as before; the
            # handover only says how big the work is. A run without a profile
            # never derives a role budget even if a handover rode along.
            handover=request.handover if profile is not None else None,
        )
        deps.tool_call_ceiling = tool_ceiling
        deps.tool_call_limit = await effective_extended_limit(
            self._control,
            run_id=run_id,
            kind="tool_calls",
            base=base_tool_limit,
            ceiling=tool_ceiling,
        )
        deps.step_ceiling = step_ceiling
        deps.step_limit = await effective_extended_limit(
            self._control,
            run_id=run_id,
            kind="steps",
            base=base_step_limit,
            ceiling=step_ceiling,
        )
        # Run-wide tool grants fold like the limits above — durable
        # decision rows re-read at every segment start. They take effect
        # ONLY in the balanced mode table (strict stays per-call), so the
        # snapshot never advertises a grant that has no gating effect.
        deps.tool_grants = (
            await effective_tool_grants(
                self._control, run_id=run_id,
                decided_by=_segment_actor_id(context),
                always_gated=always_gated_tools(self._tool_catalog),
            )
            if autonomy == "balanced"
            else frozenset()
        )
        deps.knowledge_batch_granted = autonomy == "balanced" and await knowledge_batch_granted(
            self._control, run_id=run_id,
            decided_by=_segment_actor_id(context),
        )
        graph = self._compiled_graph(
            autonomy,
            source_policy=deps.source_policy,
            max_tool_calls=deps.tool_call_limit,
            profile=profile,
        )
        result_calls = _result_call_names(profile)
        state_config = {"configurable": {"thread_id": run_id}}
        with blocked_checkpoint_types() as blocked:
            existing = await graph.aget_state(state_config)
        if blocked:
            # Raw data where the state expects objects: resuming would act on
            # a checkpoint that is not the one the run wrote.
            raise CheckpointTypeBlocked()
        # The run's thread ends with the segment that ends the run, after its
        # terminal write: a park keeps it, and so does a lost claim.
        context.segment.closing.close_thread = partial(
            self._close_thread, deps, graph, state_config, role=profile is not None
        )
        deps.hydrate_source_receipts(existing)
        await deps.acheck_abort()
        deps.prior_usage = _checkpointed_usage(existing)
        deps.tool_use_counts = _checkpointed_tool_use_counts(existing)
        deps.web_searches = _checkpointed_web_searches(existing)
        deps.knowledge_searches = _checkpointed_knowledge_searches(existing)
        deps.source_coverage = _checkpointed_source_coverage(existing)
        _hydrate_document_analyses(deps, existing)
        deps.tool_calls_used = _checkpointed_tool_call_count(
            existing, uncounted=result_calls
        )
        (
            deps.emitted_tool_start_ids,
            deps.emitted_tool_finish_ids,
        ) = _checkpointed_tool_event_ids(existing)
        deps.checkpointed_steps = _checkpointed_steps(existing)
        loaded = await self._reactivate_loaded_skills(deps, existing)
        if loaded:
            # Where another editor continues the run, the probe rechecks the
            # loaded skills for the owner at every safepoint.
            context.segment.note_loaded_skills(loaded)
        _recover_clarified_answers(deps, existing)
        _reactivate_editor_read_receipts(deps, existing)

        terminal_limit = await latest_terminal_limit_choice(self._control, run_id=run_id)
        if terminal_limit is not None:
            gate, choice, record = terminal_limit
            return await _with_outcome_on_failure(
                deps,
                lambda: self._apply_terminal_limit_choice(
                    request,
                    deps,
                    gate=gate,
                    choice=choice,
                    clarification_id=record.clarification_id,
                    transcript_state=existing,
                ),
            )

        remaining_steps = deps.step_limit - deps.checkpointed_steps
        if remaining_steps <= 0 and bool(getattr(existing, "next", ())):
            if profile is not None:
                return await self._role_result(
                    request, deps, profile, existing,
                    status=WORK_RESULT_BUDGET_EXHAUSTED,
                    detail="The role reached its step limit.",
                )
            gate = AgentLimitGate(
                kind="steps",
                current=deps.step_limit,
                proposed=next_extended_limit(
                    current=deps.step_limit,
                    ceiling=deps.step_ceiling,
                ),
                ceiling=deps.step_ceiling,
                used=deps.checkpointed_steps,
            )
            return await self._park_for_limit(request, context, deps, gate=gate)

        config = {
            "configurable": {"thread_id": run_id},
            # LangGraph applies this bound to one invocation. Subtracting
            # the checkpoint's cumulative step coordinate turns it into the
            # published run-wide allowance across approvals and resumes.
            "recursion_limit": max(1, remaining_steps),
        }
        graph_input = await self._graph_input(request, run_id, existing, deps)

        from inqtrix.exceptions import AgentCancelled, AgentTokenBudgetExceeded

        def execution_snapshot() -> dict[str, Any]:
            # Built at EMISSION time so tool-boundary snapshots carry the
            # counters as they stand after the boundary, not as they stood
            # when the segment started.
            return _asserted_execution_snapshot({
                "current_node": _KERNEL_NODE,
                "phase": "execution",
                "execution": self._execution_payload(
                    request, deps, consent_reason=_kernel_consent_reason(deps)
                ),
            })

        await deps.aemit(
            PHASE_CHANGED_EVENT,
            {
                "phase": "execution",
                "previous_phase": "",
                "snapshot": execution_snapshot(),
            },
        )
        set_kernel_deps(deps)
        try:
            with observe_structured_retries(
                lambda node, notice: _emit_kernel_model_retry(
                    deps, node, notice
                )
            ):
                interrupts: list[Any] = []
                # Closed on every exit, so a stopped segment never leaves the
                # graph's generator for the garbage collector to finish.
                async with contextlib.aclosing(
                    graph.astream(
                        graph_input,
                        config=config,
                        stream_mode="updates",
                        durability=_CHECKPOINT_DURABILITY,
                    )
                ) as updates:
                    async for update in updates:
                        if isinstance(update, dict):
                            interrupts.extend(
                                await _observe_update(deps, update, execution_snapshot, self._presentations)
                            )
        except AgentTokenBudgetExceeded:
            # The budget stop at the model boundary: the kernel names the limit, the
            # frame ends the run with its spend, its outcome and its thread (a stop of
            # the run takes the same way without this report).
            token_used = sum(deps.run_usage().values())
            token_payload = {
                "kind": "tokens",
                "used": max(0, token_used),
                "limit": deps.token_budget,
                "ceiling": deps.token_budget,
                "extendable": False,
                "recoverable": False,
                "reason": "operator_ceiling_exactly_once_required",
                "state": "failed_at_model_boundary",
            }
            await deps.aemit(LIMIT_REACHED_EVENT, token_payload)
            await emit_narration(
                deps.aemit,
                narration_id=f"n-limit-tokens-{deps.run_id[-12:]}",
                kind="limit",
                text=t(
                    {"language": deps.answer_language.code},
                    "agent_limit_tokens_narration",
                ),
                phase="execution",
                guard=deps.guard_reader_text,
            )
            raise
        except AgentCancelled:
            # A stop the segment saw itself: the frame ends the run.
            raise
        except Exception as exc:
            # Both loop ceilings stop at checkpoint-safe boundaries. They
            # therefore reuse the native clarification wait/resume contract
            # instead of becoming a generic failure or a silent partial.
            from langgraph.errors import GraphRecursionError

            from inqtrix.agents.kernel.middleware import (
                KernelToolBudgetExceeded,
            )

            if profile is not None:
                from langchain.agents.structured_output import (
                    StructuredOutputValidationError,
                )

                from inqtrix.execution_failures import safe_failure_detail

                # A role never parks at the user: its limits and an
                # unrepairable result are outcomes the parent reads.
                failed = (
                    WORK_RESULT_BUDGET_EXHAUSTED
                    if isinstance(exc, (GraphRecursionError, KernelToolBudgetExceeded))
                    else WORK_RESULT_SCHEMA_INVALID
                    if isinstance(exc, StructuredOutputValidationError)
                    else ""
                )
                if failed:
                    log.warning(
                        "Role run %s (%s) ended without a usable result: %s.",
                        run_id, profile.name, failed,
                    )
                    return await self._role_result(
                        request, deps, profile, await graph.aget_state(state_config),
                        status=failed, detail=safe_failure_detail(exc),
                    )
            if isinstance(exc, GraphRecursionError):
                stopped = await graph.aget_state(state_config)
                deps.checkpointed_steps = max(
                    deps.step_limit, _checkpointed_steps(stopped)
                )
                return await self._park_for_limit(
                    request,
                    context,
                    deps,
                    gate=AgentLimitGate(
                        kind="steps",
                        current=deps.step_limit,
                        proposed=next_extended_limit(
                            current=deps.step_limit,
                            ceiling=deps.step_ceiling,
                        ),
                        ceiling=deps.step_ceiling,
                        used=deps.checkpointed_steps,
                    ),
                )
            if isinstance(exc, KernelToolBudgetExceeded):
                deps.tool_calls_used = max(
                    0, exc.attempted - exc.batch_size
                )
                return await self._park_for_limit(
                    request,
                    context,
                    deps,
                    gate=AgentLimitGate(
                        kind="tool_calls",
                        current=deps.tool_call_limit,
                        proposed=next_extended_limit(
                            current=deps.tool_call_limit,
                            ceiling=deps.tool_call_ceiling,
                            required=exc.attempted,
                        ),
                        ceiling=deps.tool_call_ceiling,
                        used=deps.tool_calls_used,
                    ),
                )
            from inqtrix.agents.kernel.transcript import archive_checkpoint

            await archive_checkpoint(deps, lambda: graph.aget_state(state_config), required=False)
            # The graph failed on its own: the record says so, and the
            # original error goes on.
            await _send_kernel_outcome(deps, final="failed")
            raise
        finally:
            set_kernel_deps(None)

        # Every decision after the loop sends the segment's outcome record
        # once: the normal end at its own place, any error leaving the
        # post-loop through this handler, a stop through the segment's frame.
        # A park and a role result send none.
        return await _with_outcome_on_failure(
            deps,
            lambda: self._conversation_post_loop(
                request, context, deps, graph, config, state_config, interrupts, profile
            ),
        )

    async def _conversation_post_loop(
        self,
        request: "RunRequest",
        context: "RunContext",
        deps: KernelDeps,
        graph: Any,
        config: dict[str, Any],
        state_config: dict[str, Any],
        interrupts: list[Any],
        profile: RoleProfile | None,
    ) -> "RunResult":
        """Finish one segment after its loop: park, role result, or the
        reviewed answer.

        ``AwaitingReview`` parks here and never leaves it; a stop during the
        review goes on to the segment's frame, which ends the run.
        """
        from inqtrix.harness.contracts.results import RunResult

        run_id = deps.run_id

        if interrupts:
            if len(interrupts) > 1:
                # Parallel gates have no defined resume mapping yet —
                # parking would strand the run half-answered (loud
                # failure is safer than an undefined resume).
                raise RuntimeError(
                    ("Multiple parallel kernel interrupts in one segment are not "
                    "supported.")
                )
            origin, payload = translate_kernel_interrupt(
                interrupts[0].value
            )
            if origin == TOOL_APPROVAL_INTERRUPT:
                await self._ensure_tool_approval(
                    run_id,
                    deps,
                    interrupt_id=str(interrupts[0].id),
                    payload=payload,
                )
            await context.park(_WAITING_STATUS_BY_ORIGIN[origin])
            return self._parked_result(request, deps)

        state = await graph.aget_state(config)
        if profile is not None:
            return await self._role_result(request, deps, profile, state)
        deps.checkpointed_steps = _checkpointed_steps(state)
        deps.tool_calls_used = _checkpointed_tool_call_count(state)
        answer = _final_answer(state.values.get("messages") or [])
        if not answer:
            from inqtrix.agents.kernel.transcript import archive_checkpoint

            await archive_checkpoint(deps, state)
            raise RuntimeError(
                ("The kernel finished without answer text (finish without an AI "
                "message).")
            )
        canvases = await self._current_run_canvases(deps)
        deps.effective_response_form = "canvas" if canvases else "chat"
        if deps.verify_level not in VERIFY_LEVELS:
            raise RuntimeError(
                "The kernel segment reached the review gate without a "
                f"resolved report-quality level (got {deps.verify_level!r}); "
                "an unresolved level must not read as 'nothing to verify'."
            )
        if review_required(deps.verify_level):
            draft = answer

            def review() -> str:
                # The review's model calls are synchronous: the whole pass
                # runs on the transition lane.
                with observe_structured_retries(
                    lambda node, notice: _emit_kernel_model_retry(
                        deps, node, notice
                    )
                ):
                    # Inside the review's lane: a stop during the draft's
                    # citation check ends the run like a stop in the review.
                    _show_answer_draft(deps, draft)
                    return self._deep_verify(
                        deps,
                        request,
                        draft,
                        canvases,
                        messages=list(state.values.get("messages") or []),
                    )

            # The checkpoint goes only after the run's terminal write: a
            # redelivered segment that died inside the verify pass finds it.
            try:
                answer = await aio.run_legacy_segment(review)
            except AwaitingReview:
                # Slot-free wait, woken by the child's terminal write. The
                # thread is finished, so the resumed segment re-enters this
                # post-loop without a model turn and finds the child again.
                await context.park("waiting_for_children")
                return self._parked_result(request, deps)
        else:
            # A Stufe that verifies nothing is the published contract,
            # not a fallback — it says so instead of leaving the run's
            # review state to be guessed from an absence, in the activity
            # and in the outcome record. A request without a Stufe skips
            # the review by its legacy depth rule: no Stufe waived it, so
            # its record reads ``not_run``.
            if deps.tier:
                deps.review_facts = {"last_review": {"status": "waived", "round": 0}}
            await deps.aemit(
                ACTIVITY_EVENT,
                waived_activity(
                    deps.verify_level,
                    tier=deps.tier,
                    language=_answer_language(deps),
                ),
            )
        # A repair is a synchronous model call: the check runs on the transition lane.
        answer = await aio.run_legacy_segment(
            partial(_validate_kernel_answer_citations, deps, answer, list(deps.evidence_refs.values()))
        )
        if "outputs" in deps.review_facts:
            # The record counts the statements of the answer as published.
            deps.review_facts["outputs"]["chat"] = answer
        answer_claim_bindings: list[dict[str, Any]] = []
        # Answer-artifact persistence belongs to the native RunService
        # publisher.  The kernel returns the post-verify Markdown and its
        # reference state; publication begins only after this algorithm has
        # completed, so no client can observe the final body before streaming.
        await aio.run_legacy_segment(partial(_stage_kernel_memory, deps, answer))
        from inqtrix.agents.kernel.transcript import archive_checkpoint

        await archive_checkpoint(deps, state)
        # After everything that can still fail the run; the checkpoint goes
        # at the end of the segment, after the run's terminal write.
        await _send_kernel_outcome(deps, final="completed")
        await deps.aemit(
            PHASE_CHANGED_EVENT,
            {
                "phase": "done",
                "previous_phase": "execution",
                "snapshot": {
                    "current_node": _KERNEL_NODE,
                    "phase": "done",
                    "execution": self._execution_payload(
                        request, deps, consent_reason=_kernel_consent_reason(deps)
                    ),
                },
            },
        )
        # The surfaced reference list follows the answer's citations
        # (cited-only, basis fallback via _result_references).  The central
        # publisher persists this exact exported projection on the answer
        # artifact. all/allowed_citations stay the FULL ledger URLs: they are
        # source-ordering inputs, not the user-facing reference list.
        report_references = _result_references(
            answer,
            list(deps.evidence_refs.values()),
            basis=deps.gathered_reference_ids,
        )
        return RunResult(
            answer=answer,
            raw={
                "answer": answer,
                "usage": dict(deps.usage),
                "result_state": {
                    "usage_total": deps.run_usage(),
                    "answer": answer,
                    "cancelled": False,
                    "report_references": report_references,
                    "answer_claim_bindings": answer_claim_bindings,
                    "all_citations": [
                        str(item.get("url") or "")
                        for item in deps.evidence_refs.values()
                        if item.get("url")
                    ],
                    "allowed_citations": [
                        str(item.get("url") or "")
                        for item in deps.evidence_refs.values()
                        if item.get("url")
                    ],
                    "execution": self._execution_payload(
                        request, deps, consent_reason=_kernel_consent_reason(deps)
                    ),
                },
            },
        )

    async def _close_thread(
        self, deps: KernelDeps, graph: Any, state_config: dict[str, Any], *, role: bool
    ) -> None:
        """End the run's thread after its terminal write: the transcript, then the checkpoint.

        A conversation archives its transcript first where the segment did not,
        and keeps the checkpoint where that fails. A role archives none: it holds
        nothing but re-read material.
        """
        if not role and not deps.transcript_archive_id:
            from inqtrix.agents.kernel.transcript import archive_checkpoint

            await archive_checkpoint(deps, await graph.aget_state(state_config))
        await self._checkpointer.adelete_thread_strict(deps.run_id)

    def _parked_result(
        self, request: "RunRequest", deps: KernelDeps
    ) -> "RunResult":
        """The segment result of a run that parked (interrupt or child wait)."""
        from inqtrix.harness.contracts.results import RunResult

        return RunResult(
            answer="",
            raw={
                "answer": "",
                "usage": dict(deps.usage),
                "result_state": {
                    "usage_total": deps.run_usage(),
                    "parked": True,
                    "cancelled": False,
                    "execution": self._execution_payload(
                        request,
                        deps,
                        consent_reason=_kernel_consent_reason(deps),
                    ),
                },
            },
        )

    async def _park_for_limit(
        self,
        request: "RunRequest",
        context: "RunContext",
        deps: KernelDeps,
        *,
        gate: AgentLimitGate,
    ) -> "RunResult":
        """Park one checkpoint-safe limit through the native input gate."""
        from inqtrix.harness.contracts.results import RunResult

        _log_disproportionate_budget(
            deps, run_kind="conversation", bound=gate.kind
        )
        record, created = await create_or_get_limit_gate(
            self._control,
            run_id=deps.run_id,
            gate=gate,
            language=deps.answer_language.code,
        )
        payload = gate.payload(clarification_id=record.clarification_id)
        await deps.aemit(LIMIT_REACHED_EVENT, {**payload, "state": "waiting_for_input"})
        if created:
            await deps.aemit(
                CLARIFICATION_REQUESTED_EVENT,
                {
                    "clarification_id": record.clarification_id,
                    "question": record.question,
                    "options": [dict(item) for item in record.options],
                    "question_count": 1,
                },
            )
            # The question is the MODEL's own words, put in front of the
            # reader verbatim, so it goes through the same guard the
            # canvas write uses.
            await emit_narration(
                deps.aemit,
                narration_id=f"n-limit-{record.clarification_id}",
                kind="limit",
                text=record.question,
                phase="execution",
                guard=deps.guard_reader_text,
            )
        await context.park("waiting_for_input")
        return RunResult(
            answer="",
            raw={
                "answer": "",
                "usage": dict(deps.usage),
                "result_state": {
                    "usage_total": deps.run_usage(),
                    "parked": True,
                    "cancelled": False,
                    "limit": payload,
                    "execution": self._execution_payload(
                        request,
                        deps,
                        consent_reason=_kernel_consent_reason(deps),
                    ),
                },
            },
        )

    async def _apply_terminal_limit_choice(
        self,
        request: "RunRequest",
        deps: KernelDeps,
        *,
        gate: AgentLimitGate,
        choice: LimitChoice,
        clarification_id: str,
        transcript_state: Any,
    ) -> "RunResult":
        """Apply an explicit partial/cancel choice exactly once on resume."""
        from inqtrix.harness.contracts.results import RunResult

        payload = {
            **gate.payload(clarification_id=clarification_id),
            "choice": choice,
            "state": "decided",
        }
        await deps.aemit(LIMIT_DECIDED_EVENT, payload)
        from inqtrix.agents.kernel.transcript import archive_checkpoint

        await archive_checkpoint(deps, transcript_state)
        if choice == LIMIT_CHOICE_CANCEL:
            await _send_kernel_outcome(deps, final="cancelled")
            return RunResult(
                answer="",
                raw={
                    "answer": "",
                    "usage": dict(deps.usage),
                    "result_state": {
                        "usage_total": deps.run_usage(),
                        "cancelled": True,
                        "cancel_reason": "limit_cancelled_by_user",
                        "limit": payload,
                        "execution": self._execution_payload(
                            request,
                            deps,
                            consent_reason=_kernel_consent_reason(deps),
                        ),
                    },
                },
            )
        if choice != LIMIT_CHOICE_PARTIAL:
            raise RuntimeError(f'Unknown terminal limit decision: {choice!r}')

        answer = _partial_limit_answer(
            gate,
            list(deps.evidence_refs.values()),
            language=deps.answer_language.code,
            documents=await self._documents_for_the_receipt(deps),
        )
        answer = await aio.run_legacy_segment(
            partial(_validate_kernel_answer_citations, deps, answer, list(deps.evidence_refs.values()))
        )
        answer_claim_bindings: list[dict[str, Any]] = []
        deps.effective_response_form = "chat"
        # A partial answer ends the run as completed; no review ran on it.
        await _send_kernel_outcome(deps, final="completed")
        await deps.aemit(
            PHASE_CHANGED_EVENT,
            {
                "phase": "done",
                "previous_phase": "execution",
                "snapshot": {
                    "current_node": _KERNEL_NODE,
                    "phase": "done",
                    "execution": self._execution_payload(
                        request,
                        deps,
                        consent_reason=_kernel_consent_reason(deps),
                    ),
                    "limit": payload,
                },
            },
        )
        references = _result_references(
            answer,
            list(deps.evidence_refs.values()),
            basis=deps.gathered_reference_ids,
        )
        return RunResult(
            answer=answer,
            raw={
                "answer": answer,
                "usage": dict(deps.usage),
                "result_state": {
                    "usage_total": deps.run_usage(),
                    "answer": answer,
                    "cancelled": False,
                    "partial": True,
                    "partial_reason": "limit_reached",
                    "limit": payload,
                    "report_references": references,
                    "answer_claim_bindings": answer_claim_bindings,
                    "all_citations": [
                        str(item.get("url") or "")
                        for item in deps.evidence_refs.values()
                        if item.get("url")
                    ],
                    "allowed_citations": [
                        str(item.get("url") or "")
                        for item in deps.evidence_refs.values()
                        if item.get("url")
                    ],
                    "execution": self._execution_payload(
                        request,
                        deps,
                        consent_reason=_kernel_consent_reason(deps),
                    ),
                },
            },
        )

    def _execution_payload(
        self,
        request: "RunRequest",
        deps: KernelDeps,
        *,
        consent_reason: str,
    ) -> dict[str, object]:
        """Canonical Agent Desk execution block for this kernel run."""
        from inqtrix.agents.source_policy import (
            execution_payload,
            knowledge_boundary_payload,
        )

        limits = _limit_payloads(deps)

        return execution_payload(
            effective_mode="agent_kernel",
            response_form=(
                deps.effective_response_form
                or request.response_form
                or "auto"
            ),
            depth=deps.depth,
            model=deps.model,
            reasoning_effort=deps.reasoning_effort,
            source_policy=deps.source_policy,
            consent_reason=consent_reason,
            tool_use_counts=deps.tool_use_counts,
            web_searches=deps.web_searches,
            knowledge_searches=deps.knowledge_searches,
            limits=limits,
            tool_grants=deps.tool_grants,
            source_coverage=deps.source_coverage.entries(),
            work_profile=request.work_profile,
            document_analyses=analysed_documents(deps.document_analyses),
            **knowledge_boundary_payload(request.knowledge_filters),
        )

    async def _role_result(
        self,
        request: "RunRequest",
        deps: KernelDeps,
        profile: RoleProfile,
        state: Any,
        *,
        status: str = "",
        detail: str = "",
    ) -> "RunResult":
        """Finish one role run: a typed work result, never an answer.

        The result is read from the checkpoint, so a segment redelivered
        between the end of the loop and the stored result derives the same
        outcome again. A role stages no memory, archives no transcript (it
        holds nothing but re-read material) and runs no review of its own.
        """
        from inqtrix.harness.contracts.results import RunResult

        values = getattr(state, "values", None) or {}
        messages = list(values.get("messages") or [])
        structured = values.get("structured_response")
        if not status:
            status = (
                WORK_RESULT_COMPLETED if structured is not None else WORK_RESULT_MISSING
            )
        if status == WORK_RESULT_MISSING:
            log.warning(
                "Role run %s (%s) ended with free text instead of its typed result.",
                deps.run_id, profile.name,
            )
        deps.checkpointed_steps = _checkpointed_steps(state)
        deps.tool_calls_used = _checkpointed_tool_call_count(
            state, uncounted=_result_call_names(profile)
        )
        _log_disproportionate_budget(
            deps,
            run_kind=f"role {profile.name}",
            # A role never parks, so the only budget that can stop it is the
            # one its typed status names.
            bound=(
                "tool_calls" if status == WORK_RESULT_BUDGET_EXHAUSTED else ""
            ),
        )
        work_result = build_work_result(
            profile,
            status=status,
            structured=structured if status == WORK_RESULT_COMPLETED else None,
            messages=messages,
            detail=detail,
        )
        execution = self._execution_payload(
            request, deps, consent_reason=_kernel_consent_reason(deps)
        )
        await deps.aemit(
            PHASE_CHANGED_EVENT,
            {
                "phase": "done",
                "previous_phase": "execution",
                "snapshot": {
                    "current_node": _KERNEL_NODE,
                    "phase": "done",
                    "execution": execution,
                },
            },
        )
        return RunResult(
            answer="",
            raw={
                "answer": "",
                "usage": dict(deps.usage),
                "result_state": {
                    "usage_total": deps.run_usage(),
                    "answer": "",
                    "cancelled": False,
                    "work_result": work_result,
                    "execution": execution,
                },
            },
        )

    async def _documents_for_the_receipt(self, deps: KernelDeps) -> list[str]:
        """Titles of what this run already wrote; the receipt stands without them."""
        try:
            return [item.title for item in await self._current_run_canvases(deps) if item.title]
        except Exception as exc:  # noqa: BLE001 - the partial answer still arrives
            log.warning(
                "The partial answer of run %s names no documents: %s",
                deps.run_id,
                type(exc).__name__,
            )
            return []

    async def _current_run_canvases(self, deps: KernelDeps) -> list[Any]:
        """Load every document this run's work produced or updated.

        Its own canvases, plus the memos it wrote or continued: a follow-up
        in a session continues the session memo under this run, so the
        verification pass reviews that memo instead of a second copy.
        """
        from inqtrix.pagination import decode_cursor

        async def _list(run_id: str, kind: str) -> list[Any]:
            rows_out: list[Any] = []
            after: tuple[float, str] | None = None
            while True:
                rows, cursor = await self._control.list_artifacts(
                    run_id, kind=kind, limit=50, after=after
                )
                for row in rows:
                    full, _revisions = await self._control.get_artifact(run_id, row.artifact_id)
                    rows_out.append(full)
                if not cursor:
                    break
                after = decode_cursor(cursor)
            return rows_out

        canvases: list[Any] = await _list(deps.run_id, "deliverable")
        seen = {item.artifact_id for item in canvases}
        for memo in await _list(deps.run_id, "memo"):
            if memo.artifact_id not in seen:
                canvases.append(memo)
                seen.add(memo.artifact_id)
        return canvases

    def _deep_verify(
        self,
        deps: KernelDeps,
        request: "RunRequest",
        answer: str,
        canvases: list[Any],
        *,
        messages: list[Any],
    ) -> str:
        """Review the full assignment and all outputs, then revise once."""
        from inqtrix.harness.contracts.ports import ArtifactBatchRevision
        from inqtrix.harness.contracts.ports import ArtifactNotFound, ArtifactRevisionConflict
        from inqtrix.agents.evidence_context import reference_origins
        from inqtrix.agents.kernel.evidence_read import (
            build_review_evidence,
            own_reading_outputs,
            own_review_diagnostics,
            review_released_sources,
            run_approval_diagnostics,
            run_tool_use_diagnostic,
        )
        from inqtrix.agents.report_quality import cited_references
        from inqtrix.harness.contracts.results import HandoverOutput, ReleasedSource

        _review_words = {"language": deps.answer_language.code}

        def _review_narration(text: str, *, final: bool) -> None:
            run_coro(_review_line(deps, text, final=final))

        def _review_summary() -> str:
            # The final narration after a verdict IS the outcome record's
            # summary, built from the same review facts the segment sends:
            # the narration cannot say more, or less, than the record.
            return build_outcome(
                {
                    **_kernel_review_report(deps.review_facts, by_cancel=False),
                    "language": _answer_language(deps),
                },
                run_id=deps.run_id,
                final="completed",
                guard=deps.guard_reader_text,
            )["summary"]

        from inqtrix.agents.kernel.transcript import loaded_skill_result
        from inqtrix.harness.contracts.markers import SKILL_INPUTS_RESOLVED_FLAG

        resolved_skill_blocks: list[str] = []
        for message in messages:
            content = getattr(message, "content", "")
            if not isinstance(content, str):
                continue
            message_type = type(message).__name__
            # Trust is anchored on SERVER-SET metadata —
            # the middleware's additional_kwargs flag or the load_skill
            # tool identity — never on user-forgeable content text. A
            # user question containing the literal marker is inert here.
            trusted_resolved_block = (
                message_type == "HumanMessage"
                and bool(
                    (getattr(message, "additional_kwargs", None) or {}).get(
                        SKILL_INPUTS_RESOLVED_FLAG
                    )
                )
            ) or loaded_skill_result(message)
            if trusted_resolved_block:
                resolved_skill_blocks.append(content)
        from inqtrix.agents.source_policy import effective_source_policy

        effective_policy = effective_source_policy(deps.source_policy)
        policy_payload = {
            "source_policy": {
                "web": effective_policy.web,
                "knowledge": effective_policy.knowledge,
            },
        }
        effective_assignment = (
            f"{run_coro(self._user_message(request, deps))}\n\n"
            "EFFECTIVE SERVER POLICY:\n"
            f"{json.dumps(policy_payload, ensure_ascii=False, sort_keys=True)}"
        )
        if resolved_skill_blocks:
            effective_assignment += (
                "\n\nRESOLVED SKILL INPUTS AND INSTRUCTIONS:\n"
                + "\n\n".join(resolved_skill_blocks)
            )
        with deps._evidence_lock:
            ledger = dict(deps.evidence_refs)
        allowed_references = {
            "chat": list(ledger.values()),
            **{item.artifact_id: [dict(ref) for ref in item.refs] for item in canvases},
        }
        outputs = {"chat": answer, **{item.artifact_id: item.content_markdown for item in canvases}}
        review_references = [
            ref for output_id, body in outputs.items()
            for ref in cited_references(body, allowed_references[output_id])
        ]
        answer_language = deps.answer_language.code or ""
        source_titles = {
            document_id: title
            for ref in ledger.values()
            if (document_id := str(ref.get("document_id") or ""))
            and (title := str(ref.get("title") or "").strip())
        }
        source_titles.update({
            item.artifact_id: str(item.title or "").strip() for item in canvases
        })
        # The run's clarifications and the user's decisions on its calls as the
        # store holds them, not as a transcript phrased them: a resumed or
        # compacted run reads the same records.
        clarification_records, approval_records = run_coro(_review_records(deps.control, deps.run_id))
        # What this run read itself, what its user decided on its calls and
        # which tools it called: server records the review may rely on for
        # what the run's own outputs claim and for how the run worked.
        own_reading = [
            *own_review_diagnostics(deps, titles=source_titles, language=answer_language),
            *run_approval_diagnostics(deps.run_id, approval_records, language=answer_language),
            run_tool_use_diagnostic(deps.run_id, messages, language=answer_language),
        ]
        own_reading_ids = {item["basis_id"] for item in own_reading}

        def evidence_for(references: list[dict[str, Any]]) -> dict[str, Any]:
            built = build_review_evidence(
                deps, references, language=answer_language,
            )
            built["run_diagnostics"] = [*built["run_diagnostics"], *own_reading]
            return built

        evidence = evidence_for(review_references)
        known = {item.artifact_id: item for item in canvases}
        own_outputs = own_reading_outputs(allowed_references, known, run_id=deps.run_id)
        diagnostic_basis_ids = {}
        for output_id, references in allowed_references.items():
            origins = set(reference_origins(references))
            if output_id in known:
                origins.add(getattr(known[output_id], "run_id", ""))
            diagnostic_basis_ids[output_id] = {
                item["basis_id"] for item in evidence["run_diagnostics"]
                if item["basis_id"] not in own_reading_ids
                and (item.get("source_run_id") in origins or item.get("mission_run_id") in origins)
            } | (own_reading_ids if output_id in own_outputs else set())
        from inqtrix.agents.report_requirement import (
            reviews_rule_by_rule,
            rule_marker_names,
            rule_reader_names,
            rule_review_criteria,
        )

        # Each attached rule is one criterion of this review; the review
        # runs, so it is owed — the same predicate the run's
        # requirement.attached event answered with ``per_rule``.
        judged_rules = (
            tuple(deps.report_rules)
            if reviews_rule_by_rule(deps.report_rules, review_owed=True)
            else ()
        )
        subject = ReviewSubject(
            assignment=effective_assignment,
            outputs=outputs,
            canvases=tuple(
                HandoverOutput(
                    kind="canvas",
                    artifact_id=item.artifact_id,
                    revision=int(item.revision),
                    title=str(item.title or ""),
                )
                for item in canvases
            ),
            allowed_references=allowed_references,
            ledger=ledger,
            cited=review_references,
            evidence=evidence,
            evidence_for=evidence_for,
            diagnostic_ids=diagnostic_basis_ids,
            tool_names=deps.tool_names,
            criteria=rule_review_criteria(judged_rules),
            criterion_readers=rule_reader_names(judged_rules, answer_language),
            marker_names=rule_marker_names(judged_rules, answer_language),
            clarifications=run_clarifications(clarification_records),
            # What this run actually read is what the review may re-read.
            # The coverage ledger counts characters and knows no titles, so
            # the title comes from the run's own evidence ledger — the one
            # place a document id and its title already meet.
            # An analysed document counts as read: the server read it for
            # the run.
            released_sources=tuple(
                ReleasedSource(**source)
                for source in review_released_sources(deps, titles=source_titles)
            ),
            user_text=deps.user_text(),
            evidence_run_id=deps.run_id,
            answer_language=deps.answer_language,
            # Only this host fills it, from the run's own write receipts.
            turn_bases=_turn_bases(deps, canvases, messages),
        )
        child_port = kernel_child_port(deps)
        host = ReviewHost(
            children=child_port,
            execution=dataclasses.replace(deps.execution, policy=kernel_policy(deps)),
            run_service=deps.run_service,
            emit=deps.emit,
            visible_to=deps.visible_to,
            llm=deps.llm,
            timeout=deps.timeout,
            revision_call=ModelCall(_KERNEL_NODE, deps.model, deps.reasoning_effort, deps.context_trigger_tokens),
            review_call=_review_model_call(deps),
            role_available=child_port is not None,
        )
        deps.check_abort()
        # The Stufe decides WHETHER a run is reviewed; the size of the
        # material decides HOW. A bounded role that re-reads the released
        # documents for itself is the right instrument above the budget
        # and the most expensive one below it.
        review = request_review(
            host,
            subject,
            on_start=lambda: _review_narration(
                t(_review_words, "kernel_review_running"), final=False
            ),
        )
        if review.usage:
            # The in-prompt transport spends on THIS run's model; only the
            # role carried its own booking through the child run.
            deps.book_usage(
                review.usage["prompt_tokens"], review.usage["completion_tokens"]
            )
        if review.verdict is None:
            # What the outcome record reports for a review that was owed
            # and produced no usable verdict.
            deps.review_facts = {
                "last_review": {"status": "unavailable", "round": 1, "reason": review.reason},
            }
            deps.emit(
                ACTIVITY_EVENT,
                unavailable_activity(review, _review_words["language"] or ""),
            )
            log.warning(
                "Run %s: the '%s' report-quality level owes a review pass; it "
                "did not run (transport=%s, reason=%s).",
                deps.run_id,
                deps.verify_level,
                review.transport or "none",
                review.reason,
            )
            # The reason's own sentence; the activity's reader detail logged
            # the reason, the transport and the length of the detail.
            _review_narration(
                t(_review_words, f"kernel_review_{review.reason}"), final=True
            )
            return answer
        from inqtrix.observability.trace_scores import (
            record_deep_review_scores,
            record_review_reading,
        )

        record_deep_review_scores(review.verdict)
        assessment = assess_review(review, subject)
        record_review_reading(assessment)
        located = assessment.located
        language = _review_words["language"] or ""
        # A verdict that names nothing is no usable review; any other
        # verdict is reported with the findings settled so far, and a
        # located one the revision never decides is named by the exit that
        # stopped it (``_kernel_review_report``).
        deps.review_facts = (
            {"last_review": {
                "status": "unavailable", "round": 1, "reason": "inconsistent",
                "unexplained": list(assessment.unexplained),
                # The verdict was assessed: the record names the basis the
                # server decided, as the trace does.
                "basis": assessment.basis,
            }}
            if assessment.status == "inconsistent"
            else {
                "last_review": {"status": "completed", "round": 1},
                "assessment": assessment,
                "results": list(assessment.results),
                "language": language,
                # The texts the segment delivers: the reviewed ones until a
                # written revision or the final citation check replaces them.
                "outputs": dict(outputs),
            }
        )

        def name_unapplied(results: list[Any]) -> None:
            # The findings the outputs did not take over, each with its
            # reason in reader words: what the narration counts as open.
            unapplied = unapplied_activity(results, assessment.names, language)
            if unapplied is not None:
                deps.emit(ACTIVITY_EVENT, unapplied)

        if assessment.status != "revise":
            if marked_results(assessment.results):
                # Marked passages are the review's substance too, though no
                # revision is asked for them.
                deps.emit(
                    ACTIVITY_EVENT,
                    findings_activity(
                        assessment, language,
                        titles={item.artifact_id: item.title for item in canvases},
                    ),
                )
            name_unapplied(assessment.results)
            _review_narration(_review_summary(), final=True)
            return answer
        deps.emit(
            ACTIVITY_EVENT,
            findings_activity(
                assessment, language,
                titles={item.artifact_id: item.title for item in canvases},
            ),
        )
        _review_narration(
            t_count(_review_words, "kernel_review_findings_revising", len(located)),
            final=False,
        )
        deps.check_abort()
        revision = revise_outputs(
            host,
            subject,
            assessment,
            output_bundle=json.dumps(
                {
                    "chat": answer,
                    "artifacts": [
                        {
                            "artifact_id": item.artifact_id,
                            "revision": item.revision,
                            "content_markdown": item.content_markdown,
                            "refs": [dict(ref) for ref in item.refs],
                        }
                        for item in canvases
                    ],
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
        )
        if revision.usage:
            deps.book_usage(
                revision.usage["prompt_tokens"], revision.usage["completion_tokens"]
            )
        deps.review_facts["results"] = [*assessment.results, *revision.results]
        if revision.status != "revised":
            name_unapplied([*assessment.results, *revision.results])
            _review_narration(_review_summary(), final=True)
            return answer
        # Each applied replacement passed the writer's boundary where it
        # stands (revise_outputs); every byte around it is the reviewed text,
        # so the outputs are not normalized as a whole again.
        revised_outputs = dict(revision.outputs)
        revised = revised_outputs["chat"]
        results = [*assessment.results, *revision.results]
        applied = [result for result in results if result.state == "applied"]
        # Only a canvas with an applied edit is written: an unchanged one
        # would become a new revision with a chip for nothing.
        targeted_ids = {
            result.output_id for result in applied if result.output_id != "chat"
        }
        try:
            revised_records = run_coro(
                self._control.revise_session_artifacts_atomically(
                    run_id=deps.run_id,
                    session_id=deps.session_id or None,
                    revisions=[
                        ArtifactBatchRevision(
                            artifact_id=artifact_id,
                            expected_revision=known[artifact_id].revision,
                            content_markdown=revised_outputs[artifact_id],
                        )
                        for artifact_id in sorted(targeted_ids)
                    ],
                )
            )
        except (ArtifactNotFound, ArtifactRevisionConflict) as exc:
            # The whole revision stays discarded, chat included: every
            # applied finding is named after all.
            results = [
                result.named("write_conflict") if result.state == "applied" else result
                for result in results
            ]
            deps.review_facts["results"] = results
            log.warning(
                "Deep revision CAS conflict (error_type=%s); findings not applied: %s.",
                type(exc).__name__,
                ", ".join(f"{result.finding_id}={result.reason}" for result in results),
            )
            name_unapplied(results)
            _review_narration(_review_summary(), final=True)
            return answer
        except Exception as exc:  # noqa: BLE001 — preserve reviewed outputs
            results = [
                result.named("store_error") if result.state == "applied" else result
                for result in results
            ]
            deps.review_facts["results"] = results
            log.warning(
                "Deep revision store error (error_type=%s); findings not applied: %s.",
                type(exc).__name__,
                ", ".join(f"{result.finding_id}={result.reason}" for result in results),
            )
            name_unapplied(results)
            _review_narration(_review_summary(), final=True)
            return answer
        # This batch is otherwise a silent artifact write path — without
        # these events the deep-mode revision produces neither a file
        # chip nor a live canvas refresh.
        for stored in revised_records:
            deps.emit(ARTIFACT_UPDATED_EVENT, artifact_event_payload(stored))
        deps.review_facts["outputs"] = _written_outputs(
            deps.review_facts["outputs"], revised_outputs, targeted_ids
        )
        name_unapplied(results)
        _review_narration(_review_summary(), final=True)
        return revised

    # -- segment assembly ---------------------------------------------------#

    async def _build_deps(
        self,
        run_id: str,
        llm: Any,
        context: "RunContext",
        request: "RunRequest",
        *,
        opened: Any,
        pin_tier: str = "",
        pin_effort: str = "",
        depth: str = "normal",
        node: str = _KERNEL_NODE,
    ) -> KernelDeps:
        settings = context.agent_settings
        provider_models = getattr(llm, "models", None)
        requested_tier = (getattr(settings, "model_tier", "") or "").strip()
        requested_model = (getattr(settings, "model", "") or "").strip()
        requested_effort = (getattr(settings, "effort", "") or "").strip()
        if (pin_tier and not requested_tier) or (
            pin_effort and not requested_effort
        ):
            # Precedence: explicit user override > skill pin > depth
            # > tier map. The pin only fills what the request left empty.
            log.info(
                "Skill pin active: model_tier=%r effort=%r",
                pin_tier or "(none)",
                pin_effort or "(none)",
            )
        requested_tier = requested_tier or pin_tier
        requested_effort = requested_effort or pin_effort
        model_overrides = {
            key: value for key, value in (
                ("model_tier", requested_tier),
                ("model", requested_model),
                ("effort", requested_effort),
            ) if value
        }
        if depth == "deep" and not requested_effort and node == _KERNEL_NODE:
            # Deep mode: the kernel node runs on high
            # reasoning effort unless the request or a skill pin chose
            # one — the tier stays with the tier map (agent_kernel is
            # high-tier already). It stays local to the reasoning loop:
            # a role resolves under its OWN routing node, whose effort the
            # operator owns and the user selects, so elevating it here
            # would let the parent's depth overrule both.
            requested_effort = "high"
            log.info("Deep mode: reasoning_effort=high for the kernel.")
        # The segment's one answer-language decision: a role run reads the
        # decision its handover carries, never its goal; every other segment
        # the unfiltered question and the interface language of the request.
        if request.handover is not None:
            answer_language = handover_answer_language(request.handover)
        else:
            answer_language = resolve_answer_language(
                request.question, ui_language=request.ui_language or None
            )
        log.info(
            "answer language resolved: %s (source=%s)",
            answer_language.code or "unresolved",
            answer_language.source,
        )
        gateway = ModelGateway(
            llm,
            models=provider_models,
            platform=self._platform,
            timeout_seconds=float(getattr(settings, "reasoning_timeout", REASONING_TIMEOUT)),
            requested_tier=requested_tier or "",
            requested_model=requested_model or "",
            requested_effort=model_overrides.get("effort", ""),
        )
        route = gateway.route(node, effort=requested_effort or "")
        deps = KernelDeps(
            run_id=run_id,
            control=self._control,
            platform=self._platform,
            llm=llm,
            model=route.model or None,
            reasoning_effort=route.effort or None,
            model_overrides=model_overrides,
            timeout=float(getattr(settings, "reasoning_timeout", REASONING_TIMEOUT)),
            event_sink=context.event_sink,
            aevent_sink=context.aevent_sink,
            plugin_registry=self._plugins,
            tool_names=tool_names_by_operation(self._tool_catalog),
            execution=opened.context,
            child_workflows=context.child_workflows,
            visible_to=opened.visible_to,
            search_provider=context.providers.search,
            provider_retry_observer=self._provider_retry_observer(context, answer_language),
            answer_language=answer_language,
            time_zone=request.time_zone or settings.time_zone,
            cancel_token=context.cancel_token,
            token_budget=int(context.token_budget or 0),
            # The run's explicit editor target (empty for most runs) —
            # the editor tools refuse every other document.
            target_document_id=request.document_id or "",
            # The attachment is the consent — read_research_report
            # refuses every id outside this tuple, so the model cannot
            # read an arbitrary run it merely has visibility for.
            attached_report_ids=tuple(
                str(report.get("report_id") or "")
                for report in (request.attached_reports or ())
                if str(report.get("report_id") or "")
            ),
            # A read of one names the report by the title the user saw.
            attached_report_titles={
                str(report.get("report_id")): str(report.get("title"))
                for report in (request.attached_reports or ())
                if report.get("report_id") and report.get("title")
            },
        )
        deps.owner_visible_to = opened.owner_visible_to
        deps.model_gateway = gateway
        deps.model_route = route
        # Context management is resolved per run (the compiled graph is
        # shared): the route carries the compaction trigger and the input
        # budget of the RESOLVED model; the offload threshold is a platform
        # constant.
        deps.context_trigger_tokens = route.context_trigger or 0
        deps.context_input_budget = route.input_budget or 0
        deps.context_offload_chars = int(
            getattr(self._platform, "kernel_context_offload_chars", 0) or 0
        )
        from inqtrix.agents.context_sources import has_external_input

        deps.source_service = self._sources
        # The conversation sources stay with the owner: where another editor
        # continues the run, compaction falls back to the plain archive.
        deps.context_sources_available = self._sources is not None and not deps.narrowed
        # Only raw file/image inputs keep the conservative transcript lock;
        # an editing target that the run actually reads becomes a named
        # material dependency of the transcript instead.
        deps.context_has_external_inputs = bool(has_external_input(request.messages))
        await deps.aemit("inqtrix.node.model_resolution", resolution_event(route))
        return deps

    async def _load_request_skills(
        self, request: "RunRequest", context: "RunContext", *, visible_to: Any
    ) -> list[Any]:
        """Load the router-admitted attached skills (loud, never partial).

        Trust model: the router admitted the ids with the caller's
        grants, the segment executes what was admitted
        (``get_admitted``). Loading is separate from
        activation so the skill model pins can inform the deps
        BEFORE the model resolution.
        """
        if not request.skill_ids:
            return []
        if self._skill_service is None:
            raise RuntimeError(
                "Skills are attached but not configured on this server."
            )
        records: list[Any] = []
        for skill_id in request.skill_ids:
            try:
                record, _access = await self._skill_service.get_visible(
                    skill_id,
                    tenant_id=(
                        context.principal.tenant_id
                        if context.principal is not None
                        else "default"
                    ),
                    visible_to=visible_to,
                )
            except Exception as exc:  # noqa: BLE001 — loud, never partial
                raise RuntimeError(
                    f'Attached skill {skill_id} is no longer available; run aborted.'
                ) from exc
            expected_revision = request.skill_revisions.get(skill_id)
            if (
                expected_revision is None
                or record.revision != expected_revision
            ):
                raise RuntimeError(
                    f'Attached skill {skill_id} changed since approval; run aborted.'
                )
            records.append(record)
        return records

    async def _reactivate_loaded_skills(
        self, deps: KernelDeps, snapshot: Any
    ) -> dict[str, int]:
        """Re-arm restrictions from load_skill markers in the transcript.

        Returns the reactivated skills by revision.

        A skill loaded BEFORE a park narrowed the tool surface; the
        resume segment must not forget that (a forgotten allowlist
        would silently widen what the model may call).

        Re-arming restores what the run already activated and adds no
        activation rule of its own: ``model_may_activate`` decides where
        the model first loads a skill. A skill the run loaded re-arms only
        while every subject of the segment still sees it at the revision
        the run loaded: the actor, even where it is shared in to them, and
        the run's owner where another editor continues the run. Otherwise
        the run ends as a revoked authority, not as a fault.
        """
        from inqtrix.agents.kernel.transcript import loaded_skill_result, tool_message_text
        from inqtrix.agents.run_access import segment_subjects
        from inqtrix.harness.contracts.markers import SKILL_LOADED_PREFIX

        loaded: dict[str, int] = {}
        if snapshot is None or not snapshot.values:
            return loaded
        for message in snapshot.values.get("messages") or []:
            if not loaded_skill_result(message):
                continue
            content = tool_message_text(message)
            marker_body = content[len(SKILL_LOADED_PREFIX):].split("]", 1)[0]
            skill_id, separator, admitted_revision = marker_body.rpartition("@")
            if not skill_id or not separator or not admitted_revision:
                log.warning("Loaded skill has no revision marker in the checkpoint.")
                raise RuntimeError(
                    ("The loaded skill has no reliable revision marker; resume is "
                    "aborted.")
                )
            if self._skill_service is None:
                log.warning(
                    "Loaded skill %s cannot be reactivated without the skill service.",
                    skill_id,
                )
                raise RuntimeError(
                    f'Loaded skill {skill_id} cannot be safely reactivated without the skill service.'
                )
            subjects = segment_subjects(deps.visible_to, deps.owner_visible_to)
            if subjects is None:
                log.warning(
                    "Loaded skill %s cannot be checked for the run's owner on resume; "
                    "resume is aborted (fail-closed).",
                    skill_id,
                )
                raise RuntimeError(
                    f'Loaded skill {skill_id} cannot be safely reactivated on resume.'
                )
            records = []
            for whom, visible_to in zip(("the actor of this segment", "the run's owner"), subjects):
                try:
                    record, _access = await self._skill_service.get_visible(
                        skill_id,
                        tenant_id=(
                            deps.principal.tenant_id
                            if deps.principal is not None
                            else "default"
                        ),
                        visible_to=visible_to,
                    )
                except SkillNotFound as exc:
                    # The skill is gone, or a subject of this segment may not see it: the run
                    # may not go on with it, which ends it as a revoked authority, not a fault.
                    log.warning(
                        "Loaded skill %s is no longer available to %s on resume; "
                        "the run ends (authorization_revoked).",
                        skill_id,
                        whom,
                    )
                    raise AuthorizationRevoked(
                        f'Loaded skill {skill_id} is no longer available to {whom}.'
                    ) from exc
                except Exception:  # noqa: BLE001 — visible via the warning
                    log.warning(
                        "Loaded skill %s could not be read on resume; resume is "
                        "aborted (fail-closed).",
                        skill_id,
                    )
                    raise RuntimeError(
                        f'Loaded skill {skill_id} cannot be safely reactivated on resume.'
                    )
                records.append(record)
            record = records[0]
            if str(record.revision) != admitted_revision:
                # What the run activated is no longer what the skill says.
                log.warning(
                    "Loaded skill %s changed revision (%s -> %s); the run ends "
                    "(authorization_revoked).",
                    skill_id,
                    admitted_revision,
                    record.revision,
                )
                raise AuthorizationRevoked(
                    f'Loaded skill {skill_id} changed since activation.'
                )
            deps.activate_skill(record)
            loaded[skill_id] = record.revision
        return loaded

    async def _offered_skills(self, deps: KernelDeps) -> list[Any]:
        """The skills the model may activate on its own in this segment, as its catalog offers them.

        Remembers each one's label by id as well: an approval card names a skill load by it, in a
        resumed segment, which builds no catalog, as in the first. The catalog lists the actor's
        private skills: where another editor continues the run, only the skills the run pinned
        stay available.
        """
        if deps.skill_service is None or deps.principal is None or deps.narrowed:
            return []
        try:
            visible = await deps.skill_service.list_visible(
                tenant_id=deps.principal.tenant_id,
                visible_to=deps.visible_to,
            )
        except Exception as exc:  # noqa: BLE001 — a lookup outage costs the list
            log.warning(
                "Skill disclosure unavailable (error_type=%s).",
                type(exc).__name__,
            )
            visible = []
        activated = {skill.id for skill in deps.skills}
        candidates = [
            record
            for record, access in visible
            if model_may_activate(record, access)
            and record.include_in_autocomplete
            and record.id not in activated
        ]
        deps.offered_skills = {record.id: record.label for record in candidates}
        return candidates

    async def _skills_context(self, deps: KernelDeps) -> str:
        """The model-facing disclosure list of activatable skills.

        The disclosure block names ONLY the autocomplete skills the model
        may activate on its own (``model_may_activate``: the caller's own
        ``model_allowed`` skills in a version the caller saved, ownerless
        ones in the modes without user accounts) under a deterministic
        character budget; overflow is a VISIBLE "... and N more" line,
        never a silent cut. Shared-in skills, and own skills another user
        saved last or whose writer is not recorded, never appear and spend
        no budget: they may be attached, not activated by the model.
        """
        parts: list[str] = []
        candidates = await self._offered_skills(deps)
        if candidates:
            budget = self._platform.skills_disclosure_budget_chars
            lines: list[str] = []
            used = 0
            dropped = 0
            for record in candidates:
                # The user's own skill texts stay outside the fence as
                # instructions, neutralized so none can open or
                # close a fence, and folded so each skill is ONE line: a
                # line break in a description would put free lines under
                # the list. Labels in English (language policy).
                line = (
                    f"- /{_catalog_text(record.label)} ({record.id}): "
                    f"{_catalog_text(record.description or record.title)}"
                    + (
                        f" — When: {_catalog_text(record.when_to_use)}"
                        if record.when_to_use.strip()
                        else ""
                    )
                )
                if used + len(line) > budget:
                    dropped += 1
                    continue
                lines.append(line)
                used += len(line)
            if dropped:
                lines.append(f"- ... and {dropped} more")
            if lines:
                parts.append(
                    named_tools("Available skills (activate with {tool:skills.load} when needed):\n", deps)
                    + "\n".join(lines)
                )
        return "\n\n".join(parts)

    def _provider_retry_observer(
        self, context: "RunContext", answer_language: "AnswerLanguage"
    ) -> Any:
        """Shows one visible provider retry in the segment's answer language."""
        if context.event_sink is None:
            return None
        return lambda notice: context.event_sink(
            ACTIVITY_EVENT,
            provider_retry_activity(notice, language=answer_language.code),
        )

    async def _graph_input(
        self,
        request: "RunRequest",
        run_id: str,
        existing: Any,
        deps: KernelDeps,
    ) -> Any:
        if existing is not None and existing.values:
            # A resumed segment builds no catalog; its approval cards still name a skill load by its label.
            await self._offered_skills(deps)
        if existing is None or not existing.values:
            if self._run_service is None:
                raise RuntimeError(
                    ("Checkpoint status cannot be safely checked without the run store; "
                    "the run will not be restarted.")
                )
            await ensure_checkpoint_restart_safe(
                run_id,
                control=self._control,
                run_store=self._run_service.run_store,
            )
            if request.handover is not None:
                # A role is isolated: its whole context is the typed
                # handover — no session history, no memory, no catalog.
                return {
                    "messages": [
                        {"role": "user", "content": render_handover(request.handover, tool_names=deps.tool_names)}
                    ]
                }
            # This branch runs exactly ONCE per run (no checkpoint
            # yet) — the durable record of which comments rode along.
            # The comment text travels in full (no sanitizer cap on the
            # key); the quote is a VISIBLY shortened preview, its full
            # text stays reachable via the document itself.
            if request.canvas_context is not None:
                context = request.canvas_context
                await deps.aemit(
                    CANVAS_CONTEXT_ATTACHED_EVENT,
                    {
                        "artifact_id": context.artifact_id,
                        "revision": context.revision,
                        "comments": [
                            {
                                "comment": comment.comment,
                                "quote_preview": (
                                    comment.quote
                                    if len(comment.quote) <= 120
                                    else f"{comment.quote[:120]}…"
                                ),
                            }
                            for comment in context.comments
                        ],
                    },
                )
            if request.report_requirement:
                from inqtrix.agents.report_requirement import (
                    requirement_attached_payload,
                )

                await deps.aemit(
                    REQUIREMENT_ATTACHED_EVENT,
                    requirement_attached_payload(
                        request.report_requirement,
                        request.report_rules,
                        review_owed=review_required(deps.verify_level),
                        run_id=run_id,
                        # The kernel's review judges each attached rule.
                        rule_by_rule=True,
                    ),
                )
            return {
                "messages": [
                    {
                        "role": "user",
                        "content": await self._user_message(request, deps),
                    }
                ]
            }
        if existing.tasks and any(
            task.interrupts for task in existing.tasks
        ):
            from langgraph.types import Command

            from inqtrix.agents.kernel.middleware import APPROVAL_RULES_CHANGED, shown_gate

            resume = await self._resume_value(run_id, existing)
            if "decisions" in resume:
                raw, interrupt_id = _pending_interrupt(existing)
                approval = await self._control.get_approval(run_id, _tool_approval_id(run_id, interrupt_id))
                # The run's trace names what was decided, about which tools, and when.
                enrich_current_span(
                    {
                        semconv.INQTRIX_APPROVAL_ID: approval.approval_id,
                        semconv.INQTRIX_APPROVAL_DECISION: str(approval.decision or ""),
                        semconv.INQTRIX_APPROVAL_TOOLS: [
                            str(action.get("tool") or "") for action in approval.payload.get("actions") or []
                        ],
                        semconv.INQTRIX_APPROVAL_DECIDED_AT: (
                            datetime.fromtimestamp(approval.decided_at, tz=timezone.utc).isoformat(timespec="seconds")
                            if approval.decided_at is not None
                            else None
                        ),
                    }
                )
                if approval.payload.get("interrupt_config_hash") != self._gate_stamp(deps.autonomy):
                    # The card was asked under other rules, or before cards carried their rules: its
                    # decision says nothing about these calls under the rules in force. Nothing of the
                    # turn runs, and the run ends, so a grant for the run on this card never counts.
                    log.warning(
                        "Run %s cannot resume its tool approval %s: the approval rules changed while it waited.",
                        run_id,
                        approval.approval_id,
                    )
                    raise RuntimeError(APPROVAL_RULES_CHANGED)
                # The decision belongs to the calls the card showed, not to the rule as this segment folds it.
                deps.shown_gate = shown_gate(existing.values.get("messages"), raw.get("action_requests"))
            return Command(resume=resume)
        # Crash between segments without a pending interrupt: the
        # checkpoint fast-forwards past completed nodes on its own.
        return None

    async def _user_message(
        self, request: "RunRequest", deps: KernelDeps
    ) -> str:
        """The per-run user message: session context + assignment.

        Context rides the user message because the compiled graph (and
        its system prompt) is shared across runs. An explicit
        ``request.history`` (API callers) wins over the builder.
        """
        from inqtrix.agents.prompts import (
            build_canvas_context_section,
            build_kernel_user_message,
        )

        await self._hydrate_session_context(request, deps)
        await self._hydrate_collection_catalog(deps)
        history_block = deps.session_history
        registry = deps.artifact_registry
        last_form = deps.last_response_form
        prior_evidence_count = deps.prior_evidence_count
        from inqtrix.agents.skills_runtime import (
            build_tool_directives_line,
            skill_output_form,
        )

        tool_names = tool_names_by_operation(self._tool_catalog)
        message = build_kernel_user_message(
            deps.question,
            tool_names=tool_names,
            answer_language=deps.answer_language,
            time_zone=deps.time_zone,
            history_block=history_block,
            artifact_registry=registry,
            last_response_form=last_form,
            prior_evidence_count=prior_evidence_count,
            memory_briefing=deps.memory_briefing,
            response_form=request.response_form or "",
            autonomy=deps.autonomy,
            depth=deps.depth,
            tier=deps.tier,
            skills_block=await self._skills_context(deps),
            tool_directives_line=build_tool_directives_line(
                request.tool_directives or ()
            ),
            canvas_context_section=(
                build_canvas_context_section(request.canvas_context, tool_names=tool_names)
                if request.canvas_context is not None
                else ""
            ),
            target_document_id=request.document_id or "",
            report_requirement=request.report_requirement or "",
            attached_reports=list(request.attached_reports or ()),
            collection_catalog=deps.collection_catalog,
            knowledge_scope_picked=deps.knowledge_scope_explicit,
            context_sources_available=deps.context_sources_available,
            # The attached skills, never the ones loaded mid-run: the review
            # rebuilds this message after the loop and must judge against
            # the rule the writer read.
            skill_form=skill_output_form(deps.attached_skills),
        )
        return message

    async def _hydrate_session_context(
        self, request: "RunRequest", deps: KernelDeps
    ) -> None:
        """Load the session context once for every kernel route.

        Conversational history, artifact registry, last effective
        response form and prior evidence count — the quick web route
        included.
        """
        from inqtrix.agents.session_context import build_session_context

        history_block = request.history or ""
        registry: tuple[dict[str, Any], ...] = deps.artifact_registry
        last_form = deps.last_response_form
        prior_evidence_count = deps.prior_evidence_count
        if deps.session_id and self._run_service is not None:
            pack = await build_session_context(
                deps.session_id,
                run_store=self._run_service.run_store,
                control=self._control,
                visible_to=deps.visible_to,
                owner_visible_to=deps.owner_visible_to,
                current_run_id=deps.run_id,
                question_reader=named_tools("{tool:context.read}", deps) if deps.context_sources_available else "",
            )
            if not history_block:
                history_block = pack.history_block
            registry = pack.artifact_registry
            last_form = pack.last_response_form
            prior_evidence_count = pack.prior_evidence_count
            if pack.prior_references:
                # The session's retained sources are known evidence for
                # this turn: a follow-up that cites "[W3]" from the
                # previous answer keeps the citation (their labels are
                # reserved first, so new sources number after them)
                # instead of seeing it marked unsupported — and it need
                # not search again for what the session already holds.
                # Idempotent on resume: the merge is by reference id.
                # Handed to the run, not gathered by it: an answer without
                # a citation lists none of them as its sources.
                await deps.register_references(
                    list(pack.prior_references), gathered=False
                )
        deps.session_history = history_block
        deps.artifact_registry = registry
        deps.last_response_form = last_form
        deps.prior_evidence_count = prior_evidence_count
        await self._recall_memory_briefing(request, deps)

    async def _hydrate_collection_catalog(self, deps: KernelDeps) -> None:
        """List the run's knowledge collections for the model.

        Without the catalog the model would search blind, against a
        project-wide sweep the run's pinned boundary contradicts. Latched
        like the memory briefing: the deep-verify rebuild calls the
        message builder a second time.

        ``None`` when the catalog cannot be read, so the block is
        OMITTED rather than asserting an empty knowledge base.
        """
        if deps.collection_catalog_loaded:
            return
        deps.collection_catalog_loaded = True
        if deps.source_policy.knowledge != "available":
            deps.collection_catalog = ()
            return
        if deps.plugin_registry is None:
            deps.collection_catalog = None
            return
        listing = "knowledge.collections.list"
        try:
            deps.plugin_registry.operation(listing)
        except UnknownOperation:
            # The server runs without the knowledge plugin: its runs have no collections, and nothing failed.
            deps.collection_catalog = ()
            return
        try:
            output = await acall_operation(
                deps, listing, {}, purpose="collection_catalog"
            )
        except AuthorizationRevoked:
            raise
        except Exception:  # noqa: BLE001 - degrade VISIBLY, never silently
            log.warning(
                "Knowledge collection catalog unavailable for the kernel; the run "
                "starts without a collection overview.",
                exc_info=True,
            )
            deps.collection_catalog = None
            return
        deps.collection_catalog = tuple(
            {
                "collection_id": str(getattr(item, "id", "")),
                "name": str(getattr(item, "name", "")),
                "document_count": int(getattr(item, "document_count", 0) or 0),
            }
            for item in getattr(output, "collections", [])
        )

    async def _resolve_memory(self, deps: KernelDeps, context: "RunContext") -> None:
        """Long-term memory: the service and its opt-in, resolved once per segment.

        A preference-read error degrades to False inside ``opt_in_enabled``
        (never silently on). Two private memories have no common part: where
        another editor continues the run, memory is neither read nor fed, so
        the opt-in is never asked and stays off.
        """
        deps.memory = self._memory
        if deps.narrowed:
            log.info("Long-term memory is off: another editor continues this run.")
            return
        if self._memory is not None and context.principal is not None:
            deps.memory_opt_in = await self._memory.opt_in_enabled(context.principal)

    async def _recall_memory_briefing(
        self, request: "RunRequest", deps: KernelDeps
    ) -> None:
        """Load the non-evidentiary memory briefing.

        Gates: service wired, principal present, per-user opt-in (privacy
        default OFF), provider available and eligible. Every outcome is
        visible — ``deps.memory_status`` names it and a recall failure
        narrates instead of silently disabling.
        """
        if deps.memory_recalled:
            # Once per segment: _hydrate_session_context runs again for
            # the deep-verify assignment rebuild — a second recall would
            # double the briefing round-trip for every deep run.
            return
        deps.memory_recalled = True
        service = deps.memory
        principal = deps.principal
        if service is None or principal is None or not deps.memory_opt_in:
            deps.memory_status = "disabled"
            return
        status = service.status(principal)
        if not status.get("available") or not status.get(
            "principal_eligible"
        ):
            deps.memory_status = "disabled"
            return
        from inqtrix.agents.memory_ports import AgentMemoryUnavailable

        try:
            briefing, memory_status = await service.recall_briefing(
                principal=principal,
                query=deps.question or "",
                limit=5,
            )
        except AgentMemoryUnavailable:
            briefing, memory_status = "", "unavailable"
        deps.memory_briefing = briefing
        deps.memory_status = memory_status
        if memory_status == "used":
            log.info("Kernel memory briefing loaded (not citable).")
        elif memory_status == "unavailable":
            log.warning(
                "Kernel memory unavailable; continuing without long-term context."
            )
            await emit_narration(
                deps.aemit,
                narration_id="kernel_memory_recall",
                kind="status",
                phase="intake",
                text=t(
                    {"language": deps.answer_language.code},
                    "agent_memory_detail_unavailable",
                ),
                guard=deps.guard_reader_text,
            )

    def _graph_key(
        self, autonomy: str, *, source_policy: Any, max_tool_calls: int, profile: RoleProfile | None
    ) -> tuple[str, str, str, str, int, str]:
        """What tells one compiled graph from another: everything that is fixed when it is compiled."""
        return (
            autonomy if profile is None else "",
            # A graph compiled under other approval rules is another graph; a role gates nothing.
            self._gate_stamp(autonomy) if profile is None else "",
            source_policy.web,
            source_policy.knowledge,
            max_tool_calls,
            profile.name if profile is not None else "",
        )

    def _gate_stamp(self, autonomy: str) -> str:
        """The digest of this kernel's gates in the mode *autonomy* (see :func:`gate_stamp`)."""
        if autonomy not in self._gate_stamps:
            self._gate_stamps[autonomy] = gate_stamp(autonomy, self._tool_catalog)
        return self._gate_stamps[autonomy]

    async def _resume_value(self, run_id: str, snapshot: Any) -> Any:
        """Resolve the resume payload from the control store."""
        raw, interrupt_id = _pending_interrupt(snapshot)
        origin, payload = translate_kernel_interrupt(raw)
        if origin == CLARIFICATION_INTERRUPT:
            record = await self._control.get_clarification(run_id, payload["id"])
            return {
                "kind": "clarification",
                # The round it answers: a call or hook that asks a later round parks again.
                "id": record.clarification_id,
                "status": record.status,
                "answer": record.answer,
                "option_id": record.option_id,
                "answers": dict(record.answers),
            }
        if origin == CHILDREN_INTERRUPT:
            # No row backs a children wait: the tool re-reads its
            # child's terminal outcome from the run store itself.
            return {"kind": "children"}
        approval = await self._control.get_approval(run_id, _tool_approval_id(run_id, interrupt_id))
        if approval.status == "pending":
            # The worker only wakes on a decision; a pending row here
            # means the wake path broke — resuming blind would grant
            # something no one approved.
            raise RuntimeError(
                ("Tool approval is still pending; the run cannot resume without a "
                "decision.")
            )
        return {
            "decisions": _hitl_decisions(
                approval, action_count=len(payload["action_requests"])
            )
        }

    async def _ensure_tool_approval(
        self,
        run_id: str,
        deps: KernelDeps,
        *,
        interrupt_id: str,
        payload: dict[str, Any],
    ) -> None:
        """Idempotently create the ``kind="tool"`` approval row.

        The approval id derives from the langgraph interrupt id, which
        is STABLE across re-entry and agent rebuilds (frozen by the
        harness contract tests) — a crash between park and decision
        re-enters here and finds the existing row instead of asking
        twice.
        """
        approval_id = _tool_approval_id(run_id, interrupt_id)
        # The run's span names the approval its segment parks on.
        enrich_current_span({semconv.INQTRIX_APPROVAL_ID: approval_id})
        try:
            await self._control.get_approval(run_id, approval_id)
            return
        except ApprovalNotFound:
            pass
        actions = [
            {
                "tool": str(request.get("name", "")),
                # The args ARE the approval content (a web query stands
                # here verbatim).
                "args": dict(request.get("args") or {}),
                "summary": str(request.get("description", "")),
            }
            for request in payload["action_requests"]
        ]
        for action in actions:
            # What the call reads, as the card lists it: a document under its title, a field as sent.
            targets = _gate_targets(self._presentations.get(action["tool"]), action["args"], deps)
            if targets:
                action["targets"] = targets
        # A knowledge gate says WHICH collections the run may
        # reach. The boundary is pinned at submission and enforced
        # server-side, so the names are known here — asking about "the
        # project's internal collections" without naming them made the
        # decision blind. Sorted for replay-stable payload identity.
        scope_names = await _knowledge_scope_names(deps, actions, self._presentations)
        gate_payload: dict[str, Any] = {"actions": actions}
        if scope_names is not None:
            gate_payload["knowledge_scope"] = scope_names
        # The row also says under which rules the card was asked: the digest of the gates and, per
        # action, the operation behind the tool with its version. The resume compares the digest.
        stamped = [
            {**action, "operation_id": operation_id, "spec_version": version}
            for action, (operation_id, version) in (
                (action, operation_of(self._tool_catalog, action["tool"])) for action in actions
            )
        ]
        record = await self._control.create_approval(
            ApprovalRecord(
                approval_id=approval_id,
                run_id=run_id,
                kind="tool",
                payload={
                    **gate_payload,
                    "actions": stamped,
                    "interrupt_config_hash": self._gate_stamp(deps.autonomy),
                },
                interrupt_key=interrupt_id,
            )
        )
        await deps.aemit(
            APPROVAL_REQUESTED_EVENT,
            {
                "approval_id": record.approval_id,
                "kind": "tool",
                **gate_payload,
            },
        )

    # -- graph --------------------------------------------------------------#

    def _compiled_graph(
        self,
        autonomy: str,
        *,
        source_policy: Any,
        max_tool_calls: int,
        profile: RoleProfile | None = None,
    ) -> Any:
        """The compiled kernel graph of one policy variant (cached).

        Stateless and shared across runs: the chat model delegates to
        the deps ContextVar, so no per-run state is baked in — only the
        policy's ``interrupt_on`` and enforced source tool surface differ per
        variant (both are compile-time). A work profile is such a variant:
        its tools are the intersection of the profile and the source policy,
        it gates nothing (a role re-reads what its parent already reached
        and never asks the user) and it ends with its typed result.
        """
        key = self._graph_key(autonomy, source_policy=source_policy, max_tool_calls=max_tool_calls, profile=profile)
        with self._graph_lock:
            if key not in self._graphs:
                from inqtrix.agents.harness import build_kernel_agent
                from inqtrix.agents.kernel.middleware import decided_as_shown, interrupt_config_for

                from inqtrix.agents.prompts import (
                    build_agent_kernel_system_prompt,
                    build_work_profile_system_prompt,
                )
                from inqtrix.agents.source_policy import kernel_tool_allowed

                tools = [
                    tool
                    for tool in build_kernel_tools(self._model_tools)
                    if kernel_tool_allowed(
                        str(getattr(tool, "name", "")),
                        policy=source_policy,
                    )
                    and (
                        profile is None
                        or str(getattr(tool, "name", "")) in profile.allowed_tools
                    )
                ]
                response_format = None
                if profile is not None:
                    from langchain.agents.structured_output import ToolStrategy

                    # The framework would retry a schema violation without
                    # bound; the kernel's bounded recovery owns the repair.
                    response_format = ToolStrategy(
                        profile.result_model, handle_errors=False
                    )

                self._graphs[key] = build_kernel_agent(
                    build_tool_chat_model(
                        _kernel_chat,
                        # THE one usage-booking channel: per generation
                        # into the current segment's accumulator.
                        usage_hook=lambda prompt, completion: kernel_deps()
                        .book_usage(prompt, completion),
                    ),
                    tools=tools,
                    system_prompt=(
                        build_agent_kernel_system_prompt(
                            tool_names_by_operation(self._tool_catalog),
                            # What each tool is for: the notes of the tools this variant has, in their order.
                            tool_guidance(self._tool_catalog, [str(getattr(tool, "name", "")) for tool in tools]),
                        )
                        if profile is None
                        else build_work_profile_system_prompt(profile.role_prompt)
                    ),
                    interrupt_on=(
                        decided_as_shown(interrupt_config_for(autonomy, self._tool_catalog)) if profile is None else None
                    ),
                    checkpointer=self._checkpointer.saver(),
                    max_tool_calls=max_tool_calls,
                    response_format=response_format,
                    turn_middleware=self._turn_middleware,
                    # Summarization is graph-compile-time; its TRIGGER is
                    # per-run via the deps ContextVar, so the cache key
                    # stays model-independent.
                    context_keep_messages=(
                        self._platform.kernel_context_keep_messages
                    ),
                )
            return self._graphs[key]


def _final_answer(messages: list[Any]) -> str:
    """The last AI message text of a finished kernel loop."""
    for message in reversed(messages):
        if getattr(message, "type", "") == "ai":
            if getattr(message, "invalid_tool_calls", None):
                continue
            content = getattr(message, "content", "")
            if isinstance(content, str) and content.strip():
                return normalize_writer_markdown(content)
    return ""


def _result_call_names(profile: RoleProfile | None) -> frozenset[str]:
    """Call names under which a role delivers its typed result (no tool runs)."""
    if profile is None:
        return frozenset()
    return frozenset({profile.result_model.__name__})


def role_tool_budget(
    platform: Any, *, depth: str, tier: str, handover: "WorkHandover"
) -> int:
    """THE tool budget of one role run, derived from the size of its subject.

    A role that verifies a run re-reads that run's material, so its work is
    linear in how much material there is — and a constant cannot be linear
    in anything. A measured review role was cut at 110% of a 30-call ceiling
    while its step and token budgets sat near 20%: the ceiling had stopped
    measuring the cost it stands for, and the run that ordered a thorough
    answer got a verification that ran out of room.

    Two bounds keep the derivation honest in both directions. The FLOOR is
    the operator's normal allowance, so no role gets less than a run
    without a derived budget. The CEILING is how far the tier
    that commissioned the role may REACH — its extension ceiling, not its
    base allowance.

    That second choice resolves a real tension in the budget rule, and it is
    written here rather than left to the arithmetic. "Never richer than the
    run that ordered it" read as the base allowance makes floor and ceiling
    coincide for every tier whose base IS the normal allowance — which is
    every tier except the deep one. The derivation would then be inert for
    ``gruendlich``, the default tier, which owes a verification like any
    other: a role would stay on the flat allowance on the path most runs
    take. The extension ceiling is what the operator already declared as the
    most one run of that tier may ever spend; a conversation reaches it by
    asking its user, and a role — which has no user to ask — may reach it
    because the tier was chosen with that maximum in view.

    Where an operator configures a tier ceiling below the normal allowance,
    the floor wins: a role that cannot read is worse than a role that reads
    a little too much.
    """
    _, commissioned, _, _ = configured_kernel_limits(
        platform, depth=depth, tier=tier
    )
    floor = int(platform.kernel_max_tool_calls)
    derived = int(platform.kernel_role_tool_calls_base) + math.ceil(
        float(platform.kernel_role_tool_calls_per_source)
        * role_source_count(handover)
    )
    return min(max(derived, floor), max(int(commissioned), floor))


def _limit_payloads(deps: KernelDeps) -> dict[str, dict[str, Any]]:
    """The three budgets of one run as one mapping, spent and configured.

    ONE projection, because the execution block a client reads and the
    proportion check a binding budget triggers must be looking at the same
    three numbers — a check reading its own copy would report a
    disproportion the surface does not show.
    """
    limits: dict[str, dict[str, Any]] = {}
    if deps.tool_call_limit > 0:
        limits["tool_calls"] = {
            "used": max(0, deps.tool_calls_used),
            "limit": deps.tool_call_limit,
            "ceiling": max(deps.tool_call_limit, deps.tool_call_ceiling),
            "recoverable": True,
            "extendable": deps.tool_call_limit < deps.tool_call_ceiling,
        }
    if deps.step_limit > 0:
        limits["steps"] = {
            "used": max(0, deps.checkpointed_steps),
            "limit": deps.step_limit,
            "ceiling": max(deps.step_limit, deps.step_ceiling),
            "recoverable": True,
            "extendable": deps.step_limit < deps.step_ceiling,
        }
    if deps.token_budget > 0:
        limits["tokens"] = {
            "used": max(0, sum(deps.run_usage().values())),
            "limit": deps.token_budget,
            "ceiling": deps.token_budget,
            "recoverable": False,
            "extendable": False,
            "reason": "operator_ceiling_exactly_once_required",
        }
    return limits


def _log_disproportionate_budget(
    deps: KernelDeps, *, run_kind: str, bound: str
) -> None:
    """Make a budget that bound for the wrong reason visible in the log.

    Nothing else reports it: each limit message states its own number, and a
    ceiling that stops runs while the costs it stands for go unspent reads
    like a run that was simply too big. *bound* names the budget that
    stopped this run; the caller that stopped it knows, and the spent count
    of a budget that rejected a whole batch does not.
    """
    if not bound:
        return
    finding = disproportionate_budget(_limit_payloads(deps), bound=bound)
    if finding:
        log.warning(
            "Run %s (%s): a budget bound while its siblings were barely "
            "spent — %s. The binding limit is not measuring this run's cost.",
            deps.run_id,
            run_kind,
            finding,
        )


def configured_kernel_limits(
    platform: Any,
    *,
    depth: str,
    tier: str,
    handover: "WorkHandover | None" = None,
) -> tuple[int, int, int, int]:
    """Return base/ceiling pairs from operator settings for one run.

    A role run (a *handover* is given) works within the budget
    :func:`role_tool_budget` derives from its subject and the step budget
    that budget prices. Neither extends: a role has no user to ask, so an
    exhausted budget is its typed outcome.

    That pricing is capped by the operator's own step ceiling for the tier.
    The two budgets bound different things and only one of them follows the
    subject: how many calls a role may spend is a THOROUGHNESS question, and
    a thorough subject deserves more; how many graph super-steps any one run
    may take is a CAPACITY question the operator answered once, to bound
    wall clock against the edge timeout its docstring names. A derived
    budget that walked past that answer would be deriving capacity, and
    nobody asked it to. Calls are spent in parallel batches, so the cap
    costs a role turns, not reads.

    The ``schnell`` tier remains intentionally non-extendable: extending its
    step budget would silently turn the advertised seconds-scale route into a
    normal research run. Users can still accept the explicit partial result
    or cancel and submit with another tier.
    """
    if handover is not None:
        tool_base = role_tool_budget(
            platform, depth=depth, tier=tier, handover=handover
        )
        _, _, _, operator_steps = configured_kernel_limits(
            platform, depth=depth, tier=tier
        )
        step_base = min(
            _ANSWER_TURN_SUPERSTEPS + _SUPERSTEPS_PER_TOOL_TURN * tool_base,
            operator_steps,
        )
        return tool_base, tool_base, step_base, step_base
    deep = depth == "deep"
    tool_base = int(
        platform.kernel_max_tool_calls_deep
        if deep
        else platform.kernel_max_tool_calls
    )
    tool_ceiling = max(
        tool_base,
        int(
            getattr(
                platform,
                (
                    "kernel_max_tool_calls_extension_ceiling_deep"
                    if deep
                    else "kernel_max_tool_calls_extension_ceiling"
                ),
                tool_base,
            )
        ),
    )
    step_base = int(
        platform.kernel_max_iterations_deep
        if deep
        else platform.kernel_max_iterations
    )
    step_ceiling = max(
        step_base,
        int(
            getattr(
                platform,
                (
                    "kernel_max_iterations_extension_ceiling_deep"
                    if deep
                    else "kernel_max_iterations_extension_ceiling"
                ),
                step_base,
            )
        ),
    )
    if tier == "schnell":
        step_base = min(
            step_base,
            _ANSWER_TURN_SUPERSTEPS
            + _SUPERSTEPS_PER_TOOL_TURN
            * (_SCHNELL_TOOL_TURNS + _SCHNELL_READ_TURNS),
        )
        step_ceiling = step_base
        tool_ceiling = tool_base
    return tool_base, tool_ceiling, step_base, step_ceiling


def _receipt_title(title: str) -> str:
    """One line of a title; brackets in it would read as a Markdown link or label.

    Round brackets keep the words. A backslash escape is not an option: the web
    renderer reads `\\[ … \\]` as a LaTeX display delimiter and would typeset the
    title as an equation.
    """
    return " ".join(title.split()).replace("[", "(").replace("]", ")")


def _partial_limit_answer(
    gate: AgentLimitGate,
    references: list[dict[str, Any]],
    *,
    language: str,
    documents: Iterable[str] = (),
) -> str:
    """Build a non-generative, explicitly incomplete answer receipt.

    A limit choice must not trigger another unbounded model call. The receipt
    therefore reports only persisted metadata, the sources and the documents
    the run has already written; it makes no new claim and points users to the
    complete evidence ledger for inspection.
    """
    words = {"language": language or ""}
    limit_name = t(
        words,
        "kernel_partial_limit_name_tool_calls"
        if gate.kind == "tool_calls"
        else "kernel_partial_limit_name_steps",
    )
    lines = [
        t(words, "kernel_partial_heading"),
        "",
        t(words, "kernel_partial_intro", limit_name=limit_name),
        "",
    ]
    titles = [_receipt_title(title) for title in documents]
    if titles:
        lines.extend(
            [
                t(words, "kernel_partial_documents_heading"),
                "",
                *(f"- {neutralize_fence_delimiters(title)}" for title in titles),
                "",
            ]
        )
    lines.extend([t(words, "kernel_partial_evidence_heading"), ""])
    if not references:
        lines.append(t(words, "kernel_partial_no_source"))
    else:
        fallback_label = t(words, "kernel_partial_source_fallback_label")
        untitled = t(words, "kernel_partial_source_untitled")
        # Passages of one document share one line: its title five times in a
        # row tells a reader less than the title once with its five labels.
        labels_by_title: dict[str, list[str]] = {}
        for reference in references[:30]:
            label = str(reference.get("label") or fallback_label).strip()
            title = _receipt_title(
                str(
                    reference.get("title")
                    or reference.get("document_title")
                    or reference.get("url")
                    or untitled
                )
            )
            labels_by_title.setdefault(title, []).append(label)
        for title, labels in labels_by_title.items():
            marks = " ".join(f"[{label}]" for label in labels)
            lines.append(f"- {marks} {neutralize_fence_delimiters(title)}")
        omitted = len(references) - 30
        if omitted > 0:
            lines.append(
                t_count(words, "kernel_partial_more_sources", omitted)
            )
    lines.extend(
        [
            "",
            t(words, "kernel_partial_gap_heading"),
            "",
            t(words, "kernel_partial_gap_text"),
        ]
    )
    return normalize_agent_markdown("\n".join(lines))


def _segment_actor_id(context: "RunContext") -> Any:
    """The account of the segment's actor; ``None`` in the modes without user accounts."""
    principal = context.principal
    return principal.user_id if principal is not None else None


def _stage_kernel_memory(deps: KernelDeps, answer: str) -> None:
    """Stage candidate-only long-term memories after a successful run.

    Candidates only — nothing is written to memory without the user's
    later review. The substrate is the run's final answer; the one
    ``run_memory_reflection`` + ``stage_candidates`` path does the work, so
    there is exactly ONE reflection/staging implementation. Optional by
    contract: every failure logs and returns, it can never fail a run
    that already has its answer.
    """
    service = deps.memory
    principal = deps.principal
    if (
        service is None
        or principal is None
        or not deps.memory_opt_in
        or not answer.strip()
    ):
        return
    status = service.status(principal)
    if (
        status.get("provider") == "none"
        or status.get("mode") == "off"
        or not status.get("principal_eligible")
    ):
        return
    from inqtrix.agents import memory_reflection
    from inqtrix.agents.phase_models import MemoryReflection

    provider_models = getattr(deps.llm, "models", None)
    model: str | None = None
    effort: str | None = None
    if provider_models is not None:
        desc = describe_resolution(
            "agent_memory_reflection",
            provider_models,
            "",
            requested_model="",
            requested_effort="",
        )
        model = desc.get("model") or None
        effort = desc.get("effort") or None
    try:
        outcome = memory_reflection.run_memory_reflection(
            deps.llm,
            question=deps.question,
            memo_markdown=answer,
            model=model,
            reasoning_effort=effort,
            timeout=deps.timeout,
            answer_language=deps.answer_language,
        )
    except Exception as exc:  # noqa: BLE001 - candidate staging is optional
        log.warning(
            "Kernel memory reflection failed (error_type=%s).",
            type(exc).__name__,
        )
        # The failure is an EVENT, not just a log line: the reader sees
        # that no memory candidates were staged.
        _memory_words = {
            "language": deps.answer_language.code
        }
        deps.emit(
            ACTIVITY_EVENT,
            {
                "kind": "memory_unavailable",
                "label": t(_memory_words, "agent_memory_label_unavailable"),
                "detail": t(
                    _memory_words, "agent_memory_detail_candidates_failed"
                ),
            },
        )
        return
    deps.book_usage(
        outcome.usage.get("prompt_tokens", 0),
        outcome.usage.get("completion_tokens", 0),
    )
    reflection = outcome.value
    if not isinstance(reflection, MemoryReflection):
        return
    if not reflection.candidates:
        return
    try:
        staged = run_coro(
            service.stage_candidates(
                principal=principal,
                candidates=[
                    candidate.model_dump()
                    for candidate in reflection.candidates
                ],
                source_run_id=deps.run_id,
            )
        )
    except Exception as exc:  # noqa: BLE001 - candidate staging is optional
        log.warning(
            "Kernel memory staging failed (error_type=%s).",
            type(exc).__name__,
        )
        return
    log.info(
        "Kernel memory: %d candidates staged for review.",
        len(staged) if isinstance(staged, list) else 0,
    )


_INLINE_CITATION_LABEL = citation_pattern(AGENT_FAMILIES)
_INLINE_MARKDOWN_URL = re.compile(r"\[[^\]\n]+\]\((https?://[^\s)]+)\)")
_UNRESOLVED_CITATION_MARKER = re.compile(
    r"\[(?:unbelegt|unsupported):[^\]\n]*\]",
    re.IGNORECASE,
)
"""Any unsupported-citation marker, whatever it names: a single label or a
bracket no reader could parse (``[unbelegt: K3–K5]``)."""
_UNRESOLVED_HARD_CLAIM_MARKER = re.compile(
    r"\[(?:unbelegt:\s*harte\s+aussage|unsupported:\s*hard\s+claim)\]",
    re.IGNORECASE,
)


def _result_references(
    answer: str,
    ledger: list[dict[str, Any]],
    *,
    basis: Collection[str] = (),
) -> list[dict[str, Any]]:
    """References the final answer surfaces: cited-only when it cites.

    An answer that carries ``[K#]/[W#]`` labels lists EXACTLY the cited
    subset (no read-everything reference dumps), whoever gathered it: a
    follow-up may cite a source of the turn before it. An answer without
    citation labels lists the basis of its work, and an empty list would
    hide it (quick and conversational answers rarely cite inline): the
    references this run's own source tools gathered (*basis*, the ledger
    ids in ``KernelDeps.gathered_reference_ids``), in ledger order. The
    ledger holds more than that: the references of earlier turns and of
    documents the run read are registered so that their labels stay
    citable. They are never listed for an uncited answer; a status-like
    answer with "21 Quellen", or a follow-up that lists the sources of the
    turn before it, misattributes. One helper for both the answer artifact
    and ``result_state.report_references`` so the run result and the
    rendered artifact can never disagree.  Any presence of unknown inline
    labels disables the uncited-answer basis: mixed answers retain only
    their known cited subset, and unknown-only answers surface no falsely
    attributed references.
    """
    from inqtrix.agents.report_quality import (
        cited_references,
        malformed_citation_brackets,
        unknown_citation_labels,
    )

    unknown = unknown_citation_labels(answer, ledger)
    malformed = malformed_citation_brackets(answer)
    unresolved_marker = bool(
        _UNRESOLVED_CITATION_MARKER.search(answer)
        or _UNRESOLVED_HARD_CLAIM_MARKER.search(answer)
    )
    if unknown:
        log.warning(
            "Answer cites unknown evidence labels (unknown_count=%d).",
            len(unknown),
        )
    cited = cited_references(answer, ledger)
    if unknown or malformed or unresolved_marker:
        return cited
    linked_urls = {
        normalize_url(match.group(1))
        for match in _INLINE_MARKDOWN_URL.finditer(answer)
        if normalize_url(match.group(1))
    }
    if linked_urls:
        return [
            dict(item)
            for item in ledger
            if normalize_url(str(item.get("url") or "")) in linked_urls
        ]
    if cited:
        return cited
    return [dict(item) for item in ledger if KernelDeps.ledger_id(item) in basis]


def _mark_unresolved_citation_labels(
    answer: str,
    unknown: list[str],
    *,
    language: str,
) -> str:
    """Replace unresolved citation syntax with an explicit visible marker.

    An unknown label and a bracket no reader can parse (a range, a slash, a
    prose join) both become ``[unbelegt: ...]`` with their text inside; a
    range is marked, never expanded.
    """
    unresolved = set(unknown)
    marker = t({"language": language}, "kernel_citation_marker_unsupported")
    answer = mark_malformed_citations(answer, marker)
    return _INLINE_CITATION_LABEL.sub(
        lambda match: (
            f"[{marker}: {match.group(1)}]"
            if match.group(1) in unresolved
            else match.group(0)
        ),
        answer,
    )


def _validate_kernel_answer_citations(
    deps: KernelDeps,
    answer: str,
    ledger: list[dict[str, Any]],
) -> str:
    """Boundedly repair final chat citations or mark unresolved labels.

    Canvas writes return a citation error to the bounded kernel loop, giving
    the model one chance to correct the tool call.  A tool-free final chat
    answer has no next loop turn, so it uses the bounded citation repair of
    ``report_quality.validate_and_repair_citations`` once.
    If that call fails or still invents labels, only the unsupported citation
    syntax is replaced with a visible ``unbelegt`` marker; valid labels and
    prose remain unchanged. Internal identifiers this answer INTRODUCED use
    the same bounded repair; an unusable metadata repair is rejected after
    metering rather than publishing the internal catalog as an answer. An
    identifier the user themselves named stays: it is their word, and
    repairing it away would answer a different question than the one asked.
    """
    from inqtrix.agents.prompts import agent_answer_system_prompt
    from inqtrix.agents.report_quality import (
        CitationValidationFailed,
        cited_references,
        introduced_identifiers,
        malformed_citation_brackets,
        unknown_citation_labels,
        validate_and_repair_citations,
        writer_identifiers,
    )
    from inqtrix.exceptions import AgentCancelled
    from inqtrix.harness.contracts.errors import AuthorizationRevoked

    unknown = unknown_citation_labels(answer, ledger)
    malformed = malformed_citation_brackets(answer)
    internal_ids = writer_identifiers(ledger)
    authored_by = deps.user_text()
    leaked_ids = introduced_identifiers(answer, internal_ids, authored_by=authored_by)
    if not unknown and not malformed and not leaked_ids:
        return answer
    language = deps.answer_language.code or ""

    deps.check_abort()
    known_labels = [
        str(reference.get("label") or "")
        for reference in ledger
        if str(reference.get("label") or "")
    ]
    try:
        repaired, usage = validate_and_repair_citations(
            deps.llm,
            markdown=answer,
            known_labels=known_labels,
            internal_reference_ids=internal_ids,
            authored_by=authored_by,
            usage={},
            system=agent_answer_system_prompt(),
            model=deps.model,
            reasoning_effort=deps.reasoning_effort,
            timeout=deps.timeout,
        )
    except CitationValidationFailed as exc:
        deps.book_usage(
            exc.usage.get("prompt_tokens", 0),
            exc.usage.get("completion_tokens", 0),
        )
        if leaked_ids:
            raise
        remaining = unknown_citation_labels(answer, ledger)
        marked = _mark_unresolved_citation_labels(
            answer,
            remaining,
            language=language,
        )
        deps.emit(
            CITATION_VALIDATION_EVENT,
            {
                "status": "degraded",
                "unknown_labels": remaining,
                "malformed_brackets": malformed,
                "resolution": "marked_unsubstantiated",
            },
        )
        return marked
    except (AgentCancelled, AuthorizationRevoked):
        raise
    except Exception as exc:  # noqa: BLE001 — deterministic safe degradation
        if leaked_ids:
            raise CitationValidationFailed(
                "Internal reference metadata could not be removed from the final answer.",
                usage={},
            ) from exc
        log.warning(
            "Bounded citation repair failed (error_type=%s); unresolved "
            "labels are marked.",
            type(exc).__name__,
        )
        remaining = unknown_citation_labels(answer, ledger)
        marked = _mark_unresolved_citation_labels(
            answer,
            remaining,
            language=language,
        )
        deps.emit(
            CITATION_VALIDATION_EVENT,
            {
                "status": "degraded",
                "unknown_labels": remaining,
                "malformed_brackets": malformed,
                "resolution": "marked_unsubstantiated",
            },
        )
        return marked

    deps.book_usage(
        usage.get("prompt_tokens", 0),
        usage.get("completion_tokens", 0),
    )
    deps.emit(
        CITATION_VALIDATION_EVENT,
        {
            "status": "repaired",
            "unknown_labels": unknown,
            "malformed_brackets": malformed,
            "resolution": "bounded_repair",
        },
    )
    if (unknown or malformed) and not cited_references(repaired, ledger):
        # A valid repair may remove an unsupported label when no honest
        # replacement exists. Preserve that fact in the rendered answer so
        # the reference projector cannot mistake it for an originally
        # citation-free answer and attach the whole ledger.
        words = {"language": language}
        marker = t(words, "kernel_citation_marker_unsupported")
        markers = ", ".join(
            [f"[{marker}: {label}]" for label in unknown]
            + [f"[{marker}: {bracket[1:-1].strip()}]" for bracket in malformed]
        )
        notice = t(words, "kernel_citation_removed_notice", markers=markers)
        repaired = normalize_writer_markdown(f"{repaired}\n\n{notice}")
    return repaired


def _show_answer_draft(deps: KernelDeps, answer: str) -> None:
    """Show the reader the answer the review is about to check.

    The draft is the answer after the citation check the published answer
    passes too, emitted whole as one durable event before the review
    starts; the published answer replaces it when it is ready. The review
    itself reads *answer* as the model wrote it, which the checkpoint
    reproduces on every segment, while the check may repair through a model
    call that would not. A segment that re-enters after its review role
    parked the run showed the draft before the park. A draft whose check
    fails is not shown; the published answer passes the same check again.
    """
    from inqtrix.agents.kernel.review_pass import role_child_known
    from inqtrix.agents.report_quality import CitationValidationFailed, cited_references
    from inqtrix.runs.shared import answer_artifact_id, answer_draft_id

    if role_child_known(deps.run_service, deps.run_id):
        return
    ledger = list(deps.evidence_refs.values())
    try:
        draft = _validate_kernel_answer_citations(deps, answer, ledger)
    except CitationValidationFailed as exc:
        log.warning(
            "Run %s: the answer draft is not shown; its citation check "
            "failed (error_type=%s). The reader waits for the reviewed answer.",
            deps.run_id,
            type(exc).__name__,
        )
        return
    deps.emit(
        ANSWER_DRAFT_EVENT,
        {
            "artifact_id": answer_artifact_id(deps.run_id),
            "draft_id": answer_draft_id(deps.run_id),
            "markdown": draft,
            "reference_labels": [
                label
                for ref in cited_references(draft, ledger)
                if (label := str(ref.get("label") or "").strip())
            ],
        },
    )


def _request_user_text(request: "RunRequest") -> str:
    """The user's own words on the durable request, beside the question.

    Read from the request rather than from the hydrated session context:
    the payload is rebuilt from storage for every attempt, while the
    context pack is built only where a segment composes a user message.
    The canvas comment carries the passage the user selected AND what they
    wrote about it - both are their text, and an id may stand in either. The
    comments are the notes the submitting user queued in the composer and
    sent with this request, so they are the run's own user's words also on
    a canvas other people edit.

    ``history`` is a transcript of both voices and is projected to its user
    lines; everything else here is wholly user-written.
    """
    from inqtrix.agents.report_quality import user_authored_text

    canvas = request.canvas_context
    return user_authored_text(
        *(
            text for text in (
                request.report_requirement,
                *(
                    f"{comment.quote}\n{comment.comment}"
                    for comment in (canvas.comments if canvas is not None else ())
                ),
            ) if text
        ),
        history=request.history,
    )


def _kernel_consent_reason(deps: KernelDeps) -> str:
    """Canonical consent-policy label before any per-call decision."""
    return (
        "autonomous_policy"
        if deps.autonomy == "autonomous"
        else "permission_policy"
    )


def _asserted_execution_snapshot(
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    """A tool-boundary snapshot must be the COMPLETE triple: clients
    replace all three layers on arrival, so a partial dict would erase
    the layers it omits."""
    missing = {"current_node", "phase", "execution"} - set(snapshot)
    if missing:
        raise ValueError(
            f"execution snapshot missing keys: {sorted(missing)}"
        )
    return snapshot


async def _observe_update(
    deps: KernelDeps,
    update: dict[str, Any],
    execution_snapshot: Callable[[], dict[str, Any]],
    presentations: Mapping[str, Presentation],
) -> list[Any]:
    """Emit follow-the-agent events from one stream update; return interrupts.

    THE one place the raw update stream is interpreted: tool identity ->
    deterministic localized narration and started event (redacted args
    preview), tool results -> finished (with the fresh execution snapshot,
    so the desk's limit readouts advance at tool boundaries instead of
    only at phase changes), todo state -> todo.updated. Model prose never
    becomes narration. Events are signals — clients refetch, so a
    replayed duplicate is harmless.
    """
    if "__interrupt__" in update:
        return list(update["__interrupt__"])
    for delta in update.values():
        if not isinstance(delta, dict):
            continue
        for message in delta.get("messages") or []:
            role = getattr(message, "type", "")
            if role == "ai":
                tool_calls = getattr(message, "tool_calls", None) or []
                message_id = str(getattr(message, "id", "") or "")
                # No intent sentence here (was: four fixed phrases chosen
                # by tool set, re-appended every turn). The tool row below
                # carries tool identity and the argument preview — the same
                # facts, once, derived from the accepted call, never from
                # provider prose.
                #
                # A todo update travels in the SAME turn as the call it
                # frames (the doctrine asks for exactly that), so the list
                # the sibling rows should point at is in this message's
                # write_todos arguments — not in the list the graph will
                # only report after the tool node ran.
                for call in tool_calls:
                    if not isinstance(call, dict):
                        continue
                    if str(call.get("name", "")) != "write_todos":
                        continue
                    todo_args = call.get("args", {})
                    listed = (
                        todo_args.get("todos")
                        if isinstance(todo_args, dict)
                        else None
                    )
                    if isinstance(listed, list):
                        deps.todo_in_progress_index = _todo_in_progress_index(
                            listed
                        )
                for index, call in enumerate(tool_calls):
                    if not isinstance(call, dict):
                        continue
                    invocation_id = _tool_call_invocation_id(
                        message_id, call, index
                    )
                    if invocation_id in deps.emitted_tool_start_ids:
                        continue
                    deps.emitted_tool_start_ids[invocation_id] = str(
                        call.get("name", "") or ""
                    )
                    # Derivation-true live advance: each NEW invocation
                    # in the update stream is one checkpointed model tool
                    # call. Segment starts overwrite this from the
                    # checkpoint, and the dedup set (seeded from the same
                    # checkpoint) keeps replays from double-counting.
                    if str(call.get("name", "") or "") not in _result_call_names(
                        deps.work_profile
                    ):
                        deps.tool_calls_used += 1
                        deps.tool_call_ordinals[invocation_id] = deps.tool_calls_used
                    args = call.get("args", {})
                    args = args if isinstance(args, dict) else {}
                    presentation = presentations.get(str(call.get("name", "") or ""))
                    preview = _row_preview(presentation, args, deps)
                    document_id = _row_document_id(presentation, args, deps)
                    await deps.aemit(
                        TOOL_STARTED_EVENT,
                        {
                            "tool": str(call.get("name", "")),
                            "tool_call_id": invocation_id,
                            "invocation_id": invocation_id,
                            "args_preview": preview,
                            # The client names a canvas document by the
                            # title it knows; the id travels as data.
                            **({"artifact_id": document_id} if document_id else {}),
                            # Which todo this call serves — the first
                            # in_progress item of the last reported list.
                            **(
                                {"todo_index": deps.todo_in_progress_index}
                                if deps.todo_in_progress_index is not None
                                else {}
                            ),
                        },
                    )
            elif role == "tool":
                if (getattr(message, "additional_kwargs", None) or {}).get(REJECTED_TOOL_ARGUMENTS_FLAG):
                    continue
                content = getattr(message, "content", "")
                invocation_id = str(
                    getattr(message, "tool_call_id", "") or ""
                )
                if not invocation_id:
                    invocation_id = str(getattr(message, "id", "") or "")
                if invocation_id in deps.emitted_tool_finish_ids:
                    continue
                deps.emitted_tool_finish_ids.add(invocation_id)
                # Coverage travels in the checkpointed tool artifact, never
                # in relayed text: the ledger the judge and the snapshot
                # read advances here for NEW results; segment starts
                # rebuild it from the checkpoint (same dedup as above).
                deps.source_coverage.absorb_many(
                    coverage_records_from_artifact(getattr(message, "artifact", None))
                )
                finished_tool = str(
                    getattr(message, "name", "")
                    or deps.emitted_tool_start_ids.get(invocation_id, "")
                )
                ordinal = deps.tool_call_ordinals.get(invocation_id)
                await deps.aemit(
                    TOOL_FINISHED_EVENT,
                    {
                        "tool": finished_tool,
                        # A role's typed result is no step of its work: a
                        # delegating parent never shows it as one.
                        **(
                            {"result_call": True}
                            if finished_tool in _result_call_names(deps.work_profile)
                            else {}
                        ),
                        # Which call this is, so a delegating parent samples
                        # a batch of parallel calls by position, not by the
                        # one counter they share.
                        **({"call_ordinal": ordinal} if ordinal is not None else {}),
                        "tool_call_id": invocation_id,
                        "invocation_id": invocation_id,
                        # A failure the model reads as text is no finished
                        # step: the row settles as failed (the one
                        # contract, SOURCE_TOOL_FAILURE_PREFIXES).
                        "status": (
                            "error"
                            if failed_tool_message(message)
                            else str(getattr(message, "status", "") or "success")
                        ),
                        "result_preview": clip(str(content), _RESULT_PREVIEW_LIMIT),
                        "snapshot": execution_snapshot(),
                    },
                )
        todos = delta.get("todos")
        if isinstance(todos, list):
            deps.todo_in_progress_index = _todo_in_progress_index(todos)
            await deps.aemit(
                TODO_UPDATED_EVENT,
                {
                    "todos": [
                        {
                            "content": str(item.get("content", "")),
                            "status": str(item.get("status", "")),
                        }
                        for item in todos
                        if isinstance(item, dict)
                    ]
                },
            )
    return []


def _tool_call_invocation_id(
    message_id: str,
    call: dict[str, Any],
    ordinal: int,
) -> str:
    """Return the provider id or a deterministic fallback invocation id."""
    explicit = str(call.get("id", "") or "")
    if explicit:
        return explicit
    identity = {
        "args": call.get("args", {}),
        "message_id": message_id,
        "name": str(call.get("name", "") or ""),
        "ordinal": ordinal,
    }
    digest = hashlib.sha1(
        json.dumps(
            identity,
            default=str,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:20]
    return f"call_{digest}"


def _tool_approval_id(run_id: str, interrupt_id: str) -> str:
    """Deterministic approval id of one HITL gate.

    The langgraph interrupt id is stable across re-entry and rebuilt
    agents (harness contract test) and already hash-shaped — no extra
    digest needed."""
    return f"apr_{run_id[-12:]}_tool_{interrupt_id[:12]}"


def _pending_interrupt(snapshot: Any) -> tuple[Any, str]:
    """The interrupt a parked segment waits on, as its value and its id.

    One reading for the resume value and for the calls an approval card showed, so both
    speak of the same interrupt.
    """
    raw: Any = None
    interrupt_id = ""
    for task in snapshot.tasks:
        for intr in task.interrupts:
            raw = intr.value
            interrupt_id = str(intr.id)
            break
    return raw, interrupt_id


def _hitl_decisions(
    approval: Any, *, action_count: int
) -> list[dict[str, Any]]:
    """Map one decided approval row onto HITL resume decisions.

    Approve/reject fan out over ALL actions of the gate (one row
    approves the whole batch); an edit is validated to exactly one
    action by the service, so its mapping is single-action by
    construction.
    """
    if approval.decision == "approve":
        return [{"type": "approve"} for _ in range(action_count)]
    if approval.decision == "reject":
        decision: dict[str, Any] = {"type": "reject"}
        if approval.note:
            decision["message"] = approval.note
        return [dict(decision) for _ in range(action_count)]
    if approval.decision == "edit":
        edited = (approval.decision_payload.get("actions") or [{}])[0]
        return [
            {
                "type": "edit",
                "edited_action": {
                    "name": str(edited.get("tool", "")),
                    "args": dict(edited.get("args") or {}),
                },
            }
        ]
    raise RuntimeError(
        f'Unknown tool decision {approval.decision!r} for approval {approval.approval_id}.'
    )


def _checkpointed_usage(snapshot: Any) -> dict[str, int]:
    """Recover known cumulative spend from the same durable checkpoint.

    The kernel aggregate includes auxiliary model calls and other recorded
    kernel work. Graphs without that aggregate use their message receipts.
    An invalid aggregate is an error, never a silent reset of the budget.
    """
    totals = {"prompt_tokens": 0, "completion_tokens": 0}
    if snapshot is None or not snapshot.values:
        return totals
    if KERNEL_USAGE_STATE in snapshot.values:
        stored = snapshot.values[KERNEL_USAGE_STATE]
        if not isinstance(stored, dict) or any(
            type(stored.get(key)) is not int or stored[key] < 0 for key in totals
        ):
            raise ValueError("Checkpointed kernel usage is invalid.")
        return {key: stored[key] for key in totals}
    for message in snapshot.values.get("messages") or []:
        input_tokens, output_tokens = counted_usage_of_message(message)
        totals["prompt_tokens"] += input_tokens
        totals["completion_tokens"] += output_tokens
    return totals


def _reactivate_editor_read_receipts(deps: KernelDeps, snapshot: Any) -> None:
    """Rebuild editor read receipts and read modes from checkpointed ToolMessages.

    Same trust template as ``_reactivate_loaded_skills``: only the
    PRODUCING TOOLS mint receipts — a marker-shaped line relayed by any
    other tool (web answers carry attacker-controlled text verbatim)
    must never count as a read. Unlike a lost skill RESTRICTION, a lost
    receipt is only a lost PERMISSION: a corrupt marker is skipped with
    a warning and the model simply has to read again — no abort.

    The content mode of a read comes only from the producing tool's own
    record in the artifact of the same message (``EDITOR_READ_RECORD``),
    and only when that record names the document and revision of the
    message's marker; the result text, which carries document content,
    never counts. The last read wins, as for the receipt: a read without
    such a record (one stored before reads recorded the mode) leaves the
    mode unknown, and a proposal to that document asks for approval as
    before. A resumed segment so judges a proposal the way the segment
    that read did.
    """
    from inqtrix.agents.kernel.projections.editor import EDITOR_READ_MARKER, EDITOR_READ_TOOLS

    if snapshot is None or not snapshot.values:
        return
    prefix = EDITOR_READ_MARKER.split("{", 1)[0]
    for message in snapshot.values.get("messages") or []:
        if getattr(message, "type", "") != "tool":
            continue
        if getattr(message, "name", "") not in EDITOR_READ_TOOLS:
            continue
        content = str(getattr(message, "content", "") or "")
        if not content.startswith(prefix):
            continue
        marker_body = content[len(prefix):].split("]", 1)[0]
        document_id, separator, revision = marker_body.rpartition("@")
        if not document_id or not separator or not revision.isdigit():
            log.warning(
                "Editor read receipt has no valid checkpoint marker; it is not "
                "reconstructed, and a new read is required."
            )
            continue
        deps.editor_read_receipts[document_id] = int(revision)
        content_mode = _recorded_read_mode(message, document_id, int(revision))
        if content_mode is None:
            deps.editor_read_modes.pop(document_id, None)
        else:
            deps.editor_read_modes[document_id] = content_mode


def _recorded_read_mode(message: Any, document_id: str, revision: int) -> str | None:
    """The content mode a read tool recorded for its own read, or ``None``.

    ``None`` when the message carries no record, and when the record does
    not name the marker's document and revision; the latter is logged,
    because only the read tools write that record.
    """
    from inqtrix.agents.kernel.projections.editor import EDITOR_READ_RECORD

    artifact = getattr(message, "artifact", None)
    record = artifact.get(EDITOR_READ_RECORD) if isinstance(artifact, dict) else None
    if record is None:
        return None
    if isinstance(record, dict):
        content_mode = record.get("content_mode")
        recorded_revision = record.get("revision")
        if (
            record.get("document_id") == document_id
            and type(recorded_revision) is int
            and recorded_revision == revision
            and isinstance(content_mode, str)
            and content_mode
        ):
            return content_mode
    log.warning(
        "Editor read record does not match its checkpoint marker; the read's "
        "content mode is not reconstructed."
    )
    return None


def _turn_bases(
    deps: KernelDeps, canvases: list[Any], messages: list[Any]
) -> dict[str, str | None]:
    """Per canvas this run did not write alone: its stored text before the
    run's first write to it, or ``None`` when that cannot be told.

    Same trust template as ``_recorded_read_mode``: only the producing
    tool's own record counts, the ``CANVAS_WRITE_RECORD`` in the artifact of
    a ``write_canvas`` ToolMessage of this run's state, never a result
    text. The state holds every segment of the run (a clarification, an
    approval, a child or the review role parks in the same thread), and
    never a receipt of an earlier run.

    A canvas's receipts must reach without a gap from the first one's
    ``from_revision`` (the base) to the revision under review. A revision
    in between that another writer stored (the user during a clarification,
    another run) breaks the chain, and so does a write without a receipt (a
    run that wrote before receipts existed). Base 0 is a canvas this run
    created and wrote alone: no entry, fully revisable like the chat
    answer. Base N is read from the store by this run's id; a read that
    fails leaves the canvas undeterminable. An undeterminable canvas is
    logged with its cause and id, never with text, and the review reports
    its findings instead of applying them.
    """
    from inqtrix.agents.kernel.projections.canvas import CANVAS_WRITE_RECORD

    written: dict[str, set[tuple[int, int]]] = {}
    for message in messages:
        if getattr(message, "type", "") != "tool" or getattr(message, "name", "") != "write_canvas":
            continue
        artifact = getattr(message, "artifact", None)
        record = artifact.get(CANVAS_WRITE_RECORD) if isinstance(artifact, dict) else None
        if record is None:
            continue
        fields = record if isinstance(record, dict) else {}
        artifact_id = fields.get("artifact_id")
        start = fields.get("from_revision")
        end = fields.get("revision")
        if not (
            isinstance(artifact_id, str) and artifact_id
            and type(start) is int and type(end) is int
            and start >= 0 and end == start + 1
        ):
            log.warning("A canvas write receipt is malformed; it is not counted.")
            continue
        written.setdefault(artifact_id, set()).add((start, end))
    bases: dict[str, str | None] = {}
    for item in canvases:
        steps = sorted(written.get(item.artifact_id, ()))
        reviewed = int(item.revision)
        chained = (
            bool(steps)
            and steps[-1][1] == reviewed
            and all(later[0] == earlier[1] for earlier, later in zip(steps, steps[1:]))
        )
        if not chained:
            log.warning(
                "The review scope of canvas %s is not determinable: the run's "
                "write receipts do not reach revision %d without a gap; its "
                "findings are reported, not applied.",
                item.artifact_id,
                reviewed,
            )
            bases[item.artifact_id] = None
            continue
        base = steps[0][0]
        if base == 0:
            continue
        try:
            stored, _revisions = run_coro(
                deps.control.get_artifact(deps.run_id, item.artifact_id, revision=base)
            )
        except Exception as exc:  # noqa: BLE001 — an unread base only narrows the review
            log.warning(
                "The review scope of canvas %s is not determinable: its base "
                "revision %d cannot be read (error_type=%s); its findings are "
                "reported, not applied.",
                item.artifact_id,
                base,
                type(exc).__name__,
            )
            bases[item.artifact_id] = None
            continue
        bases[item.artifact_id] = str(stored.content_markdown or "")
    return bases


def _checkpointed_steps(snapshot: Any) -> int:
    """Return the cumulative committed LangGraph super-step coordinate."""
    if snapshot is None:
        return 0
    metadata = getattr(snapshot, "metadata", None) or {}
    try:
        # LangGraph starts at -1 before the first committed graph step.
        return max(0, int(metadata.get("step", -1)) + 1)
    except (TypeError, ValueError):
        return 0


def _checkpointed_tool_call_count(
    snapshot: Any, *, uncounted: frozenset[str] = frozenset()
) -> int:
    """Count all model-requested calls from checkpointed AI messages."""
    if snapshot is None or not snapshot.values:
        return 0
    from inqtrix.agents.kernel.middleware import requested_tool_calls

    return requested_tool_calls(
        snapshot.values.get("messages") or [], uncounted=uncounted
    )


def _checkpointed_tool_event_ids(
    snapshot: Any,
) -> tuple[dict[str, str], set[str]]:
    """Reconstruct durable logical tool events from checkpointed messages."""
    starts: dict[str, str] = {}
    finishes: set[str] = set()
    if snapshot is None or not snapshot.values:
        return starts, finishes
    for message in snapshot.values.get("messages") or []:
        if isinstance(message, dict):
            role = str(message.get("role") or message.get("type") or "")
            message_id = str(message.get("id", "") or "")
            calls = message.get("tool_calls") or []
            tool_call_id = str(message.get("tool_call_id", "") or "")
        else:
            role = str(getattr(message, "type", "") or "")
            message_id = str(getattr(message, "id", "") or "")
            calls = getattr(message, "tool_calls", None) or []
            tool_call_id = str(
                getattr(message, "tool_call_id", "") or ""
            )
        if role in {"ai", "assistant"}:
            for index, call in enumerate(calls):
                if isinstance(call, dict):
                    starts[
                        _tool_call_invocation_id(message_id, call, index)
                    ] = str(call.get("name", "") or "")
        elif role == "tool":
            additional = (
                message.get("additional_kwargs", {})
                if isinstance(message, dict)
                else getattr(message, "additional_kwargs", {})
            )
            if additional.get(REJECTED_TOOL_ARGUMENTS_FLAG):
                continue
            finishes.add(tool_call_id or message_id)
    finishes.discard("")
    return starts, finishes


def _checkpointed_tool_use_counts(snapshot: Any) -> dict[str, int]:
    """Rehydrate cumulative source-tool usage from persisted tool messages.

    SUCCESS-only, mirroring the live counter (which increments after a
    successful invoke): failed calls persist as visible failure texts
    (``SOURCE_TOOL_FAILURE_PREFIXES``) or error-status ToolMessages and
    must not count as a use of the source or arm the sufficiency judge on
    resume. A tier's search caps read their own counters
    (:func:`_checkpointed_web_searches`,
    :func:`_checkpointed_knowledge_searches`), not this one.
    """
    from inqtrix.agents.source_policy import (
        BATCH_TOOL_NAME,
        KNOWLEDGE_TOOL_NAMES,
        UNCOUNTED_SOURCE_TOOLS,
        WEB_TOOL_NAMES,
    )

    counts = {"web": 0, "knowledge": 0}
    for message in _succeeded_tool_messages(snapshot):
        name = str(getattr(message, "name", "") or "")
        if name in UNCOUNTED_SOURCE_TOOLS:
            continue
        if name == BATCH_TOOL_NAME:
            for source in _batch_source_uses(message):
                counts[source] += 1
        elif name in WEB_TOOL_NAMES:
            counts["web"] += 1
        elif name in KNOWLEDGE_TOOL_NAMES:
            counts["knowledge"] += 1
    return counts


def _batch_source_uses(message: Any) -> list[str]:
    """The sources a stored batch of subtasks reached, each once.

    The running batch names them in the artifact of its tool message
    (:data:`~inqtrix.agents.kernel.projections.children.SOURCE_USES`) and records each
    once, so a resumed run reads the same counters from there. A batch
    stored before it named its sources counts as it always did: one use of
    the web.
    """
    from inqtrix.agents.kernel.projections.children import SOURCE_USES

    artifact = getattr(message, "artifact", None)
    uses = artifact.get(SOURCE_USES) if isinstance(artifact, dict) else None
    if not isinstance(uses, list):
        return ["web"]
    return [source for source in ("web", "knowledge") if source in uses]


def _checkpointed_web_searches(snapshot: Any) -> int:
    """Rehydrate the instant web searches this run executed itself.

    The live counter's rule (:attr:`KernelDeps.web_searches`): one per
    successful ``web_instant``. A delegated research is a budget use of the
    web, not a search of this run; its child reports its own.
    """
    return sum(1 for name in _succeeded_tool_names(snapshot) if name == "web_instant")


def _checkpointed_knowledge_searches(snapshot: Any) -> int:
    """Rehydrate the knowledge-base searches this run executed itself.

    The live counter's rule (:attr:`KernelDeps.knowledge_searches`): one per
    successful ``search_project_knowledge``. A document read or a citation
    uses the knowledge source and is no search.
    """
    return sum(
        1 for name in _succeeded_tool_names(snapshot)
        if name == "search_project_knowledge"
    )


def _succeeded_tool_messages(snapshot: Any) -> Iterator[Any]:
    """The checkpointed tool messages of the calls that succeeded, in order."""
    if snapshot is None or not snapshot.values:
        return
    for message in snapshot.values.get("messages") or []:
        if getattr(message, "type", "") != "tool" or failed_tool_message(message):
            continue
        yield message


def _succeeded_tool_names(snapshot: Any) -> Iterator[str]:
    """The names of the checkpointed tool calls that succeeded, in order."""
    for message in _succeeded_tool_messages(snapshot):
        yield str(getattr(message, "name", "") or "")


def _checkpointed_source_coverage(snapshot: Any) -> SourceCoverageLedger:
    """Rebuild the source coverage ledger from checkpointed tool artifacts.

    Only the PRODUCING READERS attach coverage records, and only as the
    checkpointed ``ToolMessage.artifact`` (the source-receipt template):
    relayed text can neither add nor close coverage. Error-status
    messages carry no records by construction, so nothing is filtered by
    text here.
    """
    ledger = SourceCoverageLedger()
    if snapshot is None or not snapshot.values:
        return ledger
    for message in snapshot.values.get("messages") or []:
        if getattr(message, "type", "") != "tool":
            continue
        ledger.absorb_many(
            coverage_records_from_artifact(getattr(message, "artifact", None))
        )
    return ledger


def _hydrate_document_analyses(deps: KernelDeps, snapshot: Any) -> None:
    """Give a segment the reading records of the run's stored analyses and
    the windows they claimed, so the run's window budget spans segments."""
    deps.document_analyses = _checkpointed_document_analyses(snapshot)
    deps.document_windows_used = windows_granted(deps.document_analyses)


def _checkpointed_document_analyses(snapshot: Any) -> list[dict[str, Any]]:
    """Rebuild the reading records of the run's document analyses.

    Only the producing tool's checkpointed artifact counts, as for the
    coverage ledger: a record another tool relays is no reading of this
    run. A failed analysis counts too, because the windows it claimed
    stay claimed.
    """
    if snapshot is None or not snapshot.values:
        return []
    return records_of(
        getattr(message, "artifact", None)
        for message in snapshot.values.get("messages") or []
        if getattr(message, "type", "") == "tool"
        and getattr(message, "name", "") == ANALYSIS_TOOL_NAME
    )


def _recover_clarified_answers(deps: KernelDeps, snapshot: Any) -> None:
    """Re-read what the user already answered, from the checkpoint.

    ``deps`` is rebuilt for EVERY segment, and every approval gate starts
    a new one — so an answer given before a gate was gone by the time the
    coverage judge ran, and the judge reported a gap the user had already
    closed. The answer itself is durable: it is the ToolMessage
    ``ask_user`` returned. Read it back like the loaded-skill markers,
    and trust the PRODUCING TOOL rather than the text — other tools
    relay provider-controlled text verbatim.
    """
    if snapshot is None or not snapshot.values:
        return
    for message in snapshot.values.get("messages") or []:
        if getattr(message, "type", "") != "tool":
            continue
        if getattr(message, "name", "") != "ask_user":
            continue
        content = str(getattr(message, "content", "") or "").strip()
        if not content or content not in deps.clarified_answers:
            if content:
                deps.clarified_answers.append(content)


def kernel_workflow(runner: KernelAgentAlgorithm) -> WorkflowDefinition:
    """The agent kernel as a declared workflow: no chat peer, and its export keeps only the metrics it measures."""
    return WorkflowDefinition(
        workflow_id="agent_kernel",
        contract_version=8,
        display_name="Agent-Kernel",
        supports_chat_completions=False,
        terminal_node=_KERNEL_NODE,
        runner=runner,
        research_metrics=False,
        # Research and knowledge children, and the roles, which run as kernels of their own.
        child_workflows=frozenset({"research", "knowledge", "agent_kernel"}),
    )
