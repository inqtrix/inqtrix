"""Per-segment kernel dependencies.

The compiled kernel graph is SHARED across runs and users (the graph
itself is stateless, the thread_id separates runs). Everything one
segment needs travels with its calls: the graph's context carries the
segment (:meth:`KernelDeps.segment_context`), the tools and the kernel's
model turn read it from there, and the segment's execution context
carries its host.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, get_args

from inqtrix import aio
from inqtrix.agents.context_archive import runtime_texts
from inqtrix.agents.context_sources import SourceCoverageLedger
from inqtrix.agents.kernel.tool_spans import KernelToolSpans
from inqtrix.agents.narration import emit_narration
from inqtrix.agents.run_access import SAME_AS_ACTOR
from inqtrix.agents.presets import TIER_PRESETS, blocked_kernel_tools
from inqtrix.harness.contracts.tiers import TierId, TierPreset
from inqtrix.harness.contracts.budget import BudgetReport, current_budget_report
from inqtrix.harness.contracts.ports import InputInboxPort
from inqtrix.harness.contracts.results import SourcePolicy
# The facade as a whole: its function ``dispatch`` shares the name of the module it lives in.
from inqtrix import harness
from inqtrix.harness import role_refusal, skill_allows, skill_refusal, source_refusal, tier_refusal
from inqtrix.harness.contracts.context import PolicySnapshot
from inqtrix.harness.contracts.segments import SegmentContext, SegmentCounters, SegmentLimits, SufficiencyAdvice
from inqtrix.harness.contracts.evidence import SourceKind, WebRecency
from inqtrix.harness.contracts.narration import NarrationKind, NarrationPayload, RelatedKey
from inqtrix.harness.contracts.operations import GateState, PreviewContext, TrustedArtifact, render_tool_names
from inqtrix.harness.contracts.sources import SourceCoverageRecord
from inqtrix.harness.contracts.telemetry import INQTRIX_OPERATION_PURPOSE, INQTRIX_TOOL_CAPABILITY
from inqtrix.i18n import message_language, t
from inqtrix.prompt_language import AnswerLanguage

if TYPE_CHECKING:
    from pydantic import BaseModel

    from inqtrix.harness.contracts.control import AgentControlStore
    from inqtrix.providers.base import LLMProvider
    from inqtrix.settings import AgentPlatformSettings

log = logging.getLogger(__name__)


RESEARCH_WINDOWS: tuple[str, ...] = get_args(WebRecency)
"""The time windows a research run takes for its sources: what a kernel
tool may name for a research child, read from the type of the run request
so the two cannot drift apart."""


def kernel_policy(deps: "KernelDeps") -> PolicySnapshot:
    """The rules of the segment *deps* runs, as the guards of the call path read them.

    Folded at every call from the segment's values as they are then: a skill
    loaded in a model turn restricts the calls of the next turn on
    (:meth:`KernelDeps.apply_loaded_skills`). The guards and
    :meth:`KernelDeps.require_tool_allowed` read the same fold, so a rule
    holds alike for a model's call and for a check the kernel makes by name.
    """
    profile = deps.work_profile
    preset = deps.preset
    return PolicySnapshot(
        role=profile.name if profile is not None else "",
        role_tools=frozenset(profile.allowed_tools) if profile is not None else None,
        tier=preset.tier,
        clarification_rounds=preset.interaction.clarification_rounds,
        tier_blocked_tools=blocked_kernel_tools(preset),
        # Web and knowledge follow the run's switches; a kind without a switch is open.
        source_access={
            **{kind.value: "available" for kind in SourceKind},
            SourceKind.WEB.value: deps.source_policy.web,
            SourceKind.KNOWLEDGE.value: deps.source_policy.knowledge,
        },
        skill_tools=frozenset(deps.allowed_tool_union) if deps.allowed_tool_union is not None else None,
        autonomy=deps.autonomy,
        child_workflows=deps.child_workflows,
    )


def _refuse(text: str | None) -> None:
    """Raise the refusal *text* of a rule as the loud policy error of the chokepoint."""
    if text:
        from inqtrix.exceptions import AgentPolicyDenied

        raise AgentPolicyDenied(text)


@dataclass
class KernelDeps:
    """Everything one kernel segment execution needs (never checkpointed).

    Attributes:
        run_id: The executing run (= LangGraph thread_id).
        session_id: The conversation the run belongs to; kernel
            deliverables scope to it (the session-wide deliverable
            index), ``""`` for session-less API runs (then run-scoped).
        control: Control store for clarification/approval rows.
        platform: Server-side agent limits (never prompted).
        llm: The provider resolved for this request's provider stack.
        model: Resolved model override for the ``agent_kernel`` node
            (tier resolution result), ``None`` for provider default.
        reasoning_effort: Resolved effort override, ``None`` when unset.
        timeout: Per-LLM-call timeout in seconds.
        event_sink: Structured run-event emitter of the transition lane (the
            review pass); ``None`` without an event stream.
        aevent_sink: The awaited emitter of the segment on the process loop;
            ``None`` without an event stream.
        plugin_registry: The frozen catalog of the plugins' operations, which
            every operation call goes through; ``None`` degrades every
            operation tool to a visible not-available result, never a crash.
        tool_names: The model tool of each operation the declared catalog names
            (operation id -> tool name); the kernel's own texts name a tool from it
            (:func:`named_tools`), never by hand.
        execution: The segment's frozen context for capability calls,
            built by the host from the run's binding (never from a tool
            argument).
        run_service: Where the child tools read their children (``None``
            disables the child tools visibly).
        resolver: Builds child ``ResolvedAgentContext``s.
        child_ports: The host's factory of this run's child-run port
            (``None`` disables the child tools visibly).
        child_workflows: The workflows this run's workflow declares for
            its children; a child in any other is refused.
        interaction_ports: The host's factory of this run's interaction port
            (``None`` leaves questions to the user unavailable, visibly).
        principal: The verified submitting identity, threaded into
            child submissions for attribution/quota.
        tier: The admission tier, also used to resolve the segment policy.
        autonomy: The run's wire autonomy mode; research and batch children
            inherit it, a role run works in ``autonomous``.
        skill_service: Skill lookups for the disclosure block (``None``
            disables it visibly); the model loads a skill through the
            skills plugin.
        skills: ACTIVATED skills of this segment (attached at submit +
            loaded via ``load_skill``, incl. reconstructions from
            checkpointed load markers). A skill the model loaded in this
            segment is held as its id, revision and tool list
            (``segment_ports.LoadedSkill``).
        allowed_tool_union: Kernel-tool allowlist union of the
            activated skills; ``None`` = unrestricted. Enforced at the
            tool-body chokepoint (:meth:`require_tool_allowed`).
        source_policy: Effective per-run availability of web and project
            knowledge (web as switched for the session, knowledge iff the
            message attached a collection).
        web_research_profile: Server-selected profile of a research child;
            ``None`` when the tier takes research away, whose guard refuses
            the tool before a child is prepared.
        tool_use_counts: Successful source-tool invocations in this run
            segment, split into web and project knowledge for transparency.
        tool_call_limit: Effective run-wide tool-call allowance after folding
            explicit, durable extension decisions into the configured base.
        tool_call_ceiling: Operator maximum for that allowance; models and
            clients cannot widen it.
        cancel_token: Per-run cancel event; observed before every model
            call (the kernel's node boundary — a tool loop has no other
            deterministic chokepoint).
        budget_report: The host's measured run totals, also available to the transcript at close.
        context_trigger_tokens: Per-run compaction threshold in tokens
            (0 = compaction disabled for the segment). Resolved at
            deps-build time from the platform pin or the resolved
            model's card; the shared compiled graph reads it from the
            segment's context (its route), so one graph serves every model.
        counters: What the segment counts while it runs, shared with its
            context (the compaction's hold and its one warning).
        context_offload_chars: Bulk tool results above this many
            characters are archived in full without shortening the model
            handover (0 disables eager archival).
    """

    run_id: str
    control: "AgentControlStore"
    platform: "AgentPlatformSettings"
    llm: "LLMProvider"
    model: str | None
    reasoning_effort: str | None
    timeout: float
    model_overrides: dict[str, str] = field(default_factory=dict)
    """Selected model, model tier and effort before applying the execution preset.

Includes effective request settings and skill pins, but no model or effort
inferred from the kernel's own role. Final review, roles and knowledge
children use this selection; research children keep their independent model
routing.
"""
    session_id: str = ""
    clarified_answers: list[str] = field(default_factory=list)
    """Question/answer pairs the user already settled via ``ask_user``.

    The model receives answers through tool results. The coverage judge
    needs the same clarifications to assess the current task. Deduplicate
    the pairs because resuming the run re-executes the tool.
    """
    request_user_text: str = ""
    """The user's current instructions on the request, separate from the conversation history."""
    saved_user_words: str | None = None
    """Only earlier user lines, either from an explicit history or from the first graph input."""
    inbox: InputInboxPort | None = None
    attached_report_ids: tuple[str, ...] = ()
    """Research-Desk reports the USER attached to this run.

    The attachment is the consent: ``read_research_report`` refuses every
    id outside this tuple, so the model cannot read an arbitrary run it
    merely has visibility for. Resolved server-side at submit time and
    frozen for the run.
    """
    attached_report_titles: dict[str, str] = field(default_factory=dict)
    """The titles of :attr:`attached_report_ids`, resolved with them: a tool
    row names a report by the title the user saw, never by its run id."""
    event_sink: Any = None
    aevent_sink: Any = None
    plugin_registry: Any = None
    tool_names: Mapping[str, str] = field(default_factory=dict)
    tool_phases: Mapping[str, str] = field(default_factory=dict)
    """The phase each tool's calls serve, by tool name, as the declared catalog hints it
    (``Presentation.phase_hint``); a tool that names none is absent. The tool span of such a call carries it."""
    trusted_tools: Mapping[TrustedArtifact, frozenset[str]] = field(default_factory=dict)
    """The model tools whose message a reader may trust, by what it may trust there, from the declared
    catalog (:func:`~inqtrix.harness.tools_by_trusted_artifact`): a resumed segment takes source receipts
    only from these messages, and the transcript names material dependencies only from these."""
    execution: Any = None
    answer_writer: Any = None
    """The segment's answer writer (``harness.AnswerStreamWriter``), which the stream of its graph feeds the text
    of its model turns; ``None`` where the host wires no outlet for live text, and for a role, whose turns end in a
    typed result nobody reads as an answer."""
    visible_to: Any = None
    """The segment actor's visibility context (UserContext or None).

    The run owner's context, where it differs, is :attr:`owner_visible_to`.

    Child runs are created with the parent's principal, so reading a child
    row/result/outcome must present the SAME visibility the store
    authorizes against — under RLS a ``visible_to=None`` read only sees
    anonymous rows (``created_by_user_id IS NULL``), so an authenticated
    parent projecting its child would be denied (``RunNotFound``). Resolved
    once per segment, when the host opens it."""
    search_provider: Any = None
    """The run's search provider, guarded by its authority; capability calls
    get it through the segment host."""
    run_service: Any = None
    resolver: Any = None
    child_ports: Any = None
    child_workflows: frozenset[str] = frozenset()
    interaction_ports: Any = None
    fence_attempt: int | None = None
    """The claim attempt a write of this segment must still hold: the child-run and the interaction
    port hand it to the store, which refuses the write of a superseded attempt. ``None`` where the run
    cannot be reclaimed."""
    principal: Any = None
    owner_visible_to: Any = SAME_AS_ACTOR
    """The run owner's visibility, for reads that both subjects must pass.

    A segment that another editor continues reads, revises and lists a
    session canvas document only when the editor and the owner may both
    see the run that anchors it
    (:func:`inqtrix.agents.run_access.arun_visible_to_both`). The segment
    sets it once; :data:`~inqtrix.agents.run_access.SAME_AS_ACTOR` when the
    actor is the owner or the run has no recorded owner."""
    autonomy: str = "balanced"
    tier: TierId = TierId.STANDARD
    max_tier: TierId = TierId.TIEF
    skill_service: Any = None
    skills: list[Any] = field(default_factory=list)
    loaded_skills: list[Any] = field(default_factory=list)
    """The skills the model loaded in the current model turn: they join ``skills`` at the
    next turn boundary (:meth:`apply_loaded_skills`), so every call of one turn meets the
    same rule, whichever of them finishes first."""
    offered_skills: dict[str, str] = field(default_factory=dict)
    """The label of every skill the segment's catalog offers the model to load, by id: an
    approval card names a skill load by it."""
    attached_skills: tuple[Any, ...] = ()
    """The skills the request attached, as the segment resolved them before
    any ``load_skill``. The run's first message states the output-form rule
    from these; every rebuild of that message (the review's assignment)
    reads the same set, so a skill loaded mid-run never changes the rule."""
    report_requirement: str = ""
    """The composed result requirement this run is frozen under (free text
    plus attached rules, each with its origin marker). The kernel writes
    under it through its first user message."""
    report_rules: tuple[dict[str, Any], ...] = ()
    """The library rules this run is frozen under, as the router resolved
    them (``{template_id, label, title, revision}`` per distinct rule). The
    transcript descriptor binds their revisions, so another run reads
    this run's transcripts only while the rules are unchanged and still
    visible to it."""
    session_history: str = ""
    _summary_documents: str | None = None
    """Document headers at the segment's latest compaction or resume, outside the checkpoint."""

    artifact_registry: tuple[dict[str, Any], ...] = ()
    collection_catalog: tuple[Any, ...] | None = None
    """Knowledge collections this run may reach, listed for the
    model in the user message. ``None`` means the catalog could not be
    read (block omitted — never a silent "no collections"); an empty
    tuple is a real, stated state. Latched by
    ``collection_catalog_loaded`` so a Deep run's second message build
    does not list twice."""
    collection_catalog_loaded: bool = False
    last_response_form: str = ""
    prior_evidence_count: int = 0
    effective_response_form: str = ""
    question: str = ""
    answer_language: AnswerLanguage = field(
        default_factory=lambda: AnswerLanguage(code=None, source="unresolved")
    )
    """The segment's one answer-language decision (code and source), set by
    the kernel's ``_build_deps`` from the unfiltered question and the
    request's interface language, or for a role run from its handover. Every
    server text of the run reads its code, every writing prompt its
    directive. The default only serves dependencies a test builds by hand."""
    time_zone: str = ""
    """The IANA zone of the run's date: the request's zone, else the
    operator's (``INQTRIX_TIME_ZONE``); empty reads the server's own clock.
    The assignment's date line and every child run read it."""
    allowed_tool_union: set[str] | None = None
    source_policy: SourcePolicy = field(default_factory=SourcePolicy)
    web_research_profile: str | None = None
    tool_use_counts: dict[str, int] = field(
        default_factory=lambda: {"web": 0, "knowledge": 0}
    )
    web_searches: int = 0
    """Instant web searches this run executed itself, success only: the
    provider ran each one. Rebuilt from the checkpointed tool messages at
    segment start (``_checkpointed_web_searches``). A delegated research
    spends web budget but is no search of this run."""
    knowledge_searches: int = 0
    """Searches of the knowledge base this run executed itself, success
    only. Rebuilt from the checkpointed tool messages at segment start
    (``_checkpointed_knowledge_searches``). Reading or citing a document
    uses the knowledge source but is no search."""
    source_coverage: SourceCoverageLedger = field(default_factory=SourceCoverageLedger)
    """What this run actually read of every source version:
    rebuilt from checkpointed tool artifacts at segment start
    (``_checkpointed_source_coverage``) and fed by the update stream. The
    sufficiency judge reads it; the execution snapshot publishes it."""
    tool_call_limit: int = 0
    tool_call_ceiling: int = 0
    knowledge_scope_explicit: bool = False
    knowledge_scope: str | None = None
    """The persisted scope label of the admitted request (``"all"`` for the
    session switch), handed to delegated children with the boundary."""
    """Whether the run's knowledge scope is the USER's own pick.

    Submission pins every knowledge-capable run to a concrete collection
    set, so the pinned ids alone cannot distinguish a deliberate scope
    from the "everything visible" default. This flag carries that intent
    into the balanced gate predicate: a user-scoped search is already
    approved by the act of scoping. Fail-closed — an unset flag (legacy
    row, missing segment context) keeps the gate."""
    shown_gate: tuple[frozenset[str], frozenset[str]] | None = None
    """The calls of the turn a tool approval parked and, of those, the calls its card showed
    (both as tool-call ids); set when a segment resumes such an approval. A shown call stays
    gated whatever the rule says by now, so the decision meets it: the rule as this segment
    folds it can differ (a run-wide grant counts only for its giver). A call of the turn the
    card did not show runs only while the rule still frees it; otherwise it lands in
    :attr:`not_asked`."""
    not_asked: set[str] = field(default_factory=set)
    """The calls of a resumed turn that the rule gates by now and nobody was asked about (tool-call
    ids). Each is answered without running, in the same state update as the decision
    (:class:`~inqtrix.harness.runtime.middleware.approval.KernelApprovalMiddleware`), so the checkpoint
    holds the answer when the run parks again or the process ends before the tools run: the
    model reads that it needs an approval of its own, and a new call of the tool asks for it."""
    tool_grants: frozenset[str] = frozenset()
    """Run-wide tool grants: tools the user approved with
    ``approval_scope='run'``, folded from decided approval rows at every
    segment start (``effective_tool_grants``); a grant of one read-only
    tool holds for every read-only tool of the run. Only the balanced-mode
    gate predicates consult this — strict stays per-call and
    the tools gated in every mode are excluded by construction."""
    target_document_id: str = ""
    """Editor document the run explicitly targets, mirrored from
    ``RunRequest.document_id``. When set, the editor tools refuse every
    other document; empty means the model may work on any document it has
    read."""
    work_profile: Any = None
    """The ``RoleProfile`` of an internal role run; ``None`` for the
    conversational kernel. A role has a bounded tool surface, enforced at
    compile time (the tool is absent from the prompt) AND at the dispatch
    chokepoint below — one visibility, two layers."""
    released_sources: frozenset[tuple[str, str]] = frozenset()
    """``(coverage kind, source id)`` pairs a role run may re-read: what its
    parent run read or produced, taken from the typed handover. A role
    re-reads, it never acquires — so it needs no user approval of its own
    and can reach nothing its parent did not already reach."""
    released_evidence_run_id: str = ""
    """The run whose evidence ledger this role was handed (the handover's
    ``evidence_run_id``), set by :meth:`hydrate_evidence` once its visibility
    was checked. That run is the parent the role works for and is parked on
    it while the role reads, so it has no completed result by construction;
    its ledger is read like this run's own, never re-authorized as a
    finished foreign origin."""
    editor_read_receipts: dict[str, int] = field(default_factory=dict)
    """Durable read receipts: document_id -> revision the model
    actually READ in this run via ``read_editor_document``/
    ``search_editor_document``. ``propose_editor_patch`` refuses targets
    without a receipt, refuses a target whose last read found it in
    collaboration mode (:attr:`editor_read_modes`), and pins the receipt
    revision as ``expected_revision`` (server-side 409 on drift).
    Reconstructed at segment start from checkpointed ToolMessages with a
    producing-tool check — losing a receipt only forces a re-read
    (fail-closed), unlike a lost skill RESTRICTION, which aborts the
    resume."""
    editor_read_titles: dict[str, str] = field(default_factory=dict)
    """document_id -> title the run's reads of the editor document found, from the read
    tool's own record like :attr:`editor_read_modes`; an approval card names a proposal's
    document by it."""
    editor_read_modes: dict[str, str] = field(default_factory=dict)
    """document_id -> content mode (``markdown`` or ``collaboration``) the
    run's LAST read of the document found, set by the two editor read tools
    next to the receipt. Rebuilt with the receipts at segment start, and
    only from the read tool's own record in its tool-message artifact
    (:data:`~inqtrix.agents.kernel.projections.editor.EDITOR_READ_RECORD`), never from
    the result text. A document missing here is not known to be in
    collaboration mode, and a proposal to it asks for approval as before.
    Read through :func:`collaboration_document_read` only."""
    evidence_refs: dict[str, dict[str, Any]] = field(default_factory=dict)
    gathered_reference_ids: set[str] = field(default_factory=set)
    """The ledger ids this run's own source tools registered or found again:
    search hits, cited passages, web searches, the evidence of a delegated
    research. The ledger also holds what the run was handed, the references
    of earlier turns and of documents it read, so that their labels stay
    citable; those are not this run's basis of work. Stored with the ledger
    and restored with it (:meth:`hydrate_evidence`)."""
    web_search_ledger: dict[str, Any] = field(
        default_factory=lambda: {
            "schema_version": 1,
            "kind": "web_search_ledger",
            "searches": {},
        }
    )
    _evidence_lock: threading.RLock = field(
        default_factory=threading.RLock, repr=False
    )
    _evidence_write: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    """One ledger write at a time, each with the ledger as it stands when its turn comes."""
    document_analyses: list[dict[str, Any]] = field(default_factory=list)
    """The reading records of this run's document analyses
    (``agents.document_table``): rebuilt from the checkpointed messages of
    the analysis tool at every segment start, and extended by each analysis
    of this segment as it ends."""
    document_windows_used: int = 0
    """The granted windows of all reading records this run has received."""
    _source_use_lock: threading.Lock = field(
        default_factory=threading.Lock, repr=False
    )
    cancel_token: threading.Event | None = None
    budget_report: BudgetReport | None = field(default_factory=current_budget_report, repr=False)
    context_trigger_tokens: int = 0
    context_offload_chars: int = 0
    context_input_budget: int = 0
    model_gateway: Any = None
    """The run's ``ModelPort`` (``providers.gateway.ModelGateway``); every model call of the segment goes through it."""
    model_route: Any = None
    """The route of the segment's own node, resolved once by the gateway."""
    counters: SegmentCounters = field(default_factory=SegmentCounters, repr=False)
    phases: Any = field(default=None, repr=False)
    """The run's phases (``harness.phases.EventPhaseReporter``), set once the segment's snapshot can be
    built: the stream opens and ends the phases of the calls, the answer turn runs ``write``, the review
    ``review`` and ``revise``."""
    turn_started_ns: int | None = None
    """When the segment's latest model turn began, in Unix nanoseconds; ``None`` before its first. A turn is
    the answer turn only once it ended, so the span of ``write`` starts here (``algorithm._kernel_phase_span``)."""
    context_sources_available: bool = False
    _source_receipt: dict[str, Any] = field(default_factory=dict, repr=False)
    _source_receipt_lock: Any = field(default_factory=threading.RLock, repr=False)
    source_service: Any = None
    tool_attempts: dict[tuple[str, str, str], int] = field(default_factory=dict)
    """How many attempt markers each call of the run left when the segment started."""
    context_has_external_inputs: bool = False
    memory: Any = None
    """The shared AgentMemoryService (None = feature not wired)."""
    memory_opt_in: bool = False
    """Per-user opt-in resolved once per segment; a read error degrades
    to False visibly (memory is never silently enabled)."""
    memory_briefing: str = ""
    """Recalled non-evidentiary briefing — context, never citable."""
    memory_recalled: bool = False
    """Once-per-segment recall latch (deep verify rebuilds the user
    message and must not trigger a second briefing round-trip)."""
    stack_name: str = ""
    """Provider stack of THIS run ("" = default) — threaded into child
    submissions so a parent on stack X never fans out on default."""
    memory_status: str = "disabled"
    """disabled | used | empty | unavailable: the vocabulary of
    :meth:`~inqtrix.services.agent_memory_service.AgentMemoryService.recall_briefing`
    plus ``disabled`` for a recall the gates skipped."""
    review_facts: dict[str, Any] = field(default_factory=dict)
    """What this segment's review decided, for the outcome record:
    ``last_review`` (its status, round and, when unavailable, reason) and, for
    a completed review, the ``assessment``, the ``results`` settled so far
    and the ``language``. The record builds the review report from them
    when it is sent, so a located finding no revision decided yet is named
    by the exit that stopped it. Written by ``_deep_verify`` at each
    decision, so a cancel or error after the verdict still reports it, and
    as ``last_review`` ``waived`` when the run's Stufe skips the review.
    Never checkpointed: a resumed segment rebuilds them when it decides its
    review again (a role's verdict is read from its existing child, an
    in-prompt review is called again)."""
    outcome_sent: bool = False
    """Whether this segment sent its outcome record."""
    review_line_open: bool = False
    """Whether the review's transcript line still says it is in progress; a
    stop ends it (``close_open_calls``)."""
    phase_ids: frozenset[str] = frozenset()
    """The phases the run's workflow declares; a transcript line may name one (:meth:`knows`)."""
    kept_history: set[str] = field(default_factory=set)
    """The archive parts this segment's compaction kept the history in; a
    transcript line may name one (:meth:`knows`)."""
    transcript_archive_id: str = ""
    """The transcript this segment archived; the end of the segment archives
    one first where it is empty, and deletes the checkpoint only then."""

    def emit(self, event_type: str, payload: dict[str, Any]) -> None:
        """Emit one run event from the transition lane (the review pass)."""
        if self.event_sink is not None:
            self.event_sink(event_type, payload)

    async def aemit(self, event_type: str, payload: dict[str, Any]) -> None:
        """Emit one run event from the process loop."""
        if self.aevent_sink is not None:
            await self.aevent_sink(event_type, payload)

    @property
    def preset(self) -> TierPreset:
        """The policy for this tier on the current deployment."""
        return TIER_PRESETS[self.tier]

    def segment_context(self) -> SegmentContext:
        """The context this segment's graph reads at call time, built fresh for every stream call."""
        return SegmentContext(
            execution=self.execution,
            route=self.model_route,
            limits=SegmentLimits(
                tool_call_limit=self.tool_call_limit,
                max_concurrency=self.preset.max_concurrency,
                tool_caps={
                    self.tool_names[operation]: cap
                    for plan in self.execution.plans.values()
                    for operation, cap in plan.operation_caps.items()
                } if self.execution is not None else {},
            ),
            counters=self.counters,
            phases=self.phases,
            texts=runtime_texts(
                self.tool_names, self.trusted_tools,
                evidence_refs=self.evidence_refs if not self.narrowed and self.work_profile is None else None,
            ),
            spans=KernelToolSpans(self.tool_phases),
            product=self,
            narrate=self.narrate,
            inbox=self.inbox,
            answer=self.answer_writer,
        )

    def title_of(self, item_id: str) -> str:
        """The title the run knows for *item_id*.

        A reference's title or URL, a search's query, an attached report's title, the title of a
        project document a reference of the run comes from, or the label of a skill the segment's
        catalog offers.
        """
        with self._evidence_lock:
            reference = self.evidence_refs.get(item_id)
            if reference is not None:
                title = reference.get("title") or reference.get("url") or ""
                return title if isinstance(title, str) else ""
            search = (self.web_search_ledger.get("searches") or {}).get(item_id)
            if search is not None:
                query = search.get("query") or ""
                return query if isinstance(query, str) else ""
            document_titles = (
                reference.get("title") for reference in self.evidence_refs.values() if reference.get("document_id") == item_id
            )
            document_title = next((title for title in document_titles if isinstance(title, str) and title.strip()), "")
        if document_title:
            return document_title
        title = self.attached_report_titles.get(item_id) or self.offered_skills.get(item_id, "")
        return title if isinstance(title, str) else ""

    def preview_context(self) -> PreviewContext:
        return PreviewContext(run_id=self.run_id, language=self.answer_language.code, title_of=self.title_of)

    def absorb_coverage(self, records: Sequence[SourceCoverageRecord]) -> None:
        self.source_coverage.absorb_many(records)

    async def review_line(
        self,
        kind: NarrationKind,
        template_key: str,
        *,
        final: bool,
        params: Mapping[str, int | str] | None = None,
        related: Sequence[RelatedKey] = (),
    ) -> None:
        """The review pass's one transcript line, in its phase; a line still in progress stays open until a final one.

        The pass names a template of its own and its count; *related* adds what the
        line is about beside the phase (the closing line names the outcome record).
        """
        self.review_line_open = not final
        await self.narrate(
            narration_id="kernel_deep_review",
            kind=kind,
            template_key=template_key,
            params=params,
            related=(RelatedKey(kind="phase", key="review"), *related),
            phase_id="review",
            final=final,
        )

    async def clarifications(self) -> Sequence[Any]:
        """The run's clarification rounds as the control store keeps them, newest first."""
        from inqtrix.agents.clarification import run_clarifications

        return run_clarifications(await self.control.list_clarifications(self.run_id))

    async def keep_history(self, encoded: Sequence[Mapping[str, Any]], text: str) -> str:
        """Keep the messages a compaction takes out of the view in the run archive; the part's id.

        With context sources the exact messages go in privately, as a later read of a source needs
        them; otherwise their text goes in as it reads.
        """
        if self.context_sources_available:
            rendered = json.dumps(list(encoded), ensure_ascii=False)
            kept = await self.append_private_context_archive(
                "Compacted history", rendered, list(encoded), "compaction_json"
            )
        else:
            kept = await self.append_context_archive("Compacted history", text)
        self.kept_history.add(kept)
        return kept

    async def keep_result(self, encoded: Mapping[str, Any]) -> str:
        """Keep one tool result that leaves the model's view in the run archive; the part's id.

        With context sources the exact message goes in privately, as a later read of a source needs
        it; otherwise its text goes in, in parts where it is long.
        """
        original = json.dumps(encoded, ensure_ascii=False)
        if self.context_sources_available:
            return await self.append_private_context_archive(
                "Model context recovery", original, [encoded], "message_json"
            )
        parts = await self.append_context_archive_chunked("Model context recovery", original)
        return parts[0] if parts else ""

    async def judge_sufficiency(self, judged: Sequence[int]) -> SufficiencyAdvice | None:
        """The advice on the evidence so far, or ``None``; *judged* are the states advised before."""
        from inqtrix.agents.kernel.sufficiency import sufficiency_advice

        return await sufficiency_advice(self, judged)

    def counted_input(self, tokens: int) -> AbstractContextManager[None]:
        from inqtrix.observability.context import bind_counted_input

        return bind_counted_input(tokens)

    def summary_call(self) -> AbstractContextManager[Any]:
        from inqtrix.agents.telemetry import COMPACTION_PURPOSE
        from inqtrix.observability.context import bind_purpose

        return bind_purpose(COMPACTION_PURPOSE)

    @contextmanager
    def attempt_scope(self, deadline: float) -> Iterator[Any]:
        from inqtrix.providers.base import (
            ProviderAttemptBudget,
            current_provider_attempt_budget,
            provider_attempt_scope,
        )

        budget = current_provider_attempt_budget() or ProviderAttemptBudget(deadline=deadline)
        with provider_attempt_scope(budget):
            yield budget

    def gate_state(self, knowledge_search_tool: str) -> GateState:
        """What an approval rule reads of the segment: its run-wide grants, its picked scope, its documents."""
        grants = frozenset(self.tool_grants or ())
        return GateState(
            granted_tools=grants,
            knowledge_scope_picked=bool(self.knowledge_scope_explicit),
            knowledge_search_granted=bool(knowledge_search_tool) and knowledge_search_tool in grants,
            collaboration_documents=collaboration_documents(self),
        )

    async def summary_hints(self, tools: frozenset[str], *, refresh: bool) -> tuple[str, bool]:
        """Only this segment's reading options, never carried into the next summary."""
        from inqtrix.agents.kernel.compaction_texts import summary_documents

        if self.work_profile is not None or self.narrowed:
            return "", False
        hints = []
        fetched = False
        reader = runtime_texts(self.tool_names, self.trusted_tools).archive_reader
        if reader and reader in tools and self.execution.session_id:
            if refresh or self._summary_documents is None:
                self._summary_documents = summary_documents(await self.execution.artifacts.list_for_session(), reader)
                fetched = True
            if self._summary_documents:
                hints.append(self._summary_documents)
        if self.context_sources_available:
            search = named_tools("{tool:context.search}", self)
            if search in tools:
                hints.append(f"Exact wording of earlier turns: {search} over this conversation.")
        return "\n".join(hints), fetched

    def summary_request(self, conversation: str) -> str:
        """The request to the model that condenses *conversation*, the history a compaction takes out."""
        from inqtrix.agents.kernel.compaction_texts import summary_request

        return summary_request(conversation)

    def summary_message(
        self,
        *,
        assignment: str,
        clarifications: Sequence[Any],
        summary: str,
        archive_refs: Sequence[str],
        todos: Any,
        skills: Sequence[str],
    ) -> str:
        """The message that stands for the compacted history: the run's own words outside the fence."""
        from inqtrix.agents.kernel.compaction_texts import render_summary_message

        return render_summary_message(
            assignment=assignment,
            question=str(self.question or "").strip(),
            clarifications=clarifications,
            summary=summary,
            archive_refs=list(archive_refs),
            archive_prefix=self.context_archive_prefix,
            archive_pointer=runtime_texts(self.tool_names, self.trusted_tools).archive_pointer,
            todos=todos,
            skills=list(skills),
        )

    async def narrate(
        self,
        *,
        narration_id: str,
        kind: NarrationKind,
        template_key: str,
        params: Mapping[str, int | str] | None = None,
        related: Sequence[RelatedKey] = (),
        phase_id: str | None = None,
        final: bool = True,
    ) -> None:
        """One transcript line by its template, for the desk to word in the run's answer language.

        Its strings pass the run's reader guard, and its references are held
        against what the run knows (:func:`~inqtrix.agents.narration.emit_narration`).
        """
        await emit_narration(
            self.aemit,
            NarrationPayload(
                narration_id=narration_id,
                kind=kind,
                template_key=template_key,
                params=dict(params or {}),
                language=message_language(self.answer_language.code),
                phase_id=phase_id,
                related=tuple(related),
                final=final,
            ),
            guard=self.guard_reader_text,
            knows=self.knows,
        )

    def knows(self, ref: RelatedKey) -> bool:
        """Whether the run knows what *ref* names, from what it holds in memory; no store is asked.

        A call the run started (its checkpoint and its stream name it), a phase
        its workflow declares, and an entity it wrote: its outcome record, or
        an archive part its compaction kept the history in.
        """
        from inqtrix.agents.run_outcome import outcome_id

        if ref.kind == "invocation":
            return ref.key in self.counters.emitted_tool_start_ids
        if ref.kind == "phase":
            return ref.key in self.phase_ids
        return ref.key == outcome_id(self.run_id) or ref.key in self.kept_history

    def remember_document_analysis(self, record: dict[str, Any]) -> None:
        """A child returned one reading record. The next child sees the remaining allowance."""
        self.document_analyses.append(record)
        self.document_windows_used += record["windows_granted"]

    def activate_skill(self, record: Any) -> None:
        """Track one activated skill and widen the tool allowlist."""
        if any(existing.id == record.id for existing in self.skills):
            return
        self.skills.append(record)
        from inqtrix.agents.skills_runtime import allowed_tool_names

        self.allowed_tool_union = allowed_tool_names(self.skills)

    def record_loaded_skill(self, record: Any) -> None:
        """Hold a skill the model loaded until the next model turn begins."""
        if any(existing.id == record.id for existing in (*self.skills, *self.loaded_skills)):
            return
        self.loaded_skills.append(record)

    def apply_loaded_skills(self) -> None:
        """At a turn boundary: activate the skills the model loaded in the turn that ended."""
        loaded, self.loaded_skills = self.loaded_skills, []
        for record in loaded:
            self.activate_skill(record)

    async def require_tool_allowed(self, tool_name: str) -> None:
        """Every rule over *tool_name*, asked by name: per assignment of a batch, and before a re-read is offered.

        The run's authority, the role, the tools the
        tier takes away, the activated skills and the source policy, in that
        order. Role, tier, the activated skills and the source policy are the
        rules the guards of the call path ask for a generated tool
        (:mod:`inqtrix.harness.core_guards`, the plugin ``skills``).
        A generated tool is checked as its manifest says (``skill_check_as``,
        ``skill_exempt``).

        Raises:
            PermissionError: One of the rules refuses the tool, surfaced as a
                loud tool error the model must acknowledge.
        """
        from inqtrix.agents.source_policy import KNOWLEDGE_TOOL_NAMES, WEB_TOOL_NAMES, require_kernel_tool_allowed

        policy = kernel_policy(self)
        await self._require_authority()
        _refuse(role_refusal(policy, tool_name))
        _refuse(tier_refusal(policy, tool_name, self._tier_hint(tool_name)))
        _refuse(self._skill_reason(policy, tool_name))
        if tool_name in WEB_TOOL_NAMES or tool_name in KNOWLEDGE_TOOL_NAMES:
            _refuse(source_refusal(policy, tool_name, "web" if tool_name in WEB_TOOL_NAMES else "knowledge"))
        else:
            # Any other name: the policy's own check. It knows the batch, which is generated and
            # reaches its sources through the check of each assignment, not through this line.
            require_kernel_tool_allowed(tool_name, policy=self.source_policy)

    async def require_call_allowed(self, tool_name: str) -> None:
        """Check authority before entering the generated tool path."""
        await self._require_authority()

    def _model_tool(self, tool_name: str) -> Any:
        """How the catalog declares *tool_name* as a model tool, or ``None`` where no operation of it declares one."""
        if self.plugin_registry is None or not self.plugin_registry.frozen:
            return None
        try:
            return self.plugin_registry.operation_for_tool(tool_name).model_tool
        except KeyError:
            return None

    def _skill_terms(self, tool_name: str) -> dict[str, Any]:
        """Under which name a skill's tool list checks *tool_name*, and whether its manifest frees it."""
        tool = self._model_tool(tool_name)
        return {
            "check_as": tool.skill_check_as if tool is not None else None,
            "exempt": tool is not None and tool.skill_exempt,
        }

    def _skill_reason(self, policy: PolicySnapshot, tool_name: str) -> str | None:
        """Why the activated skills refuse *tool_name* under *policy*, or ``None``; a refusal is logged."""
        return skill_refusal(policy, tool_name, **self._skill_terms(tool_name))

    def skill_allows(self, tool_name: str) -> bool:
        """Whether the activated skills let the segment call *tool_name* now.

        Asked at every model call, so it writes nothing and counts nothing; the call itself
        still meets every rule (:meth:`require_tool_allowed`).
        """
        return skill_allows(kernel_policy(self), tool_name, **self._skill_terms(tool_name))

    def _tier_hint(self, tool_name: str) -> str:
        """What a tier refusal tells the model to do instead: the hint the tool's manifest names."""
        tool = self._model_tool(tool_name)
        return tool.blocked_hint if tool is not None else ""

    async def _require_authority(self) -> None:
        # Every tool call checks the run's authority, also in a segment
        # without an actor.
        if self.execution is not None:
            await self.execution.authority_check()

    def require_released(self, kind: str, source_id: str) -> None:
        """A role re-reads what its parent run reached — nothing else.

        No-op for the conversational kernel. For a role run the target of
        every reader must be one of the handover's released sources.

        Raises:
            AgentPolicyDenied: The target lies outside the handover.
        """
        if self.work_profile is None or (kind, source_id) in self.released_sources:
            return
        log.warning(
            "Read blocked: %s target outside the handover of role '%s'.",
            kind,
            self.work_profile.name,
        )
        from inqtrix.exceptions import AgentPolicyDenied

        raise AgentPolicyDenied(
            "This source is not part of your handover. A role re-reads what "
            "the assigning run released; name the gap in your result instead."
        )

    def record_source_tool_use(self, source: str) -> None:
        """Increment one successful source-tool invocation."""
        if source not in ("web", "knowledge"):
            raise ValueError(f"Unknown source-tool counter: {source!r}")
        with self._source_use_lock:
            self.tool_use_counts[source] = self.tool_use_counts.get(source, 0) + 1

    def earlier_user_text(self) -> str:
        """Earlier user lines, already projected on resume, followed by confirmed hints."""
        from inqtrix.agents.report_quality import user_authored_text

        prior = self.saved_user_words
        if prior is None:
            prior = user_authored_text(history=self.session_history)
        return user_authored_text(prior, *(self.inbox.user_words if self.inbox is not None else ()))

    def user_text(self) -> str:
        """Every text of this run the user wrote, as one guard haystack.

        The writer guard asks one question of it: does this identifier
        stand in the user's own words? Order and duplication do not matter,
        so the blocks are simply joined - but WHOSE words they are decides
        whether the guard holds, so each block is projected to its user
        half first (:func:`report_quality.user_authored_text`).

        A skill's answers are deliberately absent: they come from an
        extraction call (the skills plugin's input check) unless the user was
        asked, so they are model output wearing the user's shape.

        The graph's separate user projection survives a resume without treating
        the rest of the prompt or the model's choices as user instructions.
        """
        from inqtrix.agents.report_quality import user_authored_text

        return user_authored_text(
            self.question, self.request_user_text, self.earlier_user_text(),
            clarifications=self.clarified_answers,
        )

    def guard_reader_text(self, text: str) -> str:
        """One text this run hands a reader, with any leaked id taken out.

        This run's binding of the shared guard: what its ledger could
        have been copied from, minus what the user wrote themselves. Only
        the authorship question — the surfaces it serves are written once
        and never edited, so "was it already standing" has no earlier
        version to ask about.

        A canvas write can refuse and let the loop try again. These
        cannot: a narration line and a clarification round describe or
        interrupt something that already happened, and the turn that
        produced them is over. So the repair is deterministic — the
        identifier is replaced by a marker in the run's answer language,
        which keeps the step visible instead of dropping text the reader
        would never learn was missing.
        """
        from inqtrix.agents.report_quality import (
            guarded_reader_text,
            writer_identifiers,
        )

        with self._evidence_lock:
            registered = list(self.evidence_refs.values())
        return guarded_reader_text(
            text,
            writer_identifiers(registered),
            authored_by=self.user_text(),
            marker=t(
                {"language": self.answer_language.code},
                "agent_reader_identifier_removed",
            ),
        )

    def hold_back(self, text: str) -> int:
        """How many characters at the end of *text* wait for what follows.

        The longest end that may still become a citation label, or an
        identifier of the run's ledger that :meth:`guard_reader_text` would
        take out: the answer the model writes reaches the reader in parts, and
        a label or an identifier cut by the border of two parts would pass the
        guard unseen.
        """
        from inqtrix.agents.report_quality import open_identifier_tail, writer_identifiers
        from inqtrix.citation_labels import open_citation_tail

        with self._evidence_lock:
            registered = list(self.evidence_refs.values())
        return max(open_citation_tail(text), open_identifier_tail(text, writer_identifiers(registered)))

    @staticmethod
    def reference_id(ref: dict[str, Any]) -> str:
        """Return the stable opaque id of one canonical evidence record."""
        from inqtrix.agents.evidence import dedup_key

        key = dedup_key(ref)
        if not key:
            return ""
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
        return f"ref_{digest}"

    @classmethod
    def ledger_id(cls, ref: dict[str, Any]) -> str:
        """The id a ledger files a reference under: its own, else its content hash.

        One derivation for every reader and writer of a ledger, so the id a
        role reads a source under is the id its parent confirms it by.
        """
        return str(ref.get("reference_id") or cls.reference_id(ref))

    async def hydrate_evidence(self, run_id: str = "") -> None:
        """Restore the evidence ledger: this run's after park/resume, or a released run's.

        Args:
            run_id: Another run whose ledger a role run re-reads (the
                handover's ``evidence_run_id``). Its visibility is checked
                first, so a revoked grant leaves the role without that
                ledger instead of reading it past the revocation. Empty
                restores this run's own ledger.

        Raises:
            AgentPolicyDenied: The released run is no longer visible.
        """
        from inqtrix.harness.contracts.ports import ArtifactNotFound

        source_run_id = run_id or self.run_id
        if source_run_id != self.run_id:
            store = getattr(self.run_service, "run_store", None)
            try:
                if store is None:
                    raise LookupError("run store unavailable")
                await store.aget(source_run_id, visible_to=self.visible_to)
            except Exception as exc:  # noqa: BLE001 — every miss is a denial
                from inqtrix.exceptions import AgentPolicyDenied

                raise AgentPolicyDenied(
                    "The released evidence ledger is no longer readable."
                ) from exc
            self.released_evidence_run_id = source_run_id
        artifact_id = f"art_{source_run_id[-12:]}_evidence"
        try:
            record, _ = await self.control.get_artifact(source_run_id, artifact_id)
        except ArtifactNotFound:
            return
        changed = False
        with self._evidence_lock:
            raw_ledger = record.payload.get("web_search_ledger")
            if isinstance(raw_ledger, dict):
                from inqtrix.evidence import merge_web_search_ledgers

                self.web_search_ledger = merge_web_search_ledgers(
                    [self.web_search_ledger, raw_ledger]
                )
            stored_ids: list[str] = []
            for raw in record.refs:
                ref = dict(raw)
                ref_id = self.ledger_id(ref)
                if ref_id:
                    ref["reference_id"] = ref_id
                    changed = (
                        self._ensure_reference_label(ref_id, ref) or changed
                    )
                    self.evidence_refs[ref_id] = ref
                    stored_ids.append(ref_id)
            if source_run_id == self.run_id:
                # What this run gathered before it parked. A ledger stored
                # before the marker existed names none: such a run keeps the
                # list it had, every reference of its ledger. A released
                # ledger is another run's and adds nothing here.
                marked = record.payload.get("gathered_reference_ids")
                self.gathered_reference_ids.update(
                    (str(item) for item in marked if str(item) in self.evidence_refs)
                    if isinstance(marked, list)
                    else stored_ids
                )
        if changed and source_run_id == self.run_id:
            # A released ledger is read, never written back.
            await self._persist_evidence_artifact()

    async def register_references(
        self,
        refs: list[dict[str, Any]] | tuple[dict[str, Any], ...],
        *,
        gathered: bool = True,
    ) -> list[dict[str, Any]]:
        """Merge trusted tool evidence and persist the canonical ledger.

        Args:
            refs: The references to merge.
            gathered: Whether a source tool of THIS run found them (the
                default). ``False`` for references the run is handed so that
                their labels stay citable: those of earlier turns and of a
                document it reads. They join the ledger and are not its
                basis of work (:attr:`gathered_reference_ids`).
        """
        from inqtrix.agents.evidence import merge_missing_evidence_fields
        from inqtrix.urls import safe_public_url_identity

        registered: list[dict[str, Any]] = []
        changed = False
        with self._evidence_lock:
            for raw in refs:
                ref = dict(raw)
                raw_url = str(ref.get("url") or "").strip()
                if raw_url:
                    if raw_url.casefold().startswith(
                        ("http://", "https://")
                    ):
                        try:
                            ref["url"] = safe_public_url_identity(raw_url).url
                        except ValueError:
                            continue
                    elif not raw_url.casefold().startswith("inqtrix://"):
                        continue
                ref_id = self.ledger_id(ref)
                if not ref_id:
                    continue
                ref["reference_id"] = ref_id
                existing = self.evidence_refs.get(ref_id)
                if existing is None:
                    self._ensure_reference_label(ref_id, ref)
                    self.evidence_refs[ref_id] = ref
                    existing = ref
                    changed = True
                else:
                    changed = (
                        merge_missing_evidence_fields(existing, ref) or changed
                    )
                    changed = (
                        self._ensure_reference_label(ref_id, existing)
                        or changed
                    )
                registered.append(dict(existing))
                if gathered and ref_id not in self.gathered_reference_ids:
                    self.gathered_reference_ids.add(ref_id)
                    changed = True
        if changed:
            await self._persist_evidence_artifact()
        return registered

    async def _persist_evidence_artifact(self) -> None:
        """Persist trusted refs and provider-returned search lineage.

        Writes queue in the order they were asked for, and each writes the
        ledger as it stands when its turn comes: a later write never stores
        less than an earlier one.
        """
        async with self._evidence_write:
            with self._evidence_lock:
                payload = {
                    "schema_version": 1,
                    "web_search_ledger": dict(self.web_search_ledger),
                    "gathered_reference_ids": sorted(self.gathered_reference_ids),
                }
                refs = [dict(ref) for ref in self.evidence_refs.values()]
            await self.control.upsert_artifact(
                run_id=self.run_id,
                kind="evidence_bundle",
                session_id=None,
                title="Kernel evidence",
                status="ready",
                content_markdown="",
                payload=payload,
                refs=refs,
                updated_by="agent",
                artifact_id=f"art_{self.run_id[-12:]}_evidence",
            )

    async def register_web_search_ledger(
        self,
        ledger: dict[str, Any],
        references: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
        *,
        gathered: bool = True,
    ) -> list[dict[str, Any]]:
        """Persist provider search output and link its references to it.

        *gathered* as in :meth:`register_references`: ``False`` where the
        run re-reads a search an earlier run made.

        The ledger is a read-only projection for audit and Canvas display. It
        never fetches a source and never determines whether information may be
        used in an answer.
        """

        from inqtrix.evidence import (
            attach_web_search_lineage,
            merge_web_search_ledgers,
        )

        with self._evidence_lock:
            merged = merge_web_search_ledgers(
                [self.web_search_ledger, ledger]
            )
            changed = merged != self.web_search_ledger
            self.web_search_ledger = merged
        if changed:
            await self._persist_evidence_artifact()
        if not references:
            return []
        # The run's ledger also holds searches of other origin, a child's
        # among them: the search handing these references in speaks for them.
        registering = ledger.get("searches") if isinstance(ledger, dict) else None
        projected = attach_web_search_lineage(
            [dict(reference) for reference in references],
            self.web_search_ledger,
            registering=tuple(registering) if isinstance(registering, dict) else (),
        )
        return await self.register_references(projected, gathered=gathered)

    async def register_instant_web_search(self, output: Any) -> list[dict[str, Any]]:
        """Register one ``web.search.instant`` result without re-fetching it."""

        from inqtrix.agents.evidence import shorten_grounded_support
        from inqtrix.evidence import build_instant_web_search_ledger

        query_id = str(output.query_id)
        query = str(output.query)
        provider_answer = str(output.answer or "")
        sources = [
            (
                source.model_dump(mode="json")
                if hasattr(source, "model_dump")
                else dict(source)
            )
            for source in list(getattr(output, "sources", []) or [])
        ]
        ledger = build_instant_web_search_ledger(
            run_id=self.run_id,
            query_id=query_id,
            query=query,
            provider=str(output.provider),
            answer=provider_answer,
            sources=sources,
            parameters=dict(output.parameters or {}),
            started_at=str(output.started_at or ""),
            finished_at=str(output.finished_at or ""),
            duration_ms=int(getattr(output, "duration_ms", 0) or 0),
            prompt_tokens=int(output.prompt_tokens or 0),
            completion_tokens=int(output.completion_tokens or 0),
        )
        # The references carry no text of their own: the ledger built above
        # decides what the search said where it cites each source.
        references = [
            {
                "url": str(source.get("url") or ""),
                "title": str(source.get("title") or "") or None,
                "provider_snippet": (
                    str(source.get("snippet") or "") or None
                ),
                "source_rank": int(source.get("rank") or index),
                "origin": str(source.get("origin") or "provider"),
            }
            for index, source in enumerate(sources, start=1)
            if source.get("url")
        ]
        if not references and provider_answer.strip():
            # Azure may return one coherent grounded answer without exposing
            # individual URL rows. Preserve that search result as a citable
            # ledger pointer instead of making the evidence disappear. The
            # full, unmodified answer remains in ``web_search_ledger``; this
            # bounded field is only the compact synthesis projection.
            support = shorten_grounded_support(provider_answer)
            identity = hashlib.sha1(
                f"web-search:{self.run_id}:{query_id}".encode("utf-8")
            ).hexdigest()[:16]
            references = [
                {
                    "reference_id": f"ref_{identity}",
                    "query_id": query_id,
                    "query_ids": [query_id],
                    "source_run_id": self.run_id,
                    "source_run_ids": [self.run_id],
                    "title": query.strip() or "Web search result",
                    "grounded_support": support,
                    "evidence_kind": "provider_search_answer",
                    "provider": str(output.provider),
                }
            ]
        return await self.register_web_search_ledger(ledger, references)

    def _ensure_reference_label(
        self, ref_id: str, ref: dict[str, Any]
    ) -> bool:
        """Assign one stable K/W label inside the locked kernel ledger."""
        import re

        label = str(ref.get("label") or "")
        owners = {
            str(item.get("label") or ""): existing_id
            for existing_id, item in self.evidence_refs.items()
        }
        if re.fullmatch(r"[KW][1-9][0-9]*", label) and owners.get(
            label, ref_id
        ) == ref_id:
            return False
        prefix = "K" if ref.get("document_id") is not None else "W"
        numbers = [
            int(match.group(1))
            for known in owners
            if (match := re.fullmatch(fr"{prefix}([1-9][0-9]*)", known))
        ]
        next_number = max(numbers, default=0) + 1
        ref["label"] = f"{prefix}{next_number}"
        if label:
            # Collision renumber (typically a child-ledger merge): never
            # silent — a copied child citation like [W3] now means the
            # NEW label here (the child tool output surfaces the mapping).
            log.info(
                "Evidence label reassigned after a kernel ledger collision: run_id=%s "
                "reference_id=%s existing_labels=%d",
                self.run_id,
                ref_id,
                len(owners),
            )
        return ref["label"] != label

    def resolve_reference_ids(
        self, reference_ids: list[str]
    ) -> list[dict[str, Any]]:
        """Resolve model-selected ids against trusted evidence only."""
        with self._evidence_lock:
            unknown = [
                item for item in reference_ids if item not in self.evidence_refs
            ]
            if unknown:
                raise ValueError(
                    "Unknown reference_id(s): " + ", ".join(unknown)
                )
            return [dict(self.evidence_refs[item]) for item in reference_ids]

    @property
    def narrowed(self) -> bool:
        """Whether another editor continues the run, so the segment reads only what both may read.

        An owner whose visibility could not be resolved counts too: the private
        stores then stay off rather than open.
        """
        return self.owner_visible_to is not SAME_AS_ACTOR

    @property
    def context_archive_prefix(self) -> str:
        """The run-local archive catalogue identity."""
        from inqtrix.harness.contracts.sources import archive_prefix

        return archive_prefix(self.run_id)

    async def append_context_archive(self, section_title: str, text: str) -> str:
        """Store one logical source; its first reference supports continuation."""
        ids = await self.append_context_archive_chunked(section_title, text)
        if not ids:
            raise ValueError("Empty captured text has no archive source.")
        return ids[0]

    async def append_private_context_archive(
        self, title: str, text: str, encoded: list[Mapping[str, Any]], representation: str
    ) -> str:
        from inqtrix.agents.kernel.transcript_archive import transcript_descriptor

        await self.source_service.assert_scope(self.execution)
        descriptor = transcript_descriptor(self, encoded, text, representation)
        records = await self.control.put_context_archive(
            run_id=self.run_id, title=title, text=text, transcript=descriptor,
        )
        if not records:
            raise ValueError("Private archive returned no source.")
        return records[0].artifact_id

    async def append_context_archive_chunked(
        self, section_title: str, text: str
    ) -> list[str]:
        """Commit unchanged text parts atomically through the existing store.

        Part ids remain useful for direct reads. Each part also identifies its
        complete source, version and original position; no Markdown repair is
        written back into the captured data. Identical writes are idempotent.
        """
        if text == "":
            return []
        records = await self.control.put_context_archive(
            run_id=self.run_id, title=section_title, text=text,
        )
        return [record.artifact_id for record in records]

    def remember_source_receipt(self, receipt: dict[str, Any]) -> None:
        from inqtrix.harness.contracts.sources import merge_source_receipts

        if receipt:
            with self._source_receipt_lock:
                self._source_receipt = merge_source_receipts([self._source_receipt, receipt])

    def source_receipt(self) -> dict[str, Any]:
        from copy import deepcopy

        with self._source_receipt_lock:
            return deepcopy(self._source_receipt)

    def hydrate_source_receipts(self, state: Any) -> None:
        from inqtrix.harness.contracts.sources import SOURCE_RECEIPT

        values = dict(getattr(state, "values", {}) or {})
        self.remember_source_receipt(values.get(SOURCE_RECEIPT) or {})
        receipt_tools = self.trusted_tools.get(TrustedArtifact.SOURCE_RECEIPT, frozenset())
        for message in values.get("messages") or []:
            if getattr(message, "type", "") != "tool" or getattr(message, "name", "") not in receipt_tools:
                continue
            artifact = getattr(message, "artifact", None)
            if isinstance(artifact, dict):
                self.remember_source_receipt(artifact.get(SOURCE_RECEIPT) or {})

    async def acheck_source_authority(self) -> None:
        """Revalidate transferred originals without changing budget timing."""
        receipt = self.source_receipt()
        if receipt:
            from inqtrix.harness.contracts.errors import AuthorizationRevoked, OperationError

            if self.source_service is None:
                raise AuthorizationRevoked("Conversation source authorization is unavailable.")
            # The service reads the segment's values from the host its context carries.
            try:
                await self.source_service.validate_receipt(self.execution, receipt)
            except OperationError as exc:
                raise AuthorizationRevoked("Previously read conversation sources are no longer authorized.") from exc

    def check_abort(self) -> None:
        """:meth:`acheck_abort` from the transition lane (the review pass)."""
        run_coro(self.acheck_abort())

    async def acheck_abort(self) -> None:
        """Stop the loop at the model-call boundary (cancel or source authority).

        Mirrors the research graph's node-boundary check
        (``state.raise_if_cancelled``): a model call in flight ends
        through the provider cancel probe, this check stops the next turn.

        Raises:
            AgentCancelled: The cancel event is set.
            AuthorizationRevoked: A source the run read is no longer authorized.
        """
        from inqtrix.harness.contracts.errors import AgentCancelled

        if self.cancel_token is not None and self.cancel_token.is_set():
            raise AgentCancelled("Run cancelled.")
        await self.acheck_source_authority()


def collaboration_document_read(deps: Any, document_id: Any) -> bool:
    """Whether the run's last read of *document_id* found it in collaboration mode.

    THE shared reading of "this proposal targets a document in collaboration
    mode": such a document accepts no agent proposal. The patch gate's
    ``when`` predicate keeps the approval card away from exactly these calls,
    and the kernel's preparation of ``propose_editor_patch`` refuses them without calling the
    operation — one authority per call, as for the child tools'
    :func:`~inqtrix.harness.runtime.middleware.child_batch.last_turn_child_calls`. No path
    turns a collaboration document back into a Markdown one, so a recorded
    collaboration mode stays true. Everything else is not known to be such a
    proposal: an unread document, a read without a recorded mode, and an
    argument that is no document id.
    """
    return isinstance(document_id, str) and bool(document_id) and document_id in collaboration_documents(deps)


def collaboration_documents(deps: Any) -> frozenset[str]:
    """The editor documents the run last read in collaboration mode: one reading for the tool and its gate."""
    modes = getattr(deps, "editor_read_modes", None) or {}
    return frozenset(document_id for document_id, mode in modes.items() if mode == "collaboration")


def named_tools(text: str, deps: KernelDeps) -> str:
    """*text* with each ``{tool:<operation id>}`` named as the catalog of the segment *deps* declares the tool.

    Only the server's own sentences are rendered, never a user's or a source's text.

    Raises:
        ValueError: *text* names an operation the catalog declares no model tool for.
    """
    return render_tool_names(text, deps.tool_names)


def run_coro(coro: Any) -> Any:
    """Await one coroutine on the process loop from the transition lane (the review pass)."""
    return aio.call_from_thread(coro)


async def acall_operation(
    deps: KernelDeps,
    operation_id: str,
    payload: Mapping[str, Any] | BaseModel,
    *,
    purpose: str,
) -> Any:
    """Run one operation the host calls on its own for the segment *deps* runs; return its output.

    The call names its *purpose*, such as the collection listing of an approval card,
    also when it happens inside a model tool call: it is the host's call, never the
    model's. A model's call reaches its operation through the tool's binding, which
    carries the tool call's id. The digest of the call reads the payload in its JSON
    form.

    A host call is a step of its own in the trace: it runs in a span named after the
    operation, with the operation and the purpose on it, so the call path marks that
    span and leaves the span of the run, or of the tool it happens inside, as it was.

    Any other exception of the operation's handler passes through unchanged.

    Raises:
        ValueError: *purpose* is empty; a call without one would pass for a call nobody made.
        OperationError: The call path or the operation refused or failed the call.
        AuthorizationRevoked: The actor or the run lost its authority.
    """
    if not purpose:
        raise ValueError(f"A call of {operation_id} the host makes on its own names its purpose.")
    registry = deps.plugin_registry
    ctx = deps.execution
    invocation = harness.invocation_for(registry, operation_id, payload, run_id=ctx.run_id, purpose=purpose)
    # The segment's context carries its host, before and after the model loop as inside it, and its publisher.
    with _host_call_span(operation_id, purpose):
        return (
            await harness.dispatch(registry, operation_id, payload, invocation, ctx, progress=harness.call_progress(ctx))
        ).output


def _host_call_span(operation_id: str, purpose: str) -> AbstractContextManager[Any]:
    """The span of a call the host makes on its own.

    The span carries the call's failure code from the call path; the caller decides
    what a failure means, so the span records no exception itself.
    """
    from inqtrix.observability.otel import operation_span

    return operation_span(
        operation_id,
        {INQTRIX_TOOL_CAPABILITY: operation_id, INQTRIX_OPERATION_PURPOSE: purpose},
        record_exceptions=False,
    )
