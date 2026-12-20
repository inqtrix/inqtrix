"""The operations the kernel brings itself: they register before every plugin and run through ``dispatch``.

``agent.delegate`` starts independent children of the
run at once and answers once all of them are terminal; while any of them still runs, its call is deferred
and the run parks. ``evidence.read`` reads what the runs a selection of evidence comes from retained, and
writes nothing. ``interaction.ask_user`` asks the run's user one clarification round and is deferred until
it is answered. ``research.report.read`` reads a finished research report over the segment's reports
port. What a host still checks before the call and still builds from its output, it does through its
own tool host.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field, JsonValue, create_model

from inqtrix.harness.contracts.budget import BudgetPurpose
from inqtrix.harness.contracts.errors import ErrorCode, OperationError
from inqtrix.harness.contracts.events import CLARIFICATION_REQUESTED_EVENT
from inqtrix.harness.contracts.evidence import EVIDENCE_READ_WINDOW_CHARS, RetainedEvidence, SourceKind
from inqtrix.harness.contracts.operations import (
    ApprovalRule,
    Effect,
    ExecutionKind,
    GateMode,
    GateState,
    HandlerContext,
    IconKey,
    InterruptKind,
    InvocationStatus,
    ModelToolSpec,
    OperationResult,
    OperationSpec,
    Presentation,
    PreviewContext,
    TargetKind,
    ToolCallView,
    TrustedArtifact,
)
from inqtrix.harness.contracts.plugins import BUILTIN_PLUGIN_ID, PLUGIN_CONTRACT_VERSION, PluginManifest
from inqtrix.harness.contracts.ports import CLARIFICATION_INTERRUPT, ClarificationRecord
from inqtrix.harness.contracts.workflows import CHILD_RUNS_UNAVAILABLE, ChildRequest
from inqtrix.harness.core_guards import CORE_GUARDS
from inqtrix.harness.preview import intent_preview

log = logging.getLogger(__name__)

PLUGIN_ID = BUILTIN_PLUGIN_ID
VERSION = "1.0.0"
"""The version of the kernel's own operations, published for information."""

DELEGATE_DESCRIPTION = """Start subtasks within the tier limit and wait for all of them.

        Each element: {"objective": <complete assignment>, "mode":
        "research" | "knowledge"}. research: a multi-step
        web research. knowledge: ONE question to the project knowledge that
        stands on its own, answered from the collections of this run with
        cited passages. A research assignment may add "recency": a
        preference for sources from the past day | week | month | year, as
        in {tool:web.research}. Use this tool instead of several single
        subtask calls in one turn — the single tools remain right for ONE
        subtask. Per assignment you receive a compact summary (max. 300
        words) with sources and the child run id; the children run
        concurrently. Children draw a share of this run's budget.

        Args:
            assignments: independent tasks with objective and
                mode, a research assignment optionally with recency.

        Returns:
            One result block per assignment, in assignment order."""
"""What the model reads of the batch tool, word for word as before the tool was generated."""

DelegateArgs = create_model("delegate_batch", assignments=(list[dict[str, str | None]], ...))
"""The arguments the model sends: each assignment as the model words it."""


def batch_assignment_mode(assignment: object) -> str:
    """The mode one assignment of a batch names, as the batch tool reads it.

    One reading for the tool, for the gate that decides whether to ask first and for the
    approval card: a gate that read the mode differently from the tool would let an
    assignment past the question it owes.
    """
    if not isinstance(assignment, Mapping):
        return ""
    return str(assignment.get("mode") or "").strip()


def batch_reaches_knowledge(args: object) -> bool:
    """Whether the arguments of a batch call carry a knowledge assignment."""
    assignments = args.get("assignments") if isinstance(args, Mapping) else None
    return isinstance(assignments, list) and any(
        batch_assignment_mode(assignment) == "knowledge" for assignment in assignments
    )


