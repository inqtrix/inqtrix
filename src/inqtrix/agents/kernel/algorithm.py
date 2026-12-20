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

import dataclasses
import json
import logging
import math
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import aclosing
from datetime import datetime, timezone
from functools import partial
from typing import TYPE_CHECKING, Any

from inqtrix import aio

from inqtrix.prompt_language import resolve_answer_language
from inqtrix.constants import REASONING_TIMEOUT
from inqtrix.harness.contracts.errors import (
    AuthorizationRevoked, BudgetExhausted, CheckpointInputUnsafe, CheckpointOrderUnsafe, CheckpointTypeBlocked,
)
from inqtrix.agents.clarification import run_clarifications
from inqtrix.harness.contracts.ports import ApprovalNotFound, ApprovalRecord
from inqtrix.agents.document_table import (
    ANALYSIS_TOOL_NAME,
    analysed_documents,
    records_of,
    windows_granted,
)
from inqtrix.agents.context_sources import SourceCoverageLedger
from inqtrix.harness.contracts.sources import coverage_records_from_artifact, is_run_archive
from inqtrix.agents.kernel.deps import (
    KernelDeps,
    acall_operation,
    named_tools,
    kernel_policy,
    run_coro,
)
from inqtrix.harness import (
    AnswerStreamWriter,
    EventPhaseReporter,
    UnknownOperation,
    always_gated_tools,
    gate_stamp,
    operation_of,
    phase_progress,
    phase_rows,
    read_only_tools,
    tool_guidance,
    tool_names_by_operation,
    tool_presentations,
    tool_rules,
    tools_by_trusted_artifact,
)
from inqtrix.harness.contracts.operations import Presentation, TargetKind, TrustedArtifact
from inqtrix.harness.contracts.ports import CLARIFICATION_INTERRUPT, TOOL_APPROVAL_INTERRUPT
from inqtrix.harness.contracts.workflows import CHILDREN_INTERRUPT, WorkflowDefinition, WorkflowPhase
from inqtrix.agents.kernel.review_pass import (
    AwaitingReview,
    ModelCall,
    ReviewHost,
    ReviewSubject,
    assess_review,
    emit_review_findings,
    located_results,
    marked_results,
    report_facts,
    request_review,
    review_findings,
    revise_outputs,
    revision_state,
    unapplied_findings,
)
from inqtrix.agents.kernel.projections.children import kernel_child_port
from inqtrix.agents.kernel.segment_host import KernelSegmentHost
from inqtrix.agents.kernel.tool_host import build_kernel_tools
from inqtrix.harness.contracts.markers import failed_tool_message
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
    effective_extended_limit,
    effective_tool_grants,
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
from inqtrix.agents.run_outcome import outcome_id, send_outcome
from inqtrix.agents.telemetry import COMPACTION_PURPOSE
from inqtrix.agents.skills_runtime import (
    skill_model_pins,
    strictest_requires_plan,
)
from inqtrix.agents.presets import TIER_PRESETS, has_higher_tier, main_effort, review_required
from inqtrix.harness.contracts.tiers import TierId
from inqtrix.content.skills import SkillNotFound, model_may_activate
from inqtrix.i18n import t, t_count
from inqtrix.observability import semconv
from inqtrix.observability.context import bind_purpose, current_purpose
from inqtrix.observability.otel import enrich_current_span, phase_span
from inqtrix.harness.contracts.model import ModelDelta, ModelRequest
from inqtrix.providers.gateway import ModelGateway, resolution_event, turn_from_reply
from inqtrix.providers.base import (
    provider_cancel_scope,
)
from inqtrix.urls import normalize_url, scrub_credential_urls
from inqtrix.harness.contracts.budget import BudgetMeter, BudgetPurpose, current_budget_guard
from inqtrix.harness.contracts.untrusted_content import neutralize_fence_delimiters
from inqtrix.harness.contracts.events import (
    ANSWER_DRAFT_EVENT,
    APPROVAL_REQUESTED_EVENT,
    ARTIFACT_UPDATED_EVENT,
    CANVAS_CONTEXT_ATTACHED_EVENT,
    CITATION_VALIDATION_EVENT,
    CLARIFICATION_REQUESTED_EVENT,
    LIMIT_DECIDED_EVENT,
    LIMIT_REACHED_EVENT,
    REQUIREMENT_ATTACHED_EVENT,
    SNAPSHOT_EVENT,
    artifact_event_payload,
)
from inqtrix.harness.contracts.narration import NarrationKind, RelatedKey
from inqtrix.harness.contracts.segments import (
    CHECKPOINT_CLAIM, CheckpointClaim, CheckpointView, GraphVariant, ParkedInterrupt, SegmentRequest,
)

if TYPE_CHECKING:
    from inqtrix.harness.contracts.context import AnswerOutlet
    from inqtrix.harness.contracts.segments import SegmentRunner
    from inqtrix.harness.contracts.control import AgentControlStore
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

KERNEL_PHASES: tuple[WorkflowPhase, ...] = (
    WorkflowPhase(
        phase_id="research", label_key="agent.phases.research", budget_purpose=BudgetPurpose.SEARCH,
        optional=True,
    ),
    WorkflowPhase(
        phase_id="read_evidence", label_key="agent.phases.readEvidence", budget_purpose=BudgetPurpose.EXTRACTION,
        optional=True,
    ),
    WorkflowPhase(
        phase_id="write", label_key="agent.phases.write", budget_purpose=BudgetPurpose.ANSWER,
        routing_node=_KERNEL_NODE,
    ),
    WorkflowPhase(
        phase_id="review", label_key="agent.phases.review", budget_purpose=BudgetPurpose.REVIEW,
        routing_node="agent_deep_review", optional=True,
    ),
    WorkflowPhase(
        phase_id="revise", label_key="agent.phases.revise", budget_purpose=BudgetPurpose.ANSWER,
        routing_node="agent_deep_review", optional=True,
    ),
)
"""The phases of a kernel run: the hints of its tools' calls open ``research`` and ``read_evidence``
(``Presentation.phase_hint``); its answer turn runs ``write``, its review pass ``review`` and ``revise``
inside it. Only ``write`` comes in every run. A segment knows them (``KernelDeps.phase_ids``), so a
transcript line may name one."""


def _kernel_phase_span(deps: KernelDeps) -> Callable[[str, str], Any]:
    """The span of each phase block of a kernel segment (``harness.phases.PhaseSpan``).

    A model turn is the answer turn only once it ended, and the ``write`` block opens after it: its span
    starts where the segment's latest model turn began (``KernelDeps.turn_started_ns``), so it holds the
    call that wrote the answer and the work after it. Without a turn in the segment it starts with the block.
    """

    def span(phase_id: str, purpose: str) -> Any:
        return phase_span(phase_id, purpose, start_time=deps.turn_started_ns if phase_id == "write" else None)

    return span


_WAITING_STATUS_BY_ORIGIN = {
    CLARIFICATION_INTERRUPT: "waiting_for_input",
    TOOL_APPROVAL_INTERRUPT: "waiting_for_approval",
    CHILDREN_INTERRUPT: "waiting_for_children",
}

APPROVAL_RULES_CHANGED = "The approval rules changed while the run waited for this decision; start the run again."
"""Why a resume fails when its card was asked under other rules than the ones in force, or carries no stamp of them."""