def _batch_consented(call: ToolCallView, state: GateState) -> bool:
    """Whether the user already consented to this batch of subtasks.

    A grant of the batch for the run says the run may delegate; it does not say the run may
    search a boundary the user never picked. A knowledge assignment searches the run's whole
    boundary. Unless the user picked that boundary, it is the broad internal search the
    balanced mode asks about first: such a batch asks again unless the user granted the
    knowledge search for the run, as a grant of any reading tool does.

    Only the run's own scope counts. A batch takes no collections of its own, so nothing in the
    call's arguments can narrow the search and nothing there may silence the question.
    """
    if call.name not in state.granted_tools:
        return False
    if not batch_reaches_knowledge(call.args):
        return True
    return state.knowledge_scope_picked or state.knowledge_search_granted

DELEGATE_GUIDANCE = (
    "You work in parallel only on GENUINELY independent strands (different topics, markets or source "
    "situations): then {tool:agent.delegate} within the stated limit, never several subtask "
    "tools in one turn. ONE topic needs ONE search or ONE subtask, not a fan."
)
"""What the kernel's system prompt says of the tool, among the notes of the tools a run has."""

DELEGATE_TOOL = ModelToolSpec(
    name="delegate_batch",
    description=DELEGATE_DESCRIPTION,
    prompt_guidance=DELEGATE_GUIDANCE,
    args_model=DelegateArgs,
    # The reports of its children carry text of the project documents behind the evidence they hand over.
    trusted_artifacts=frozenset({TrustedArtifact.MATERIAL_DEPENDENCIES, TrustedArtifact.EVIDENCE_IDS}),
    skill_restrictable=True,
    blocked_hint="use the existing results",
    interrupts=InterruptKind.CHILDREN,
)
"""The tool has no input of its own: the host admits the assignments and builds the operation's input.

A skill that names the tool allows the batch; each assignment still passes the check of the tool it
stands for (``agents.kernel.projections.children.delegate_input``)."""


class DelegateAssignment(BaseModel):
    """One child the call starts, as the host admitted it.

    Attributes:
        objective: The child's question, in the words of the assignment.
        workflow_id: The workflow the child runs.
        workflow_input: The child workflow's own input.
    """

    model_config = ConfigDict(extra="forbid")

    objective: str = Field(..., min_length=1)
    workflow_id: str = Field(..., min_length=1)
    workflow_input: dict[str, JsonValue] = Field(default_factory=dict)


class DelegateInput(BaseModel):
    """The children of one call, in the order of their assignments."""

    model_config = ConfigDict(extra="forbid")

    assignments: list[DelegateAssignment] = Field(..., min_length=1)


class DelegateSlot(BaseModel):
    """What became of one assignment.

    Attributes:
        workflow_id: The workflow its child runs.
        child_run_id: The child's run id; empty where no child started.
        not_started: Why no child started, in words the model reads; empty where one did.
    """

    workflow_id: str
    child_run_id: str = ""
    not_started: str = ""


class DelegateOutput(BaseModel):
    """One slot per assignment, in assignment order; every child in it is terminal."""

    slots: list[DelegateSlot]


NOT_STARTED_BEFORE_THE_WAIT = (
    "Subtask not scheduled: it could not be started when the batch began. Delegate it again if it is still needed."
)
"""What a slot without a child says once the call runs again: its first pass started none for it."""


def _slot_text(index: int, slot: DelegateSlot) -> str:
    if slot.child_run_id:
        return f"Subtask {index + 1}: child run {slot.child_run_id}."
    return f"Subtask {index + 1}: {slot.not_started}"


async def _delegate(payload: DelegateInput, call: HandlerContext) -> OperationResult:
    # Every child is submitted before the call waits: the children of one call run at the same time,
    # and one deferral covers all of them.
    if call.children is None:
        log.warning("Batch not scheduled: no child runs.")
        raise OperationError(ErrorCode.RESOURCE_UNAVAILABLE, CHILD_RUNS_UNAVAILABLE)
    slots: list[DelegateSlot] = []
    refusals: list[OperationError] = []
    keys = [f"{call.invocation.invocation_id}:{index}" for index in range(len(payload.assignments))]
    earlier = [await call.children.find(key) for key in keys]
    for index, assignment in enumerate(payload.assignments):
        if any(earlier):
            # The call runs again, after its park or on a new attempt: it keeps to the children its first
            # pass started. A child submitted only now would still run when the call may no longer wait.
            slots.append(
                DelegateSlot(workflow_id=assignment.workflow_id, child_run_id=earlier[index])
                if earlier[index]
                else DelegateSlot(workflow_id=assignment.workflow_id, not_started=NOT_STARTED_BEFORE_THE_WAIT)
            )
            continue
        request = ChildRequest(
            batch_size=len(payload.assignments),
            origin_key=keys[index],
            workflow_id=assignment.workflow_id,
            question=assignment.objective,
            workflow_input=assignment.workflow_input,
        )
        try:
            child_run_id = await call.children.submit(request)
        except OperationError as exc:
            # One slot fails visibly; the children already submitted are still awaited and reported.
            log.warning("Batch task not scheduled (ordinal=%d).", index + 1)
            refusals.append(exc)
            slots.append(DelegateSlot(workflow_id=assignment.workflow_id, not_started=exc.message))
            continue
        slots.append(DelegateSlot(workflow_id=assignment.workflow_id, child_run_id=child_run_id))
    if refusals and len(refusals) == len(slots):
        # Every assignment was refused (a full queue or the parent's rules): nothing started, so the call
        # failed, in the words of the refusal.
        raise refusals[0]
    started = [slot.child_run_id for slot in slots if slot.child_run_id]
    if started:
        await call.children.wait(started)
    return OperationResult(
        status=InvocationStatus.COMPLETED,
        output=DelegateOutput(slots=slots),
        model_text="\n".join(_slot_text(index, slot) for index, slot in enumerate(slots)),
    )


AGENT_DELEGATE = OperationSpec(
    operation_id="agent.delegate",
    budget_purpose=BudgetPurpose.PLANNING,
    version=1,
    summary="Start independent child runs together and wait for all of them.",
    input_model=DelegateInput,
    output_model=DelegateOutput,
    effect=Effect.READ,
    idempotent=True,
    execution_kind=ExecutionKind.WORKFLOW,
    approval=ApprovalRule(
        strict=GateMode.GATE,
        balanced=GateMode.GATE_UNLESS_GRANTED,
        autonomous=GateMode.FREE,
        consented=_batch_consented,
    ),
    handler=_delegate,
    presentation=Presentation(
        label_key="agent.tools.delegateBatch",
        renderer_id="gate.fanout",
        gate_hint_key="agent.timeline.gateFanoutHint",
        approval_row="research",
        # Shown for a batch with a knowledge assignment only (``batch_reaches_knowledge``).
        gate_context=frozenset({"knowledge_scope"}),
        # Its children search, the web or the knowledge base.
        phase_hint="research",
    ),
    model_tool=DELEGATE_TOOL,
    source_kind=None,
    counts_source_use=False,
)
"""Idempotent per call: a repeated attempt of one call, under its tool call id, finds the children its first attempt
started under the same origin keys and starts no other; a new call starts children of its own."""


WEB_RESEARCH_DESCRIPTION = """Start a multi-step web research as a subtask.

        Use this tool instead of {tool:web.search.instant} when a question needs
        several searches, source reconciliation and evidenced
        statements. The subtask runs on its own; you receive the finished
        report with sources.

        Args:
            question: The complete research task.
            recency: Optional preference for recent sources: day, week,
                month or year, counted back from today. The subtask asks
                its searches to focus on that period; it is a preference,
                not a filter, so older sources can still appear. Name it
                when the answer depends on the current state of a public
                matter (law, authority guidance, standard, market data).
                Leave it out otherwise: the subtask then judges by the
                question. A period in the past belongs in the question,
                not here.

        Returns:
            Report of the research run with its source list."""
"""What the model reads of the research child, word for word as before the tool was generated."""

WEB_RESEARCH_GUIDANCE = (
    "Use {tool:web.research} for a single multi-step web research. A question about exact current "
    "values across several regions, variants or deployment types is multi-step as soon as discovery, "
    "comparison and completeness check need separate search steps. Use the existing research subtask "
    "for that instead of building a chain of single instant searches."
)
"""What the kernel's system prompt says of the tool, among the notes of the tools a run has."""