def _target_title(deps: KernelDeps, kind: TargetKind, item_id: str) -> str:
    """The title the run knows for *item_id* as a target of *kind*, looked up only where that kind lives.

    A project document under the title of a reference that comes from it, an attached report, an
    offered skill, or an editor document under the title its read found; a field has none.
    """
    if kind is TargetKind.DOCUMENT:
        with deps._evidence_lock:
            titles = [ref.get("title") for ref in deps.evidence_refs.values() if ref.get("document_id") == item_id]
        return next((title for title in titles if isinstance(title, str) and title.strip()), "")
    known = {
        TargetKind.REPORT: deps.attached_report_titles,
        TargetKind.SKILL: deps.offered_skills,
        TargetKind.EDITOR_DOCUMENT: deps.editor_read_titles,
    }.get(kind, {})
    title = known.get(item_id, "")
    return title if isinstance(title, str) else ""


def _card_targets(presentation: Presentation | None, args: Mapping[str, Any], run_id: str) -> list[tuple[TargetKind, str]]:
    """What a call names as its targets: every value of the arguments its operation declares, in their order.

    The run's own archive, which a canvas read also reaches, is no document the card names.
    """
    if presentation is None:
        return []
    targets: list[tuple[TargetKind, str]] = []
    for name, kind in presentation.target_args:
        value = args.get(name)
        for item in value if isinstance(value, list) else [value]:
            if not isinstance(item, str) or not item.strip():
                continue
            if kind is TargetKind.CANVAS_DOCUMENT and is_run_archive(item, run_id):
                continue
            targets.append((kind, item))
    return targets


def _gate_targets(
    presentation: Presentation | None,
    args: Mapping[str, Any],
    deps: KernelDeps,
    titles: Mapping[tuple[TargetKind, str], str] | None = None,
) -> list[dict[str, str]]:
    """What a call names as its targets, for its approval card: every value, uncut, with its kind.

    The values of the arguments its operation declares (``Presentation.target_args``), in their
    order; each under the title the run knows in its kind's namespace or the one read when the card
    was made (*titles*), else as sent.
    """
    read = titles or {}
    return [
        {"kind": kind.value, "label": read.get((kind, item)) or _target_title(deps, kind, item) or item}
        for kind, item in _card_targets(presentation, args, deps.run_id)
    ]


async def _target_titles(
    deps: KernelDeps, actions: list[dict[str, Any]], presentations: Mapping[str, Presentation]
) -> dict[tuple[TargetKind, str], str]:
    """The titles an approval card names its targets by that the run does not hold, read when the card is made.

    A canvas document's title is the one the segment's document store holds, else the title its
    creating call gives it; a conversation source's is the catalogue's the run may read; an editor
    document the run has not read yet is read for its title, without its body, under the actor's
    sight. Every read is advisory: an unreadable title leaves the target under the id it was sent by,
    and a lost authority ends the run.
    """
    from inqtrix.harness.contracts.ports import ArtifactNotFound

    titles: dict[tuple[TargetKind, str], str] = {}
    sources: Mapping[str, str] | None = None
    for action in actions:
        args = action.get("args") or {}
        for kind, item in _card_targets(presentations.get(str(action.get("tool"))), args, deps.run_id):
            if (kind, item) in titles or _target_title(deps, kind, item):
                continue
            try:
                if kind is TargetKind.CANVAS_DOCUMENT:
                    try:
                        title = (await deps.execution.artifacts.get(item)).title
                    except ArtifactNotFound:
                        title = str(args.get("title") or "")
                elif kind is TargetKind.CONTEXT_SOURCE and deps.source_service is not None:
                    if sources is None:
                        sources = await deps.source_service.source_titles(deps.execution)
                    title = sources.get(item, "")
                elif kind is TargetKind.EDITOR_DOCUMENT and deps.source_service is not None:
                    title = await deps.source_service.editor_title(deps.execution, item)
                else:
                    continue
            except AuthorizationRevoked:
                raise
            except Exception as exc:  # noqa: BLE001 - a title on the card is advisory
                log.warning(
                    "An approval card names a %s by its id: its title could not be read (error_type=%s).",
                    kind.value, type(exc).__name__,
                )
                continue
            if title:
                titles[(kind, item)] = title
    return titles


def result_call_names(profile: RoleProfile | None) -> frozenset[str]:
    """Call names under which a role delivers its typed result (no tool runs)."""
    if profile is None:
        return frozenset()
    return frozenset({profile.result_model.__name__})


async def _close_open_calls(deps: KernelDeps, segments: Any) -> None:
    """End what a stopped segment left open: every call it started, then a review line still in progress.

    The runtime ends the calls (*segments*, the runner). The line ends naming the stop: after a
    reload the reader replays the stored events only.
    """
    await segments.close_open_calls(deps.counters, deps.aemit, deps.plugin_registry, deps.execution.progress)
    if deps.review_line_open:
        await deps.review_line("change", "kernel_review_stopped", final=True)


def _kernel_request(deps: KernelDeps, messages: Any, tools: Any, tool_choice: Any) -> tuple[ModelRequest, str]:
    """The request of one model turn of the kernel on the segment's route, and the purpose it is billed as."""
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
    return ModelRequest(route=route, messages=messages, tools=tools or (), tool_choice=tool_choice), purpose


async def kernel_chat(
    messages: Any, *, segment_of: Callable[[], Any], tools: Any = None, tool_choice: Any = None
) -> "ChatTurn":
    """One model turn of the kernel through the run's gateway, awaited on the process loop.

    The compiled kernel graph is shared across runs and stacks, so the gateway, the route and the
    purpose of a call come from the deps of the segment whose graph runs it: *segment_of* reads that
    segment's context at the call. The model-call boundary is the kernel's abort chokepoint (cancel
    event and source authority). The provider accounts for every transport attempt.
    A retry of the call counts in the liveness of the turn's progress, which the turn binds.
    """
    deps = segment_of().product
    await deps.acheck_abort()
    request, purpose = _kernel_request(deps, messages, tools, tool_choice)
    # Where this turn proves to be the answer turn, the span of the ``write`` block starts here.
    deps.turn_started_ns = time.time_ns()
    with bind_purpose(purpose):
        reply = await deps.model_gateway.invoke(request)
    return turn_from_reply(reply)


async def kernel_stream(
    messages: Any, *, segment_of: Callable[[], Any], tools: Any = None, tool_choice: Any = None
) -> AsyncIterator[ModelDelta]:
    """The model turn of :func:`kernel_chat` as a stream: the same boundary, the same route, in parts.

    The purpose is bound only while the stream waits for its next part, where its requests go out:
    nothing bound stays over a part handed on. Leaving the stream closes the provider's.
    """
    deps = segment_of().product
    await deps.acheck_abort()
    request, purpose = _kernel_request(deps, messages, tools, tool_choice)
    # Where this turn proves to be the answer turn, the span of the ``write`` block starts here.
    deps.turn_started_ns = time.time_ns()
    async with aclosing(deps.model_gateway.stream(request)) as deltas:
        while True:
            with bind_purpose(purpose):
                try:
                    delta = await anext(deltas)
                except StopAsyncIteration:
                    break
            yield delta