WEB_RESEARCH_TOOL = ModelToolSpec(
    name="run_web_research",
    trusted_artifacts=frozenset({TrustedArtifact.EVIDENCE_IDS}),
    description=WEB_RESEARCH_DESCRIPTION,
    prompt_guidance=WEB_RESEARCH_GUIDANCE,
    args_model=create_model("run_web_research", question=(str, ...), recency=(str | None, None)),
    skill_restrictable=True,
    blocked_hint="use the existing results",
    interrupts=InterruptKind.CHILDREN,
)
"""The host checks the window and adds the server's report profile; the model names the task and a window."""


class WebResearchInput(BaseModel):
    """One research child as the host admitted it.

    Attributes:
        question: The complete research task.
        workflow_input: What the child run starts with: the server's report profile and the window of recent
            sources, if the call named one.
    """

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1)
    workflow_input: dict[str, JsonValue] = Field(default_factory=dict)


class WebResearchOutput(BaseModel):
    """The research child of the call."""

    child_run_id: str


async def _web_research(payload: WebResearchInput, call: HandlerContext) -> OperationResult:
    # The child carries the call's id as its origin key: a call that runs again after a resume
    # finds the child its first attempt started.
    if call.children is None:
        log.warning("Research child not scheduled: no child runs.")
        raise OperationError(ErrorCode.RESOURCE_UNAVAILABLE, CHILD_RUNS_UNAVAILABLE)
    request = ChildRequest(
        origin_key=call.invocation.invocation_id,
        workflow_id="research",
        question=payload.question,
        workflow_input=payload.workflow_input,
    )
    try:
        child_run_id = await call.children.submit(request)
    except OperationError:
        # A refusal of the queue fails the call: the count, the event and the span read the
        # status, and the model reads the queue's own words.
        log.warning("Research child not scheduled.")
        raise
    await call.children.wait([child_run_id])
    output = WebResearchOutput(child_run_id=child_run_id)
    return OperationResult(
        status=InvocationStatus.COMPLETED,
        output=output,
        model_text=f"Research child run {output.child_run_id}.",
    )


WEB_RESEARCH = OperationSpec(
    operation_id="web.research",
    budget_purpose=BudgetPurpose.SEARCH,
    version=1,
    summary="Start one multi-step web research as a child run and wait for its report.",
    input_model=WebResearchInput,
    output_model=WebResearchOutput,
    effect=Effect.READ,
    idempotent=True,
    execution_kind=ExecutionKind.WORKFLOW,
    approval=ApprovalRule(
        strict=GateMode.GATE,
        balanced=GateMode.GATE_UNLESS_GRANTED,
        autonomous=GateMode.FREE,
    ),
    handler=_web_research,
    presentation=Presentation(
        label_key="agent.tools.webResearch",
        icon_key=IconKey.WEB,
        gate_title_key="agent.timeline.gateWebResearchTitle",
        gate_hint_key="agent.timeline.gateWebResearchHint",
        approval_row="research",
        gate_context=frozenset({"recency"}),
        phase_hint="research",
    ),
    model_tool=WEB_RESEARCH_TOOL,
    source_kind=SourceKind.WEB,
)
"""Idempotent per call: a repeated attempt of one call, under its tool call id, finds the child its first attempt
started under the same origin key; a new call starts a child of its own. It reads
through the segment's child-run port only, so it is there on every server, with or without a search provider."""


EVIDENCE_STORE_UNAVAILABLE = "The stored evidence of other runs is not readable on this server. Name the gap."
"""What a read answers whose selection comes from other runs where the host wires no evidence store."""

READ_EVIDENCE_DESCRIPTION = """Read existing evidence without running a new search.

        Without arguments: an index of the known reference and search ids.
        With exactly one reference_id or query_id: the existing excerpts,
        search answers and source mapping. A large selection is delivered
        in reading windows; the answer names the exact continuation. Use
        this before any follow-up research when a condition, statement or
        source mapping in the report is unclear. Provider context is no
        original page text. Missing provenance stays visible.

        Args:
            reference_id: A registered piece of evidence, alternatively to query_id.
            query_id: A known search answer, alternatively to reference_id.
            offset: Character position from the last continuation note; 0 first.
            content_hash: Fingerprint from the same answer, for continuations.""" + (
    f"\nEach call delivers at most {EVIDENCE_READ_WINDOW_CHARS} characters of evidence material. "
    "The answer says whether further parts follow."
)
"""What the model reads of the evidence tool, word for word as before the tool was generated."""

ReadEvidenceArgs = create_model(
    "read_evidence",
    reference_id=(str, ""),
    query_id=(str, ""),
    offset=(int, 0),
    content_hash=(str, ""),
)
"""The arguments the model sends: one selection and, for a continuation, where it goes on."""

READ_EVIDENCE_GUIDANCE = (
    "Read existing evidence with {tool:evidence.read} before you suspect missing evidence."
)
"""What the kernel's system prompt says of the tool, among the notes of the tools a run has."""

READ_EVIDENCE_TOOL = ModelToolSpec(
    name="read_evidence",
    description=READ_EVIDENCE_DESCRIPTION,
    prompt_guidance=READ_EVIDENCE_GUIDANCE,
    args_model=ReadEvidenceArgs,
    # It reads only what the run and its origins already gathered: a skill's tool list must not
    # close the way back to the run's own evidence.
    skill_exempt=True,
)
"""The host resolves the selection against the run's own evidence and names the runs it comes from."""


class EvidenceReadInput(BaseModel):
    """One read of the evidence the run holds, as the host resolved it.

    Attributes:
        reference_id: The piece of evidence to read; empty for a search answer or the index.
        query_id: The search answer to read; empty for a piece of evidence or the index.
        offset: Where the reading window starts; ``0`` for the first one.
        content_hash: The fingerprint a continuation names.
        origin_run_ids: The other runs the selection's evidence comes from, whose retained evidence the read loads.
    """

    model_config = ConfigDict(extra="forbid")

    reference_id: str = ""
    query_id: str = ""
    offset: int = 0
    content_hash: str = ""
    origin_run_ids: list[str] = Field(default_factory=list)


class EvidenceReadOutput(BaseModel):
    """What one read brought back: the selection it names and what its origins retained.

    Attributes:
        reference_id: The piece of evidence the read names; empty for a search answer or the index.
        query_id: The search answer the read names; empty for a piece of evidence or the index.
        offset: Where the reading window starts.
        content_hash: The fingerprint a continuation names.
        ledgers: The search ledger of each readable origin, by run id.
        unavailable: The origins that are no longer readable or have no completed result, in the order named.
    """

    reference_id: str = ""
    query_id: str = ""
    offset: int = 0
    content_hash: str = ""
    ledgers: dict[str, dict[str, JsonValue]] = Field(default_factory=dict)
    unavailable: list[str] = Field(default_factory=list)


async def _read_evidence(payload: EvidenceReadInput, call: HandlerContext) -> OperationResult:
    # A selection of the run's own evidence needs no store: only what other runs retained is read here.
    retained = RetainedEvidence()
    if payload.origin_run_ids:
        if call.ctx.evidence is None:
            raise OperationError(ErrorCode.RESOURCE_UNAVAILABLE, EVIDENCE_STORE_UNAVAILABLE)
        retained = await call.ctx.evidence.read_view(call.ctx, run_ids=tuple(payload.origin_run_ids))
    output = EvidenceReadOutput(
        reference_id=payload.reference_id,
        query_id=payload.query_id,
        offset=payload.offset,
        content_hash=payload.content_hash,
        ledgers={run_id: dict(ledger) for run_id, ledger in retained.ledgers.items()},
        unavailable=list(retained.unavailable),
    )
    return OperationResult(
        status=InvocationStatus.COMPLETED,
        output=output,
        model_text=(
            f"Retained evidence of {len(output.ledgers)} other run(s) read; "
            f"{len(output.unavailable)} no longer readable."
        ),
    )