def answer_writer(deps: KernelDeps, outlet: AnswerOutlet | None, *, role: bool) -> AnswerStreamWriter | None:
    """The answer writer of the segment *deps* runs, over the host's *outlet*, with the run's hold-back and guard.

    A conversation's turns reach the reader while the model writes them, the deep mode's answer
    turn before its review included. A role's turns end in a typed result that nobody reads as an
    answer, so a role gets none; nor does a segment whose host wires no outlet.
    """
    if outlet is None or role:
        return None
    return AnswerStreamWriter(outlet, hold_back=deps.hold_back, guard=deps.guard_reader_text)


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
    return ModelCall(deps.model_gateway, route)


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
    record, a failed checkpoint delete) from sending a second one. A stop
    sends its own after it (the answer's publication may be stopped after
    the body sent ``completed``); a redelivered segment may send it again
    under the same ``outcome_id``, and readers take the last.
    """
    if deps.work_profile is not None or (deps.outcome_sent and not by_cancel):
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


async def _send_stopped_outcome(deps: KernelDeps, final: str) -> None:
    """The record of a run its stop or its token budget ended, with the frame's ``final``."""
    await _send_kernel_outcome(deps, final=final, by_cancel=True)


async def _with_outcome_on_failure(
    deps: KernelDeps, call: Callable[[], Awaitable["RunResult"]]
) -> "RunResult":
    """Run one exit path of a segment; an error leaving it still sends the record.

    A stop goes on untouched: the segment's frame sends its record before the
    run's terminal write. Any other error reads as ``failed`` and goes on
    unchanged.
    """
    from inqtrix.harness.contracts.errors import AgentCancelled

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
        checkpointer: Any,
        platform: "AgentPlatformSettings",
        plugin_registry: Any = None,
        model_tools: Any = None,
        tool_catalog: Any = None,
        segment_opener: Any = None,
        run_service: Any = None,
        resolver: Any = None,
        child_ports: Any = None,
        interaction_ports: Any = None,
        skill_service: Any = None,
        agent_memory_service: Any = None,
        source_service: Any = None,
        graphs: Any = None,
        segments: "SegmentRunner | None" = None,
    ) -> None:
        self._control = control_store
        self._checkpointer = checkpointer
        self._platform = platform
        self._plugins = plugin_registry
        # The tools generated from their operations, by name; the composition root builds them.
        self._model_tools = dict(model_tools or {})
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
        # The runtime compiles the graphs, one per variant the kernel names (:meth:`_compiled_graph`).
        self._graphs = graphs
        # The runtime runs the segments, reads a thread's view and ends what a stopped segment left open.
        self._segments = segments
        self._run_service = run_service
        self._resolver = resolver
        self._child_ports = child_ports
        self._interaction_ports = interaction_ports
        self._skill_service = skill_service
        self._sources = source_service
        # The platform's ONE long-term memory service: one memory stack,
        # opt-in per user, never evidentiary.
        self._memory = agent_memory_service
        # The digest of the gates per autonomy mode; the catalog is frozen, so each is computed once.
        self._gate_stamps: dict[str, str] = {}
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
            node=profile.routing_node if profile is not None else _KERNEL_NODE,
        )
        await deps.aemit("inqtrix.node.model_resolution", resolution_event(deps.model_route))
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
        closing.open_calls = partial(_close_open_calls, deps, self._segments)
        closing.outcome_record = partial(_send_stopped_outcome, deps)
        # The run's thread ends with the segment that ends the run, after its terminal write: a park
        # keeps it, and so does a lost claim. Bound before the segment reads its state, so a stop or
        # a failure while it prepares ends the thread of a resumed run as well.
        state_config: dict[str, Any] = {"configurable": {"thread_id": run_id}}
        if (route := context.segment.progress_route) is not None:
            state_config["configurable"][CHECKPOINT_CLAIM] = CheckpointClaim(
                route.tenant_id, run_id, context.segment.attempt,
            )
        deps.inbox = opened.inbox if profile is None else None
        closing.close_thread = partial(self._close_thread, deps, state_config, role=profile is not None)
        # After a stop the frame keeps the text of the answer the writer was writing as the run's interrupted answer.
        deps.answer_writer = answer_writer(deps, opened.answer, role=profile is not None)
        if deps.answer_writer is not None:
            closing.stopped_answer = deps.answer_writer.abort
        deps.tool_attempts = dict(opened.tool_attempts)
        deps.work_profile = profile
        deps.released_sources = released_pairs(request.handover)
        deps.question = scrub_credential_urls(request.question)
        if profile is None:
            deps.request_user_text, deps.saved_user_words = _request_user_text(request)
        deps.report_requirement = request.report_requirement or ""
        deps.report_rules = tuple(request.report_rules)
        deps.session_id = request.session_id or ""
        deps.run_service = self._run_service
        deps.resolver = self._resolver
        deps.child_ports = self._child_ports
        deps.interaction_ports = self._interaction_ports
        deps.fence_attempt = context.segment.fence_attempt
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
        plans = self._tool_catalog.plans_for(deps.tier)
        deps.execution = dataclasses.replace(deps.execution, plans=plans)
        deps.web_research_profile = plans["web_research"].profile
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
        if profile is not None:
            base_tool_limit = tool_ceiling = role_tool_budget(
                self._platform, tier=deps.tier, handover=request.handover,
            )
        else:
            base_tool_limit, tool_ceiling = current_budget_guard().limits.extension_range(BudgetMeter.TOOL_CALLS)
        deps.tool_call_ceiling = tool_ceiling
        deps.tool_call_limit = await effective_extended_limit(
            self._control,
            run_id=run_id,
            kind="tool_calls",
            base=base_tool_limit,
            ceiling=tool_ceiling,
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
                read_only=read_only_tools(self._tool_catalog),
            )
            if autonomy == "balanced"
            else frozenset()
        )
        variant = self._graph_variant(autonomy, source_policy=deps.source_policy, profile=profile)
        result_calls = result_call_names(profile)

        def execution_snapshot() -> dict[str, Any]:
            # Built at EMISSION time so tool-boundary snapshots carry the
            # counters as they stand after the boundary, not as they stood
            # when the segment started. The run's phases are part of it; once
            # its answer is written, it says so.
            phases = deps.phases.snapshot()
            written = any(entry["phase_id"] == "write" and entry["state"] == "done" for entry in phases)
            return _asserted_execution_snapshot({
                "current_node": _KERNEL_NODE,
                "phase": "done" if written else "execution",
                "execution": self._execution_payload(
                    request, deps, consent_reason=_kernel_consent_reason(deps)
                ),
                "phases": phases,
            })

        # The run's phases, from where its last segment left them; every row writes the run's snapshot.
        # A review that waits for its role parks inside its phase, which stays as it stands.
        deps.phases = EventPhaseReporter(
            KERNEL_PHASES,
            emit=phase_rows(deps.execution.events.emit),
            progress=phase_progress(deps.execution.progress),
            span=_kernel_phase_span(deps),
            stored=opened.stored_phases,
            snapshot=execution_snapshot,
            parks=(AwaitingReview,),
        )

        if self._segments is None:
            raise RuntimeError("The kernel's segments run in the runtime: the composition root hands its runner in.")
        try:
            outcome = await self._segments(
                SegmentRequest(
                    run_id=run_id,
                    variant=variant,
                    config=state_config,
                    # The graph is shared: this segment's own state travels with the call, for a
                    # fresh segment and a resumed one alike.
                    context=deps.segment_context(),
                    remaining_calls=current_budget_guard().headroom(BudgetMeter.MODEL_CALLS),
                    result_calls=result_calls,
                    execution_snapshot=execution_snapshot,
                    presentations=self._presentations,
                    restore=partial(self._restore, request, context, deps),
                    first_input=partial(self._first_input, request, run_id, deps),
                    resume_value=partial(self._resume_value, run_id, deps),
                    before_stream=partial(self._before_stream, deps, execution_snapshot),
                )
            )
        except (CheckpointTypeBlocked, CheckpointOrderUnsafe, CheckpointInputUnsafe):
            # Neither archive nor delete a thread we cannot safely resume.
            closing.close_thread = None
            raise
        if outcome.kind == "held":
            return outcome.held
        if isinstance(outcome.error, BudgetExhausted) and profile is None:
            refusal = outcome.error
            meter = refusal.meter
            limits = current_budget_guard().limits
            joint = meter is BudgetMeter.INPUT_TOKENS and meter not in limits.limits
            kind = "tokens" if joint else meter.value
            current, ceiling = limits.extension_range("tokens" if joint else meter)
            if (
                not refusal.soft and not refusal.detail_code
                and (joint or meter in (BudgetMeter.WALL_SECONDS, BudgetMeter.MODEL_CALLS, BudgetMeter.COST_MICROS))
                and current is not None and ceiling is not None and current < ceiling
            ):
                used = current
                required = 0
                if joint or meter is BudgetMeter.COST_MICROS:
                    view = deps.budget_report.latest
                    if joint:
                        used = sum(view.measured_usage.values())
                    else:
                        reading = view.meters[meter]
                        used = reading.committed - reading.held
                    required = int(refusal.used)
                if required <= ceiling or view.meters[BudgetMeter.MODEL_CALLS].committed:
                    proposed = current if required > ceiling else next_extended_limit(
                        current=current, ceiling=ceiling, required=required,
                    )
                    return await self._park_for_limit(
                        request, context, deps,
                        gate=AgentLimitGate(kind=kind, current=current, used=used, ceiling=ceiling, proposed=proposed),
                    )
            await deps.aemit(LIMIT_REACHED_EVENT, {
                "kind": meter.value, "meter": meter.value, "extendable": False,
                "recoverable": False, "state": "failed_at_model_boundary",
            })
            raise refusal
        if outcome.kind in {"limit", "schema_invalid"} and profile is not None:
            from inqtrix.execution_failures import safe_failure_detail

            # A role never parks at the user: its limits and an
            # unrepairable result are outcomes the parent reads.
            failed = WORK_RESULT_SCHEMA_INVALID if outcome.kind == "schema_invalid" else WORK_RESULT_BUDGET_EXHAUSTED
            log.warning(
                "Role run %s (%s) ended without a usable result: %s.",
                run_id, profile.name, failed,
            )
            return await self._role_result(
                request, deps, profile, await outcome.thread(),
                status=failed,
                detail=safe_failure_detail(outcome.error),
            )
        if outcome.limit_kind == "tool_calls":
            deps.counters.tool_calls_used = max(
                0, outcome.attempted - outcome.batch_size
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
                        required=outcome.attempted,
                    ),
                    ceiling=deps.tool_call_ceiling,
                    used=deps.counters.tool_calls_used,
                ),
            )
        if outcome.kind not in {"completed", "parked"}:
            from inqtrix.agents.kernel.transcript_archive import archive_checkpoint

            await archive_checkpoint(deps, outcome.thread, required=False)
            # The graph failed on its own: the record says so, and the
            # original error goes on.
            await _send_kernel_outcome(deps, final="failed")
            raise outcome.error

        # Every decision after the loop sends the segment's outcome record
        # once: the normal end at its own place, any error leaving the
        # post-loop through this handler, a stop through the segment's frame.
        # A park and a role result send none.
        return await _with_outcome_on_failure(
            deps,
            lambda: self._conversation_post_loop(
                request, context, deps, outcome.thread, list(outcome.interrupts), profile
            ),
        )

    async def _conversation_post_loop(
        self,
        request: "RunRequest",
        context: "RunContext",
        deps: KernelDeps,
        thread: Any,
        interrupts: list[ParkedInterrupt],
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
            parked = interrupts[0]
            if parked.kind == TOOL_APPROVAL_INTERRUPT:
                await self._ensure_tool_approval(
                    run_id,
                    deps,
                    interrupt_id=parked.interrupt_id,
                    payload=parked.payload,
                )
            await context.park(_WAITING_STATUS_BY_ORIGIN[parked.kind])
            return self._parked_result(request, deps)

        state = await thread()
        if profile is not None:
            return await self._role_result(request, deps, profile, state)
        try:
            # The answer turn: where this segment ran the model call that wrote the answer, the span starts
            # with that call (``_kernel_phase_span``); the review and the revision run inside it.
            with deps.phases.phase("write"):
                answer = await self._write_answer(request, deps, state)
        except AwaitingReview:
            # Slot-free wait, woken by the child's terminal write. The
            # thread is finished, so the resumed segment re-enters this
            # post-loop without a model turn and finds the child again. The
            # phases stay as they stand: the resumed segment goes on in them.
            await context.park("waiting_for_children")
            return self._parked_result(request, deps)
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
        # A readable answer survives an unavailable review or a discarded revision.
        # It does not release another paid assignment in either case.
        reviewed = not review_required(deps.preset.quality.verify) or (
            deps.review_facts.get("last_review", {}).get("status") == "completed"
            and revision_state(deps.review_facts.get("results", ())) not in {"discarded", "partially_discarded"}
        )
        context.segment.closing.full_answer = deps.inbox is not None and deps.inbox.settled and reviewed
        return RunResult(
            answer=answer,
            raw={
                "answer": answer,
                "result_state": {
                    "answer": answer,
                    "cancelled": False,
                    "report_references": report_references,
                    "answer_claim_bindings": [],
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
                    "phases": deps.phases.snapshot(),
                },
            },
        )

    async def _write_answer(self, request: "RunRequest", deps: KernelDeps, state: Any) -> str:
        """The answer turn of a conversation: its answer reviewed where the run owes a review, checked for its
        citations, staged and recorded; returns the answer the run publishes.

        Raises:
            AwaitingReview: The review's role still runs; the run parks until it is terminal.
        """
        deps.counters.tool_calls_used = state.tool_calls()
        answer = _final_answer(state.values.get("messages") or [])
        if not answer:
            from inqtrix.agents.kernel.transcript_archive import archive_checkpoint

            await archive_checkpoint(deps, state)
            raise RuntimeError(
                ("The kernel finished without answer text (finish without an AI "
                "message).")
            )
        canvases = await self._current_run_canvases(deps)
        deps.effective_response_form = "canvas" if canvases else "chat"
        if review_required(deps.preset.quality.verify):
            draft = answer

            def review() -> str:
                # The review's model calls are synchronous: the whole pass
                # runs on the transition lane. Inside the review's lane: a
                # stop during the draft's citation check ends the run like a
                # stop in the review.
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
            answer = await aio.run_legacy_segment(review)
        else:
            deps.review_facts = {"last_review": {"status": "waived", "round": 0}}
            deps.phases.skip("review")
            await deps.narrate(
                narration_id="kernel_review_waived",
                kind="decision",
                template_key="kernel_review_waived",
                params={"tier": deps.tier},
                related=(RelatedKey(kind="phase", key="review"),),
                phase_id="review",
            )
        # A repair is a synchronous model call: the check runs on the transition lane.
        answer = await aio.run_legacy_segment(
            partial(_validate_kernel_answer_citations, deps, answer, list(deps.evidence_refs.values()))
        )
        if "outputs" in deps.review_facts:
            # The record counts the statements of the answer as published.
            deps.review_facts["outputs"]["chat"] = answer
        # Answer-artifact persistence belongs to the native RunService
        # publisher.  The kernel returns the post-verify Markdown and its
        # reference state; publication begins only after this algorithm has
        # completed, so no client can observe the final body before streaming.
        await _stage_memory(deps, answer)
        from inqtrix.agents.kernel.transcript_archive import archive_checkpoint

        await archive_checkpoint(deps, state)
        # After everything that can still fail the run; the checkpoint goes
        # at the end of the segment, after the run's terminal write.
        await _send_kernel_outcome(deps, final="completed")
        return answer

    async def _thread_state(self, deps: KernelDeps, state_config: dict[str, Any]) -> CheckpointView:
        """The view of the run's thread, read by the runtime through the graph of the run's conversation."""
        variant = self._graph_variant(deps.autonomy, source_policy=deps.source_policy, profile=None)
        return await self._segments.view(variant, state_config)

    async def _close_thread(self, deps: KernelDeps, state_config: dict[str, Any], *, role: bool) -> None:
        """End the run's thread after its terminal write: the transcript, then the checkpoint.

        A conversation archives its transcript first where the segment did not,
        and keeps the checkpoint where that fails. A role archives none: it holds
        nothing but re-read material.
        """
        if deps.inbox is not None and not deps.inbox.settled:
            # Preparation itself may have failed before the inbox could be read.
            log.warning("Checkpoint retained while session input delivery is unresolved (run=%s).", deps.run_id)
            return
        if not role and not deps.transcript_archive_id:
            from inqtrix.agents.kernel.transcript_archive import archive_checkpoint

            await archive_checkpoint(deps, await self._thread_state(deps, state_config))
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
                "result_state": {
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

        record, created = await create_or_get_limit_gate(
            self._control,
            run_id=deps.run_id,
            gate=gate,
            language=deps.answer_language.code,
        )
        payload = gate.payload(clarification_id=record.clarification_id)
        payload["meter"] = gate.kind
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
            # The card's question as a line: the runtime's template and the
            # gate's numbers, no model text.
            key, numbers = gate.narration()
            await deps.narrate(
                narration_id=f"n-limit-{record.clarification_id}",
                kind="decision",
                template_key=key,
                params=numbers,
            )
        await context.park("waiting_for_input")
        return RunResult(
            answer="",
            raw={
                "answer": "",
                "result_state": {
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
        from inqtrix.agents.kernel.transcript_archive import archive_checkpoint

        await archive_checkpoint(deps, transcript_state)
        if choice == LIMIT_CHOICE_CANCEL:
            await _send_kernel_outcome(deps, final="cancelled")
            return RunResult(
                answer="",
                raw={
                    "answer": "",
                    "result_state": {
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

        # The partial answer is the run's answer turn.
        with deps.phases.phase("write"):
            answer = _partial_limit_answer(
                gate,
                list(deps.evidence_refs.values()),
                language=deps.answer_language.code,
                documents=await self._documents_for_the_receipt(deps),
                higher_tier=has_higher_tier(deps.tier, deps.max_tier),
            )
            answer = await aio.run_legacy_segment(
                partial(_validate_kernel_answer_citations, deps, answer, list(deps.evidence_refs.values()))
            )
            deps.effective_response_form = "chat"
            # A partial answer ends the run as completed; no review ran on it.
            await _send_kernel_outcome(deps, final="completed")
        answer_claim_bindings: list[dict[str, Any]] = []
        references = _result_references(
            answer,
            list(deps.evidence_refs.values()),
            basis=deps.gathered_reference_ids,
        )
        return RunResult(
            answer=answer,
            raw={
                "answer": answer,
                "result_state": {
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
                    "phases": deps.phases.snapshot(),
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

        from inqtrix.providers.base import reported_capability

        limits = _limit_payloads(deps)

        return execution_payload(
            effective_mode="agent_kernel",
            response_form=(
                deps.effective_response_form
                or request.response_form
                or "auto"
            ),
            tier=deps.tier,
            live_text=reported_capability(deps.llm, "supports_streaming", model=deps.model),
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
        deps.counters.tool_calls_used = state.tool_calls(result_call_names(profile))
        # A role's typed result is its answer turn.
        with deps.phases.phase("write"):
            work_result = build_work_result(
                profile,
                status=status,
                structured=structured if status == WORK_RESULT_COMPLETED else None,
                messages=messages,
                detail=detail,
            )
        return RunResult(
            answer="",
            raw={
                "answer": "",
                "result_state": {
                    "answer": "",
                    "cancelled": False,
                    "work_result": work_result,
                    "execution": self._execution_payload(
                        request, deps, consent_reason=_kernel_consent_reason(deps)
                    ),
                    "phases": deps.phases.snapshot(),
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
            run_editor_proposal_diagnostics,
            run_tool_use_diagnostic,
        )
        from inqtrix.agents.report_quality import cited_references
        from inqtrix.harness.contracts.results import HandoverOutput, ReleasedSource

        _review_words = {"language": deps.answer_language.code}

        def _review_narration(
            kind: NarrationKind,
            template_key: str,
            *,
            final: bool,
            params: Mapping[str, int] | None = None,
            related: Sequence[RelatedKey] = (),
        ) -> None:
            run_coro(deps.review_line(kind, template_key, final=final, params=params, related=related))

        def _review_finished() -> None:
            # The closing line after a verdict names the run's outcome
            # record, which the segment sends from the same review facts:
            # the desk words the line from the record, so it cannot say
            # more, or less, than the record.
            _review_narration(
                "finding",
                "kernel_review_finished",
                final=True,
                related=(RelatedKey(kind="entity", key=outcome_id(deps.run_id)),),
            )

        from inqtrix.harness.contracts.markers import loaded_skill_result
        from inqtrix.harness.contracts.markers import SKILL_INPUTS_RESOLVED_FLAG

        skill_loaders = deps.trusted_tools.get(TrustedArtifact.SKILL_ACTIVATION, frozenset())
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
            ) or loaded_skill_result(message, skill_loaders)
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
        # An editor document the run read stands under the title its read found.
        source_titles.update({
            document_id: title for document_id, title in deps.editor_read_titles.items() if title.strip()
        })
        # The run's clarifications and the user's decisions on its calls as the
        # store holds them, not as a transcript phrased them: a resumed or
        # compacted run reads the same records.
        clarification_records, approval_records = run_coro(_review_records(deps.control, deps.run_id))
        # What this run read itself, what its user decided on its calls, what
        # it proposed to editor documents and which tools it called: server
        # records the review may rely on for what the run's own outputs claim
        # and for how the run worked.
        own_reading = [
            *own_review_diagnostics(deps, titles=source_titles, language=answer_language),
            *run_approval_diagnostics(deps.run_id, approval_records, language=answer_language),
            *run_editor_proposal_diagnostics(deps.run_id, messages, language=answer_language),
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
            revision_call=ModelCall(deps.model_gateway, deps.model_route),
            review_call=_review_model_call(deps),
            role_available=child_port is not None,
        )
        deps.check_abort()
        # The Stufe decides WHETHER a run is reviewed; the size of the
        # material decides HOW. A bounded role that re-reads the released
        # documents for itself is the right instrument above the budget
        # and the most expensive one below it. A role that still runs parks
        # the run inside the phase.
        with deps.phases.phase("review"):
            review = request_review(
                host,
                subject,
                on_start=lambda: _review_narration("change", "kernel_review_running", final=False),
            )
            if review.verdict is None:
                # Owed, and no usable verdict: the review phase failed. Its line
                # below names the reason.
                deps.phases.fail("review")
        if review.verdict is None:
            # What the outcome record reports for a review that was owed
            # and produced no usable verdict.
            deps.review_facts = {
                "last_review": {"status": "unavailable", "round": 1, "reason": review.reason},
            }
            # What the review left instead of a verdict can be model text: the
            # log names its length, never the text.
            log.warning(
                "Run %s: the '%s' report-quality level owes a review pass; it "
                "did not run (transport=%s, reason=%s, detail_chars=%d).",
                deps.run_id,
                deps.preset.quality.verify,
                review.transport or "none",
                review.reason,
                len(review.detail or ""),
            )
            # The reason's own sentence, by the template of the reason.
            _review_narration("finding", f"kernel_review_{review.reason}", final=True)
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
            # The findings the outputs did not take over, each with the code
            # of why: what the narration counts as open. Each finding is the
            # verdict's text and passes the run's reader guard in the emitter.
            unapplied = unapplied_findings(results, assessment.names, language)
            if unapplied:
                emit_review_findings(
                    deps.emit,
                    unapplied=unapplied,
                    revision=revision_state(results),
                    guard=deps.guard_reader_text,
                )

        if assessment.status != "revise":
            if marked_results(assessment.results):
                # Marked passages are the review's substance too, though no
                # revision is asked for them.
                emit_review_findings(
                    deps.emit,
                    findings=review_findings(assessment, language),
                    guard=deps.guard_reader_text,
                )
            name_unapplied(assessment.results)
            _review_finished()
            return answer
        emit_review_findings(
            deps.emit,
            findings=review_findings(assessment, language),
            guard=deps.guard_reader_text,
        )
        _review_narration(
            "change", "kernel_review_findings_revising", final=False, params={"count": len(located)}
        )
        deps.check_abort()
        with deps.phases.phase("revise"):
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
        deps.review_facts["results"] = [*assessment.results, *revision.results]
        if revision.status != "revised":
            name_unapplied([*assessment.results, *revision.results])
            _review_finished()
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
            _review_finished()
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
            _review_finished()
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
        _review_finished()
        return revised

    # -- segment assembly ---------------------------------------------------#

    async def open_analysis_segment(self, request: RunRequest, context: RunContext) -> Any:
        """Open an independent reading segment with the parent's pinned knowledge boundary."""
        from inqtrix.agents.kernel.segment_ports import KernelModelPort
        from inqtrix.agents.source_policy import effective_source_policy
        from inqtrix.prompt_language import AnswerLanguage

        opened = await self._segment_opener.aopen(context, request)
        deps = await self._build_deps(
            context.run_id, context.providers.llm, context, request, opened=opened,
            node="agent_file_analysis",
        )
        deps.principal = context.principal
        deps.source_policy = effective_source_policy(request.source_policy)
        deps.answer_language = AnswerLanguage(request.ui_language or None, "detected" if request.ui_language else "unresolved")
        return dataclasses.replace(deps.execution, model=KernelModelPort(deps), policy=kernel_policy(deps))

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
            # Precedence: explicit user override > skill pin > preset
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
        # A preset affects the main turn only. It never becomes a user override inherited by a role.
        if node == _KERNEL_NODE:
            requested_effort = main_effort(settings.tier, requested_effort)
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
            tier=TierId(settings.tier),
            max_tier=TierId(settings.max_tier),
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
            # The phases the calls open, from the presentations the stream opens them by.
            tool_phases={
                tool: shown.phase_hint for tool, shown in self._presentations.items() if shown.phase_hint is not None
            },
            trusted_tools=tools_by_trusted_artifact(self._tool_catalog),
            execution=opened.context,
            child_workflows=context.child_workflows,
            visible_to=opened.visible_to,
            search_provider=context.providers.search,
            answer_language=answer_language,
            time_zone=request.time_zone or settings.time_zone,
            cancel_token=context.cancel_token,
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
            phase_ids=frozenset(phase.phase_id for phase in KERNEL_PHASES),
        )
        # The segment's context carries its host: a call reads the host of its own segment.
        deps.execution = dataclasses.replace(deps.execution, host=KernelSegmentHost(deps))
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
        from inqtrix.harness.contracts.markers import loaded_skill_result, tool_message_text
        from inqtrix.agents.run_access import segment_subjects
        from inqtrix.harness.contracts.markers import SKILL_LOADED_PREFIX

        loaded: dict[str, int] = {}
        if snapshot is None or not snapshot.values:
            return loaded
        skill_loaders = deps.trusted_tools.get(TrustedArtifact.SKILL_ACTIVATION, frozenset())
        for message in snapshot.values.get("messages") or []:
            if not loaded_skill_result(message, skill_loaders):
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

    async def _restore(
        self, request: "RunRequest", context: "RunContext", deps: KernelDeps, view: CheckpointView
    ) -> "RunResult | None":
        """Rebuild the segment's product state from the view of its thread, in the order a segment reads it.

        Returns the run's result where the run ends before the segment runs: its user chose to end it
        at a limit.
        """
        deps.hydrate_source_receipts(view)
        await deps.acheck_abort()
        deps.tool_use_counts = _checkpointed_tool_use_counts(view)
        deps.web_searches = _checkpointed_web_searches(view)
        deps.knowledge_searches = _checkpointed_knowledge_searches(view)
        deps.source_coverage = _checkpointed_source_coverage(view)
        _hydrate_document_analyses(deps, view)
        if deps.inbox is not None and "session_user_words" in view.values:
            deps.saved_user_words = view.values["session_user_words"]
        loaded = await self._reactivate_loaded_skills(deps, view)
        if loaded:
            # Where another editor continues the run, the probe rechecks the
            # loaded skills for the owner at every safepoint.
            context.segment.note_loaded_skills(loaded)
        _recover_clarified_answers(deps, view)
        _reactivate_editor_read_receipts(deps, view)

        terminal_limit = await latest_terminal_limit_choice(self._control, run_id=deps.run_id)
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
                    transcript_state=view,
                ),
            )
        if view.values:
            # A resumed segment builds no catalog; its approval cards still name a skill load by its label.
            await self._offered_skills(deps)
        return None

    async def _before_stream(self, deps: KernelDeps, execution_snapshot: Callable[[], dict[str, Any]]) -> None:
        """Write the run's snapshot as the segment's work begins: the execution it runs under and its phases."""
        await deps.aemit(SNAPSHOT_EVENT, {"snapshot": execution_snapshot()})

    async def _first_input(self, request: "RunRequest", run_id: str, deps: KernelDeps) -> list[dict[str, Any]]:
        """The messages a run's thread starts from, once, before its first segment."""
        if request.handover is not None:
            # A role is isolated: its whole context is the typed
            # handover — no session history, no memory, no catalog.
            return [{"role": "user", "content": render_handover(request.handover, tool_names=deps.tool_names)}]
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
                    review_owed=review_required(deps.preset.quality.verify),
                    run_id=run_id,
                    # The kernel's review judges each attached rule.
                    rule_by_rule=True,
                ),
            )
        return [{"role": "user", "content": await self._user_message(request, deps)}]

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
                registered = await deps.register_references(
                    list(pack.prior_references), gathered=False
                )
                if not request.history:
                    history_block = pack.with_displayed_sources(registered)
        if deps.inbox is not None and deps.saved_user_words is None:
            from inqtrix.agents.report_quality import user_authored_text

            deps.saved_user_words = user_authored_text(history=history_block)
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
            await deps.narrate(
                narration_id="kernel_memory_recall",
                kind="finding",
                template_key="agent_memory_detail_unavailable",
            )

    def _graph_key(
        self, autonomy: str, *, source_policy: Any, profile: RoleProfile | None
    ) -> tuple[str, str, str, str, str]:
        """What tells one compiled graph from another: everything that is fixed when it is compiled."""
        return (
            autonomy if profile is None else "",
            # A graph compiled under other approval rules is another graph; a role gates nothing.
            self._gate_stamp(autonomy) if profile is None else "",
            source_policy.web,
            source_policy.knowledge,
            profile.name if profile is not None else "",
        )

    def _gate_stamp(self, autonomy: str) -> str:
        """The digest of this kernel's gates in the mode *autonomy* (see :func:`gate_stamp`)."""
        if autonomy not in self._gate_stamps:
            self._gate_stamps[autonomy] = gate_stamp(autonomy, self._tool_catalog)
        return self._gate_stamps[autonomy]

    async def _resume_value(self, run_id: str, deps: KernelDeps, parked: ParkedInterrupt) -> Any:
        """The answer a parked segment resumes with, read from the control store.

        A clarification resumes with the answer to its round, a wait for children with nothing to
        read; a tool approval with its decided row, once its decision is known to belong to the
        calls its card showed under the rules in force.
        """
        if parked.kind == CLARIFICATION_INTERRUPT:
            record = await self._control.get_clarification(run_id, parked.payload["id"])
            return {
                "kind": "clarification",
                # The round it answers: a call or hook that asks a later round parks again.
                "id": record.clarification_id,
                "status": record.status,
                "answer": record.answer,
                "option_id": record.option_id,
                "answers": dict(record.answers),
            }
        if parked.kind == CHILDREN_INTERRUPT:
            # No row backs a children wait: the tool re-reads its
            # child's terminal outcome from the run store itself.
            return {"kind": "children"}
        approval = await self._control.get_approval(run_id, _tool_approval_id(run_id, parked.interrupt_id))
        if approval.status == "pending":
            # The worker only wakes on a decision; a pending row here
            # means the wake path broke — resuming blind would grant
            # something no one approved.
            raise RuntimeError(
                ("Tool approval is still pending; the run cannot resume without a "
                "decision.")
            )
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
        deps.shown_gate = parked.shown()
        return approval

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
        # What the run does not hold of the titles its targets go by is read now, once for the card.
        titles = await _target_titles(deps, actions, self._presentations)
        for action in actions:
            # What the call reads, as the card lists it: a document under its title, a field as sent.
            targets = _gate_targets(self._presentations.get(action["tool"]), action["args"], deps, titles)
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
        # The card's row is its own write: the events before it are in the log first.
        await deps.execution.events.flush()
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
        profile: RoleProfile | None = None,
    ) -> Any:
        """The compiled kernel graph of one policy variant (see :meth:`_graph_variant`), compiled once by the runtime, then shared."""
        if self._graphs is None:
            raise RuntimeError("The kernel's graphs are the runtime's: the composition root hands their builder in.")
        variant = self._graph_variant(autonomy, source_policy=source_policy, profile=profile)
        return self._graphs.graph(variant, self._checkpointer)

    def _graph_variant(
        self,
        autonomy: str,
        *,
        source_policy: Any,
        profile: RoleProfile | None = None,
    ) -> GraphVariant:
        """The variant of the kernel graph for one policy, which the runtime compiles once and shares.

        Stateless and shared across runs: every call reads its segment
        from the graph's context, so no per-run state is baked in — only the
        policy's ``interrupt_on`` and enforced source tool surface differ per
        variant (both are compile-time). A work profile is such a variant:
        its tools are the intersection of the profile and the source policy,
        it gates nothing (a role re-reads what its parent already reached
        and never asks the user) and it ends with its typed result.
        """
        def inputs() -> tuple[list[Any], str]:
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
            prompt = (
                build_agent_kernel_system_prompt(
                    tool_names_by_operation(self._tool_catalog),
                    # What each tool is for: the notes of the tools this variant has, in their order.
                    tool_guidance(self._tool_catalog, [str(getattr(tool, "name", "")) for tool in tools]),
                )
                if profile is None
                else build_work_profile_system_prompt(profile.role_prompt)
            )
            return tools, prompt

        return GraphVariant(
            key=self._graph_key(autonomy, source_policy=source_policy, profile=profile),
            autonomy=autonomy,
            result_model=profile.result_model if profile is not None else None,
            keep_messages=self._platform.kernel_context_keep_messages,
            inputs=inputs,
        )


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


def role_tool_budget(platform: Any, *, tier: TierId, handover: WorkHandover) -> int:
    """Price a role by its reading assignment, between the standard allowance and its parent's ceiling."""
    commissioned = TIER_PRESETS[tier].limits.ceilings[BudgetMeter.TOOL_CALLS]
    floor = TIER_PRESETS[TierId.STANDARD].limits.limits[BudgetMeter.TOOL_CALLS]
    derived = int(platform.kernel_role_tool_calls_base) + math.ceil(
        float(platform.kernel_role_tool_calls_per_source)
        * role_source_count(handover)
    )
    return min(max(derived, floor), commissioned)


def _limit_payloads(deps: KernelDeps) -> dict[str, dict[str, Any]]:
    """Expose the current per-run tool and public token allowances."""
    limits: dict[str, dict[str, Any]] = {}
    if deps.tool_call_limit > 0:
        limits["tool_calls"] = {
            "used": max(0, deps.counters.tool_calls_used),
            "limit": deps.tool_call_limit,
            "ceiling": max(deps.tool_call_limit, deps.tool_call_ceiling),
            "recoverable": True,
            "extendable": deps.tool_call_limit < deps.tool_call_ceiling,
        }
    view = deps.budget_report.latest if deps.budget_report else None
    if view and view.run_token_ceiling:
        ceiling = current_budget_guard().limits.token_extension_ceiling or view.run_token_ceiling
        extendable = ceiling > view.run_token_ceiling
        limits["tokens"] = {
            "used": sum(view.measured_usage.values()),
            "limit": view.run_token_ceiling,
            "ceiling": ceiling,
            "recoverable": extendable,
            "extendable": extendable,
        }
    return limits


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
    higher_tier: bool = False,
) -> str:
    """Build a non-generative, explicitly incomplete answer receipt.

    A limit choice must not trigger another unbounded model call. The receipt
    therefore reports only persisted metadata, the sources and the documents
    the run has already written; it makes no new claim and points users to the
    complete evidence ledger for inspection.
    """
    words = {"language": language or ""}
    limit_name = t(words, f"kernel_partial_limit_name_{gate.kind}")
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
            t(words, "kernel_partial_gap_text" if higher_tier else "kernel_partial_narrow_task"),
        ]
    )
    return normalize_agent_markdown("\n".join(lines))


def _segment_actor_id(context: "RunContext") -> Any:
    """The account of the segment's actor; ``None`` in the modes without user accounts."""
    principal = context.principal
    return principal.user_id if principal is not None else None


async def _stage_memory(deps: KernelDeps, answer: str) -> None:
    """Stage the run's memory candidates after its answer.

    A reflection that failed is a line of the run, not just a log line: the reader sees that no memory
    candidates were staged.
    """
    if not await _stage_kernel_memory(deps, answer):
        await deps.narrate(
            narration_id="kernel_memory_staging",
            kind="decision",
            template_key="agent_memory_candidates_failed",
        )


async def _stage_kernel_memory(deps: KernelDeps, answer: str) -> bool:
    """Stage candidate-only long-term memories after a successful run; ``False`` where the reflection failed.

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
        return True
    status = service.status(principal)
    if (
        status.get("provider") == "none"
        or status.get("mode") == "off"
        or not status.get("principal_eligible")
    ):
        return True
    from inqtrix.agents import memory_reflection
    from inqtrix.agents.phase_models import MemoryReflection

    try:
        outcome = await memory_reflection.run_memory_reflection(
            deps.model_gateway,
            question=deps.question,
            memo_markdown=answer,
            answer_language=deps.answer_language,
        )
    except Exception as exc:  # noqa: BLE001 - candidate staging is optional
        log.warning(
            "Kernel memory reflection failed (error_type=%s).",
            type(exc).__name__,
        )
        return False
    reflection = outcome.value
    if not isinstance(reflection, MemoryReflection):
        return True
    if not reflection.candidates:
        return True
    try:
        staged = await service.stage_candidates(
            principal=principal,
            candidates=[candidate.model_dump() for candidate in reflection.candidates],
            source_run_id=deps.run_id,
        )
    except Exception as exc:  # noqa: BLE001 - candidate staging is optional
        log.warning(
            "Kernel memory staging failed (error_type=%s).",
            type(exc).__name__,
        )
        return True
    log.info(
        "Kernel memory: %d candidates staged for review.",
        len(staged) if isinstance(staged, list) else 0,
    )
    return True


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
    # A link target can name several passages. Only use URL matching
    # when the answer supplies no explicit citation labels.
    if cited or unknown or malformed or unresolved_marker:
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
    from inqtrix.harness.contracts.errors import AgentCancelled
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
        repaired, _ = validate_and_repair_citations(
            deps.model_gateway,
            deps.model_route,
            markdown=answer,
            known_labels=known_labels,
            internal_reference_ids=internal_ids,
            authored_by=authored_by,
            usage={},
            system=agent_answer_system_prompt(),
        )
    except CitationValidationFailed:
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
    passes too. It is stored whole as a ``draft`` revision of the run's
    answer before the review starts, the row ``writing`` and so locked
    while the review runs, and one durable event names that revision; the
    published answer revises the same artifact when it is ready, and the
    draft keeps its own text. The review itself reads *answer* as the model
    wrote it, which the checkpoint reproduces on every segment, while the
    check may repair through a model call that would not. A segment that
    re-enters after its review role parked the run showed the draft before
    the park; one that reaches the review again with the same draft, a
    redelivered one, finds its revision and shows nothing again. A draft
    whose check fails, or whose revision cannot be stored, is not shown;
    the published answer passes the same check again.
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
    artifact_id = answer_artifact_id(deps.run_id)
    try:
        revision = run_coro(_store_answer_draft(deps, artifact_id, draft))
    except Exception as exc:  # noqa: BLE001 - the draft is shown or not; the review goes on
        log.warning(
            "Run %s: the answer draft is not shown; storing it failed "
            "(error_type=%s). The reader waits for the reviewed answer.",
            deps.run_id,
            type(exc).__name__,
        )
        return
    if revision is None:
        return
    deps.emit(
        ANSWER_DRAFT_EVENT,
        {
            "artifact_id": artifact_id,
            "draft_id": answer_draft_id(deps.run_id),
            "revision": revision,
            "reference_labels": [
                label
                for ref in cited_references(draft, ledger)
                if (label := str(ref.get("label") or "").strip())
            ],
        },
    )


async def _store_answer_draft(deps: KernelDeps, artifact_id: str, draft: str) -> int | None:
    """Store *draft* as a ``draft`` revision of the run's answer and return its number.

    ``None`` where a ``draft`` revision of the answer already holds this
    text: a segment that reaches the review again with the same draft
    stores no second one.
    """
    from inqtrix.harness.contracts.ports import ArtifactNotFound

    try:
        current, revisions = await deps.control.get_artifact(deps.run_id, artifact_id)
    except ArtifactNotFound:
        current, revisions = None, []
    for row in revisions:
        if row.status == "draft":
            stored, _rows = await deps.control.get_artifact(deps.run_id, artifact_id, revision=row.revision)
            if stored.content_markdown == draft:
                return None
    # Named as the publication names the answer, in the run's language.
    title = t({"language": deps.answer_language.code}, "memo_title_answer")
    record = await deps.control.upsert_artifact(
        run_id=deps.run_id,
        kind="answer",
        session_id=None,
        title=title,
        status="writing",
        content_markdown=draft,
        payload={},
        refs=[],
        updated_by="agent",
        artifact_id=artifact_id,
        expected_revision=current.revision if current is not None else 0,
        expected_run_attempt=deps.fence_attempt,
        revision_status="draft",
    )
    return record.revision


def _request_user_text(request: "RunRequest") -> tuple[str, str | None]:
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
    ), (user_authored_text(history=request.history) if request.history else None)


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


def _tool_approval_id(run_id: str, interrupt_id: str) -> str:
    """Deterministic approval id of one HITL gate.

    The langgraph interrupt id is stable across re-entry and rebuilt
    agents (harness contract test) and already hash-shaped — no extra
    digest needed."""
    return f"apr_{run_id[-12:]}_tool_{interrupt_id[:12]}"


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
            title = _recorded_read_title(message)
            if title:
                deps.editor_read_titles[document_id] = title


def _recorded_read_title(message: Any) -> str:
    """The title a read tool recorded for its own read; empty where its record names none.

    Read only after :func:`_recorded_read_mode` matched the record to its marker.
    """
    from inqtrix.agents.kernel.projections.editor import EDITOR_READ_RECORD

    artifact = getattr(message, "artifact", None)
    record = artifact.get(EDITOR_READ_RECORD) if isinstance(artifact, dict) else None
    title = record.get("title") if isinstance(record, dict) else ""
    return title if isinstance(title, str) else ""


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
        contract_version=11,
        display_name="Agent-Kernel",
        supports_chat_completions=False,
        terminal_node=_KERNEL_NODE,
        runner=runner,
        research_metrics=False,
        # Research and knowledge children, and the roles, which run as kernels of their own.
        child_workflows=frozenset({"research", "knowledge", "agent_kernel", "document_analysis"}),
        phases=KERNEL_PHASES,
    )