def _evidence_preview(args: Mapping[str, object], context: PreviewContext) -> str:
    """Name a registered selection by the title the run knows, without fetching or checking its content."""
    reference_id = args.get("reference_id")
    query_id = args.get("query_id")
    reference_id = reference_id.strip() if isinstance(reference_id, str) else ""
    query_id = query_id.strip() if isinstance(query_id, str) else ""
    title = ""
    if reference_id and not query_id:
        title = context.title_of(reference_id)
    elif query_id and not reference_id:
        title = context.title_of(query_id)
    return intent_preview({"title": title}) if title.strip() else intent_preview(args)


EVIDENCE_READ = OperationSpec(
    operation_id="evidence.read",
    budget_purpose=BudgetPurpose.EXTRACTION,
    version=1,
    summary="Read the evidence the run holds, one window at a time, without a new search.",
    input_model=EvidenceReadInput,
    output_model=EvidenceReadOutput,
    effect=Effect.READ,
    idempotent=True,
    execution_kind=ExecutionKind.INLINE,
    approval=ApprovalRule(strict=GateMode.FREE, balanced=GateMode.FREE, autonomous=GateMode.FREE),
    handler=_read_evidence,
    presentation=Presentation(
        label_key="agent.tools.readEvidence", group_key="evidence", preview=_evidence_preview, phase_hint="read_evidence"
    ),
    model_tool=READ_EVIDENCE_TOOL,
    source_kind=None,
    counts_source_use=False,
)
"""Free in every mode: it reads what the run and its origins already gathered and searches nothing."""


INTERACTION_UNAVAILABLE = "Questions to the user are not set up on this server. Name the gap."
"""What a question answers where the host wires no interaction port."""

ASK_USER_DESCRIPTION = """Ask the user EXACTLY ONE materially blocking clarifying question.

        Use only when the answer changes the result substantially and
        cannot be derived from the assignment or the conversation. Give
        2-4 likely answer options (the user can always answer freely) and
        name in default_assumption the assumption you would continue
        with without an answer.

        Args:
            question: The one clarifying question to the user.
            options: 2-4 short, likely answer options.
            default_assumption: Best assumption if no answer comes.

        Returns:
            The user's answer as question/answer text."""
"""What the model reads of the question tool, word for word as before the tool was generated."""

AskUserArgs = create_model(
    "ask_user",
    question=(str, ...),
    options=(list[str], ...),
    default_assumption=(str, ""),
)
"""The arguments the model sends: the question, its likely answers and the assumption without an answer."""

ASK_USER_TOOL = ModelToolSpec(
    name="ask_user",
    description=ASK_USER_DESCRIPTION,
    args_model=AskUserArgs,
    blocked_hint="make a visibly named assumption",
    skill_exempt=True,
    interrupts=InterruptKind.INPUT,
)
"""The host builds the round, cleaned and checked as reader text, before the call asks it."""


class AskUserInput(BaseModel):
    """One clarification round, as the host built it: cleaned, checked as reader text, with its deterministic id.

    Attributes:
        clarification_id: The round's deterministic id, which a call that runs again finds.
        question: The round's joined prompt text.
        options: The legacy options of a single-question round.
        questions: The round's questions, each with its prompt, options and deterministic ids.
        default_assumption: The assumption the run continues with where no answer comes.
    """

    model_config = ConfigDict(extra="forbid")

    clarification_id: str = Field(..., min_length=1)
    question: str
    options: list[dict[str, JsonValue]] = Field(default_factory=list)
    questions: list[dict[str, JsonValue]] = Field(..., min_length=1)
    default_assumption: str = ""


class AskUserOutput(BaseModel):
    """An asked round once it is no longer pending: the questions as asked and the answer given.

    Attributes:
        clarification_id: The round's deterministic id.
        status: Where the round stands, ``answered`` once the user answered.
        question: The round's joined prompt text.
        options: The legacy options of a single-question round.
        questions: The round's questions as asked.
        answers: The structured answers by question id.
        answer: The whole-round free-text answer.
        option_id: The picked legacy option.
        default_assumption: The assumption the run continues with where no answer came.
    """

    clarification_id: str
    status: str
    question: str = ""
    options: list[dict[str, JsonValue]] = Field(default_factory=list)
    questions: list[dict[str, JsonValue]] = Field(default_factory=list)
    answers: dict[str, JsonValue] = Field(default_factory=dict)
    answer: str = ""
    option_id: str = ""
    default_assumption: str = ""


def _round_output(record: ClarificationRecord) -> AskUserOutput:
    return AskUserOutput(
        clarification_id=record.clarification_id,
        status=record.status,
        question=record.question,
        options=[dict(option) for option in record.options],
        questions=[dict(question) for question in record.questions],
        answers=dict(record.answers),
        answer=record.answer,
        option_id=record.option_id,
        default_assumption=record.default_assumption,
    )


async def _ask_user(payload: AskUserInput, call: HandlerContext) -> OperationResult:
    # The call runs again after the run woke: the deterministic id finds the round it asked.
    port = call.ctx.interaction
    if port is None:
        raise OperationError(ErrorCode.RESOURCE_UNAVAILABLE, INTERACTION_UNAVAILABLE)
    clarification_id = payload.clarification_id
    rounds = await port.question_rounds()
    record = next((row for row in rounds if row.clarification_id == clarification_id), None)
    if record is None:
        limit = call.ctx.policy.clarification_rounds if call.ctx.policy else None
        if limit is not None and len(rounds) >= limit:
            raise OperationError(
                ErrorCode.POLICY_DENIED,
                "The clarification limit for this assignment has been reached. "
                "Use the answers already given and state any remaining uncertainty.",
            )
        # The round is its own write: the events before it are in the log first.
        await call.ctx.events.flush()
        record = await port.ensure_clarification(
            ClarificationRecord(
                clarification_id=clarification_id,
                run_id=call.ctx.run_id,
                question=payload.question,
                options=tuple(dict(option) for option in payload.options),
                questions=tuple(dict(question) for question in payload.questions),
                default_assumption=payload.default_assumption,
            )
        )
        call.ctx.events.emit(
            CLARIFICATION_REQUESTED_EVENT,
            {
                "clarification_id": record.clarification_id,
                "question": record.question,
                "options": [dict(option) for option in record.options],
                "question_count": len(record.questions),
            },
        )
    if record.status == "pending":
        return OperationResult(
            status=InvocationStatus.DEFERRED,
            output=None,
            model_text="",
            interrupt_payload={"kind": CLARIFICATION_INTERRUPT, "id": clarification_id},
        )
    return OperationResult(
        status=InvocationStatus.COMPLETED,
        output=_round_output(record),
        model_text=f"Clarification round {clarification_id}: {record.status}.",
    )


INTERACTION_ASK_USER = OperationSpec(
    operation_id="interaction.ask_user",
    budget_purpose=BudgetPurpose.AGENT_TURN,
    version=1,
    summary="Ask the run's user one clarification round and wait for the answer.",
    input_model=AskUserInput,
    output_model=AskUserOutput,
    effect=Effect.READ,
    idempotent=True,
    execution_kind=ExecutionKind.INLINE,
    approval=ApprovalRule(strict=GateMode.FREE, balanced=GateMode.FREE, autonomous=GateMode.FREE),
    handler=_ask_user,
    presentation=Presentation(label_key="agent.tools.askUser", timeline="hidden"),
    model_tool=ASK_USER_TOOL,
    source_kind=None,
    counts_source_use=False,
)
"""Idempotent per call: a repeated attempt of one call finds the round its first attempt asked under the same id."""


READ_RESEARCH_REPORT_DESCRIPTION = """Read an attached research report from the Research Desk.

        Use this tool for every report named in the section "Attached
        research reports" of the assignment — the text is NOT in the
        message, you must fetch it.

        The report's sources are taken over into the evidence of this run
        and receive their own [W#]/[K#] labels; the labels in the returned
        text are already translated to them. So cite exactly the labels
        you read here and attach the matching ``reference_id`` values to
        ``{tool:canvas.write}``.

        Args:
            report_id: The run id from the assignment's report list.

        Returns:
            Title, state and the complete report text with translated
            evidence labels plus the associated evidence ids."""
"""What the model reads of the report tool, word for word as before the tool was generated."""

REPORTS_UNAVAILABLE = "Research reports are not readable on this server. Name the gap."
"""The failure of a report read where the host wires no reports port."""


class ResearchReportReadInput(BaseModel):
    """One read of an attached research report by its run id."""

    report_id: str


class ResearchReportReadOutput(BaseModel):
    """A finished report: its id, its question, its text and the evidence it cites."""

    report_id: str
    question: str
    question_clipped: bool
    answer: str
    references: list[dict[str, JsonValue]]
    web_search_ledger: dict[str, JsonValue] | None = None


READ_RESEARCH_REPORT_TOOL = ModelToolSpec(
    name="read_research_report",
    trusted_artifacts=frozenset({TrustedArtifact.EVIDENCE_IDS}),
    description=READ_RESEARCH_REPORT_DESCRIPTION,
    args_model=ResearchReportReadInput,
)


async def _read_report(payload: ResearchReportReadInput, call: HandlerContext) -> OperationResult:
    reports = call.ctx.reports
    if reports is None:
        raise OperationError(ErrorCode.RESOURCE_UNAVAILABLE, REPORTS_UNAVAILABLE)
    report = await reports.read(payload.report_id)
    if report.status != "completed":
        raise OperationError.domain(
            "research.report_unfinished",
            f"Report {payload.report_id} is not finished yet (status: {report.status or 'unknown'}) and has no text.",
        )
    answer = report.answer.strip()
    if not answer:
        raise OperationError.domain("research.report_empty", f"Report {payload.report_id} contains no text.")
    return OperationResult(
        status=InvocationStatus.COMPLETED,
        output=ResearchReportReadOutput(
            report_id=payload.report_id,
            question=report.question,
            question_clipped=report.question_clipped,
            answer=answer,
            references=[dict(ref) for ref in report.references],
            web_search_ledger=dict(report.web_search_ledger) if report.web_search_ledger is not None else None,
        ),
        model_text=f"Research report {payload.report_id} read: {len(report.references)} sources.",
    )


def _report_preview(args: Mapping[str, object], context: PreviewContext) -> str:
    """Name an attached research report by its title, never by its run id."""
    report_id = args.get("report_id")
    return intent_preview({"title": context.title_of(report_id)}) if isinstance(report_id, str) else ""


RESEARCH_REPORT_READ = OperationSpec(
    operation_id="research.report.read",
    budget_purpose=BudgetPurpose.EXTRACTION,
    version=1,
    summary="Read a finished research report the user attached to the run, with the evidence it cites.",
    input_model=ResearchReportReadInput,
    output_model=ResearchReportReadOutput,
    effect=Effect.READ,
    idempotent=True,
    execution_kind=ExecutionKind.INLINE,
    approval=ApprovalRule(strict=GateMode.GATE, balanced=GateMode.FREE, autonomous=GateMode.FREE),
    handler=_read_report,
    presentation=Presentation(
        label_key="agent.tools.readResearchReport", icon_key=IconKey.WEB, preview=_report_preview,
        target_args=(("report_id", TargetKind.REPORT),), phase_hint="read_evidence",
    ),
    model_tool=READ_RESEARCH_REPORT_TOOL,
    source_kind=None,
    counts_source_use=False,
)
"""Reads only; the host checks the attachment before and hands the report's evidence to the run after."""


def builtins_manifest() -> PluginManifest:
    """The kernel's own operations and guards, as one manifest the registry takes before every plugin."""
    return PluginManifest(
        plugin_id=PLUGIN_ID,
        version=VERSION,
        contract_version=PLUGIN_CONTRACT_VERSION,
        namespaces=("agent", "evidence", "interaction", "research", "web"),
        requires=(),
        operations=(AGENT_DELEGATE, EVIDENCE_READ, INTERACTION_ASK_USER, RESEARCH_REPORT_READ, WEB_RESEARCH),
        guards=CORE_GUARDS,
    )
