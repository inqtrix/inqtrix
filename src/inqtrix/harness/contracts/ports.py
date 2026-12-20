"""The host ports of a run segment and the records they carry: standard library only.

A port is bound to one run segment by the host; every call that does I/O is async. The records,
errors and value sets of the agent control store (approvals, stored plans, artifact revisions)
stand here too; the store's protocol is :class:`~inqtrix.harness.contracts.control.AgentControlStore`.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from inqtrix.harness.contracts.budget import (
        BudgetAccount, BudgetExtension, BudgetLimits, BudgetMeter, SegmentLease, UsageReceipt,
    )
    from inqtrix.harness.contracts.context import ExecutionContext
    from inqtrix.harness.contracts.events import EmittedEvent, EventOutcome
    from inqtrix.harness.contracts.evidence import RetainedEvidence
    from inqtrix.harness.contracts.sources import ArchiveCataloguePage, ArchiveWindow
    from inqtrix.harness.contracts.workflows import ChildOutcome, ChildRequest


INPUT_MESSAGE_PREFIX = "agent-input:"


@dataclass(frozen=True)
class InputSource:
    """A session document selected by the author, at the revision they saw."""

    artifact_id: str
    revision: int


@dataclass(frozen=True)
class AgentInput:
    """One message addressed to a session root, with its current delivery receipt."""

    input_id: str
    session_id: str
    target_run_id: str | None
    sequence: int
    client_key: uuid.UUID
    delivery: Literal["next_step", "next_turn"]
    text: str = field(repr=False)
    source_refs: tuple[InputSource, ...]
    state: Literal["pending", "claimed", "consumed", "cancelled"]
    hold_reason: str | None
    followup_run_id: str | None
    created_at: float
    consumed_at: float | None

    @property
    def message_id(self) -> str:
        """Stable reducer identity across attempts and lost acknowledgements."""
        return INPUT_MESSAGE_PREFIX + self.input_id


@dataclass(frozen=True)
class BudgetTransitions:
    """Pure accounting operations supplied to stores by the composition root."""

    human_wait: Callable[[BudgetAccount, bool, float, BudgetExtension | None], BudgetAccount]
    open_child: Callable[[Mapping[str, BudgetAccount], str, str, int], dict[str, BudgetAccount]]
    end_run: Callable[[Mapping[str, BudgetAccount], str, Callable[[str], bool]], dict[str, BudgetAccount]]
    lease_segment: Callable[[BudgetAccount, str, int, float, int | None], BudgetAccount]
    extend_lease: Callable[[BudgetAccount, SegmentLease, Mapping[BudgetMeter, int]], BudgetAccount]
    fold_segment: Callable[[BudgetAccount, SegmentLease, Sequence[UsageReceipt]], BudgetAccount]


class BudgetLedgerPort(Protocol):
    """Storage operations for a segment. Normal admission and settlement are local."""

    async def open_root(self, run_id: str, tier: str, limits: BudgetLimits) -> BudgetAccount: ...

    async def lease_segment(
        self, run_id: str, segment_id: str, attempt: int, *, now: float, remaining_tokens: int | None = None,
    ) -> BudgetAccount: ...

    async def extend_lease(
        self, lease: SegmentLease, required: Mapping[BudgetMeter, int],
    ) -> BudgetAccount: ...

    async def fold_segment(
        self, lease: SegmentLease, receipts: Sequence[UsageReceipt], *, now: float,
    ) -> BudgetAccount: ...

    async def snapshot(self, run_id: str) -> BudgetAccount: ...


class InputInboxPort(Protocol):
    """The host's inbox for the one session root this segment runs."""

    @property
    def settled(self) -> bool:
        """Whether the segment checked the inbox and no claim still needs its checkpoint."""
        ...

    @property
    def claimed(self) -> Sequence[AgentInput]:
        """Rows this attempt must check against the durable graph before closing."""
        ...

    @property
    def user_words(self) -> Sequence[str]:
        """Previously delivered hints in session order, without model or tool text."""
        ...

    async def release_claimed(self, message_ids: frozenset[str]) -> None:
        """Return only hints absent from both checkpoint views."""
        ...

    async def restore(self) -> Sequence[AgentInput]:
        """Load unresolved claims and return the receipts the resumed thread must contain."""
        ...

    async def claim_next_step(self) -> Sequence[AgentInput]:
        """Take the pending hints in order without waking a gate or creating another run."""
        ...

    async def reconcile(self, committed: frozenset[str], projected: frozenset[str]) -> None:
        """Settle saved messages, retain projected ones, release only proven absences."""
        ...

    async def mark_consumed(self, message_ids: frozenset[str]) -> None:
        """Record claimed messages present at the synchronized model boundary."""
        ...


InputAction = Literal["claim", "adopt", "consume", "release"]
"""An atomic transition of a batch of hints, scoped to one current attempt."""


class ArtifactNotFound(KeyError):
    """Raised when an artifact id (or requested revision) is unknown."""


class ArtifactRevisionConflict(Exception):
    """Optimistic-concurrency miss on a user edit (409).

    Attributes:
        current_revision: The revision the row actually holds — returned to
            the client so it can rebase instead of blind-retrying.
    """

    def __init__(self, current_revision: int) -> None:
        super().__init__(f"artifact is at revision {current_revision}")
        self.current_revision = current_revision


class RunAttemptFenced(Exception):
    """A durable write belongs to a superseded run attempt.

    Artifact revision CAS protects the document row; this separate fence
    binds the write to the durable run claim.  It prevents a reclaimed worker
    from advancing the run's artifacts, asking a question or starting a child
    after a newer attempt owns the run, after a stop was requested, or once the
    run no longer runs.
    """

    def __init__(
        self,
        *,
        expected_attempt: int,
        current_attempt: int | None,
        status: str,
    ) -> None:
        self.expected_attempt = expected_attempt
        self.current_attempt = current_attempt
        self.status = status
        super().__init__(
            "run attempt was fenced "
            f"(expected={expected_attempt}, current={current_attempt}, "
            f"status={status})"
        )


def ensure_run_attempt(
    *,
    status: str | None,
    attempt: int | None,
    cancel_requested: bool,
    expected_attempt: int,
    stop_allowed: bool = False,
) -> None:
    """Raise :class:`RunAttemptFenced` unless the run row is running, not stopping and at *expected_attempt*.

    The one decision every durable writer of a run applies to the run row it has locked; a missing
    row is ``status=None``. A stop may preserve work already done: checkpoint writes and the
    interrupted answer use ``stop_allowed``. A newer attempt or a terminal run still fences both.
    """
    stopping = cancel_requested and not stop_allowed
    if status == "running" and not stopping and attempt == expected_attempt:
        return
    raise RunAttemptFenced(
        expected_attempt=expected_attempt,
        current_attempt=attempt,
        status="cancel_requested" if stopping else (status or "missing"),
    )


@dataclass(frozen=True)
class ArtifactRecord:
    """One artifact document of a run (the canvas content's source of truth).

    Attributes:
        artifact_id: Row id (``art_...``).
        run_id: The run that currently anchors the artifact. Every agent
            write re-anchors a session-scoped artifact onto the writing run,
            so its retention follows the LATEST run that wrote it.
        session_id: Agent-desk session for cross-run artifacts (canvas
            documents; the memo of a stored mission run); ``None`` for
            run-local artifacts (answer, evidence bundle, context archive).
        kind: One of the control store's artifact kinds
            (:data:`ARTIFACT_KINDS`).
        title: Display title.
        status: ``writing`` (agent streams, user edits rejected with 409)
            or ``ready``.
        revision: 1-based optimistic-concurrency counter; every content
            write increments it and appends a revision row.
        updated_by: ``agent`` or ``user`` — who wrote the current revision.
        content_markdown: The document body (markdown with ``[K#]``/``[W#]``
            citation labels).
        payload: Kind-specific structured data (e.g. a canvas's
            ``deliverable_kind``, a stored critic report's JSON).
        refs: Evidence references backing the content (citation label ->
            source descriptor).
        created_at/updated_at: Unix seconds.
        lines_added/lines_removed: Line delta of THIS write against the
            previous revision, computed once at the write and
            carried only on the record a write RETURNS — reads always
            yield ``None`` (both stores, deliberately symmetric).
            ``None`` also means "not counted" (size guard, or a write
            path that does not count).
    """

    artifact_id: str
    run_id: str
    kind: str
    session_id: str | None = None
    title: str = ""
    status: str = "ready"
    revision: int = 1
    updated_by: str = "agent"
    content_markdown: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    refs: tuple[dict[str, Any], ...] = ()
    created_at: float = 0.0
    updated_at: float = 0.0
    lines_added: int | None = None
    lines_removed: int | None = None


class ArtifactPort(Protocol):
    """The documents of one run segment; the host binds the run, its session and the write fence.

    A document belongs to the segment's session, or to the run when the run has
    none. A document the segment may not read reads as missing: ``get`` raises
    :class:`ArtifactNotFound`, the session list leaves it out, and an update of
    it is refused the same way.
    """

    async def upsert(
        self,
        *,
        kind: str,
        title: str,
        content_markdown: str,
        payload: Mapping[str, object],
        refs: Sequence[Mapping[str, object]],
        artifact_id: str,
        expected_revision: int | None,
    ) -> ArtifactRecord:
        """Create or revise one document under optimistic concurrency, always under its id.

        Raises:
            ValueError: The call names no document id.
            ArtifactRevisionConflict: The stored revision is not ``expected_revision``;
                ``0`` expects to create.
            ArtifactNotFound: An update names a document the segment may not read.
            RunAttemptFenced: The run is no longer this segment's to write: a newer attempt
                owns it, a stop was requested, or it is no longer running.
        """
        ...

    async def get(self, artifact_id: str, *, require_revision: int | None = None) -> ArtifactRecord:
        """Read the current document, optionally requiring a named revision to exist in its history."""
        ...

    async def list_for_session(self) -> tuple[ArtifactRecord, ...]:
        """The session's documents, oldest first, without their bodies."""
        ...


class EventSinkPort(Protocol):
    """The run's event stream for one segment: events are queued, and a flush writes them."""

    def emit(self, event_type: str, data: Mapping[str, Any]) -> EmittedEvent:
        """Queue one event of the run; the type must be in the event catalog.

        The event is written by a flush: the segment's own timer and size limits, or :meth:`flush`.
        The returned place holds the event's outcome once that flush has run.
        """
        ...

    async def flush(self) -> list[EventOutcome]:
        """Write everything queued so far and give the outcome of each event queued since the last call.

        Raises:
            Exception: The write failed, or an earlier one did and the stream is unusable; nothing
                is repeated.
        """
        ...


class ChildRunPort(Protocol):
    """Starts the children of a run and reports on them; the host implements it.

    ``submit_once`` submits at most one child per run and origin key and returns its run id: a second call with
    the same key finds the first child instead of starting another. A full run queue raises ``OperationError``
    with ``ErrorCode.RESOURCE_UNAVAILABLE``; nothing was submitted then, and a later call may try again.
    ``find`` names the child a key already has and submits nothing: a call that runs again after its park
    reads it to keep to the children its first pass started.
    """

    async def submit_once(self, ctx: ExecutionContext, request: ChildRequest) -> str:
        """Submit the child once and return its run id."""
        ...

    async def find(self, ctx: ExecutionContext, origin_key: str) -> str | None:
        """The run id of the child the run submitted under *origin_key*, or ``None`` where it has none."""
        ...

    async def outcome(self, ctx: ExecutionContext, child_run_id: str) -> ChildOutcome:
        """Where the child stands now."""
        ...


class EvidenceStorePort(Protocol):
    """Reads the evidence runs retained, without a new search; the host implements it.

    For now it reads what other runs retained: the run's own evidence stays with the host that gathered it,
    and what a read brings joins the run there, after the read.
    """

    async def read_view(self, ctx: ExecutionContext, *, run_ids: Sequence[str]) -> RetainedEvidence:
        """What each named run retained, once the reader may see the run and it has a completed result.

        It reads only: a run the reader may not see, or one without a completed result, is named as unavailable.
        """
        ...


@dataclass(frozen=True)
class ArchiveRead:
    """One window of a source in the run's archive and the receipt of the check that let it be read.

    Attributes:
        window: The text with its place in the source and the source's version.
        receipt: What authorized the read, for the run to keep; ``None`` where the host reads
            its own store without the source check.
    """

    window: "ArchiveWindow"
    receipt: Mapping[str, Any] | None = None


class RunArchivePort(Protocol):
    """The archive of the segment's own run: the tool results and transcript parts it retained.

    The host implements it, and it only reads. An unknown or no longer readable source, a
    stale version and a malformed cursor raise; their messages are the model's to read.
    """

    async def catalogue(self, *, cursor: str, limit: int) -> "ArchiveCataloguePage":
        """One page of the run's archived sources, oldest first, bound to one snapshot of the catalogue."""
        ...

    async def read(self, artifact_id: str, *, offset: int | None, content_hash: str, max_chars: int) -> ArchiveRead:
        """One window of an archived source; an explicit later offset names the version it continues."""
        ...


@dataclass(frozen=True)
class ResearchReport:
    """A research run's report as its reader may see it: the run's state, its question and its result.

    Attributes:
        report_id: The run id of the report.
        status: The run's status; only a ``completed`` run has a text.
        question: The run's question, which names the report; empty when the run stored none.
        question_clipped: Whether the stored question was cut.
        answer: The report's text, with the evidence labels of its own run.
        references: The evidence the report cites.
        web_search_ledger: The searches the report's run made, where it kept them.
    """

    report_id: str
    status: str
    question: str = ""
    question_clipped: bool = False
    answer: str = ""
    references: tuple[Mapping[str, Any], ...] = ()
    web_search_ledger: Mapping[str, Any] | None = None


class ResearchReportsPort(Protocol):
    """The research reports the segment's actor may read; the host implements it.

    It reads only. A report the store cannot give the actor raises :class:`~inqtrix.harness.contracts.errors.
    OperationError`; whether the user attached the report to the run is the host's check before the read.
    """

    async def read(self, report_id: str) -> ResearchReport:
        """One report with its state, its text and its evidence."""
        ...


class ClarificationNotFound(KeyError):
    """Raised when a clarification id is unknown for the run (HTTP 404)."""


class ClarificationAlreadyAnswered(Exception):
    """Raised when an answer hits a clarification that is not pending.

    Carries the stored record for the replay-idempotency check (same
    answer -> 200, different answer -> 409).
    """

    def __init__(self, clarification: "ClarificationRecord") -> None:
        super().__init__(
            f"clarification {clarification.clarification_id} already answered"
        )
        self.clarification = clarification


@dataclass(frozen=True)
class ClarificationRecord:
    """One clarification GATE ROUND the run asked its user.

    A round carries 1-3 structured questions; the legacy single-question
    columns stay valid so a whole-round free-text answer through the
    composer keeps working unchanged.

    Attributes:
        clarification_id: Row id (``clr_...``).
        run_id: The asking run.
        question: Joined prompt text of the round (German) — the legacy
            single-text reading and the free-text answer target.
        options: LEGACY single-question options, each ``{"id": ..,
            "label": ..}`` (mirrors ``questions[0]["options"]`` when the
            round has exactly one question, else empty). Kept so older
            readers and the plain ``option_id`` answer path survive.
        questions: Structured round payload, each ``{"id", "prompt",
            "options": [{"id", "label", "description"}], "multi_select"}``
            (sanitized, deterministic ids — see
            :func:`inqtrix.agents.clarification.sanitize_questions`).
            Empty for legacy rounds.
        answers: Structured answers by question id, each
            ``{"option_ids": [..], "text": ".."}``; empty when the round
            was answered with whole-round free text or a legacy option.
        default_assumption: The agent's proposed default assumption,
            shown to the user up front. A round has no expiry and no
            dismiss path: it stays pending until the user answers or the
            run ends.
        status: One of :data:`CLARIFICATION_STATUSES`.
        answer: Whole-round free-text answer (empty when structured
            ``answers`` or a legacy option was given).
        option_id: Picked legacy option id (empty otherwise).
        answered_by_user_id: Verified subject that answered.
        created_at/answered_at: Unix seconds.
    """

    clarification_id: str
    run_id: str
    question: str
    options: tuple[dict[str, Any], ...] = ()
    questions: tuple[dict[str, Any], ...] = ()
    answers: dict[str, Any] = field(default_factory=dict)
    default_assumption: str = ""
    status: str = "pending"
    answer: str = ""
    option_id: str = ""
    answered_by_user_id: uuid.UUID | None = None
    created_at: float = 0.0
    answered_at: float | None = None


CLARIFICATION_INTERRUPT = "clarification"
"""The kind of a call that waits for the answer to a clarification round it asked."""

TOOL_APPROVAL_INTERRUPT = "tool_approval"
"""The kind of a turn whose gated calls wait for the decision on their approval card."""


class InteractionPort(Protocol):
    """Asks the run's user clarification rounds and reads their answers; the host binds it to one run.

    A round's id is deterministic, so a call that runs again after the run woke finds the round it asked.
    """

    async def question_rounds(self) -> tuple[ClarificationRecord, ...]:
        """The run's own questions, excluding budget decisions."""
        ...

    async def ensure_clarification(self, clarification: ClarificationRecord) -> ClarificationRecord:
        """The round under *clarification*'s id: the stored one where it exists, else *clarification*, stored pending.

        The caller built the round and checked its text as reader text; the port stores it for its own run.
        """
        ...

    async def get(self, clarification_id: str) -> ClarificationRecord:
        """The round as it stands; raises :class:`ClarificationNotFound` for a round the run never asked."""
        ...


class SegmentHost(Protocol):
    """What an operation still asks the host for, per segment, until the plugin ports take over.

    The segment's context carries its host (``ExecutionContext.host``). The principal and
    the visibility of the actor are resolved once per segment and stay with the host; the
    context carries the subjects by their ids only. Every method refuses a context that is
    not the segment the host runs.
    """

    def principal(self, ctx: ExecutionContext) -> Any:
        """The segment's actor; ``None`` for a static or anonymous run."""
        ...

    def visible_to(self, ctx: ExecutionContext) -> Any:
        """The actor's visibility; ``None`` keeps the unfiltered view of those modes."""
        ...

    def subjects(self, ctx: ExecutionContext) -> tuple[Any, ...] | None:
        """The visibilities a read without a pinned ceiling must all pass.

        The actor's alone in one-subject segments; the actor's and then the
        owner's where another editor continues the run; ``None`` when the
        owner's visibility is unknown, which refuses the read.
        """
        ...

    def search_provider(self, ctx: ExecutionContext) -> Any | None:
        """The search provider of the run, guarded by its authority; ``None`` without one."""
        ...

    def attached_skills(self, ctx: ExecutionContext) -> tuple[Any, ...]:
        """The skills the run was started with, at the revisions the segment admitted."""
        ...


# The records, errors and value sets of the agent control store.

PLAN_STATUSES = ("draft", "proposed", "approved", "rejected", "superseded")
"""The status values a stored plan VERSION holds. ``superseded`` marks a
version a newer one replaced (a user's edit or a replan); at most one version
per run is neither superseded nor rejected."""

APPROVAL_KINDS = ("discovery", "plan", "patch", "replan", "tool")
"""What a run asked permission for: the values an approval row may hold.

``tool`` is the kernel's per-call policy gate: the payload carries
``actions: [{tool, args, summary}]`` with the web query VERBATIM in
``args`` — the args ARE the approval content the user reviews. Edit
decisions are allowed for exactly one action (the HITL
``edited_action`` contract). The other kinds are stored rows of runs of the
retired mission workflow (see :data:`DECIDABLE_APPROVAL_KINDS`)."""

DECIDABLE_APPROVAL_KINDS = frozenset({"tool"})
"""The approval kinds a run still creates and a user still decides. A stored
approval of another kind of :data:`APPROVAL_KINDS` is listed and read as it
was stored, never created anew or decided."""

APPROVAL_STATUSES = ("pending", "approved", "rejected", "edited")
"""``edited`` is the approve-with-changes outcome: the decision carried
revised actions (a stored mission approval: a revised plan)."""

APPROVAL_DECISIONS = ("approve", "reject", "edit")

APPROVAL_STATUS_BY_DECISION = {
    "approve": "approved",
    "reject": "rejected",
    "edit": "edited",
}
"""THE one decision-verb -> approval-status mapping; the service (event
payloads) and both stores (row writes) consume it, so the emitted status
can never desynchronize from the stored one."""

CLARIFICATION_STATUSES = ("pending", "answered")
"""A terminal run deliberately leaves its unanswered rounds ``pending``:
the row is truthful (nothing was answered) and inert — answering runs
through the resume CAS, which a terminal run refuses. The run status,
not the clarification row, gates the answer affordance."""

ARTIFACT_KINDS = (
    "memo",
    "evidence_bundle",
    "critic_report",
    "editor_patch",
    "answer",
    "deliverable",
    "context_archive",
)
"""``answer`` is the run-local chat-form deliverable: rendered
inline in the agent timeline instead of a canvas. Added
to the DB CHECK by migration 0039 together with the structured
clarification columns in one migration.

``deliverable`` is a kernel canvas document (``write_canvas``):
session-scoped and (session_id, artifact_id)-addressed like the memo,
but a session may hold SEVERAL — the artifact registry in the session
context keeps them distinguishable. Its ``payload.deliverable_kind``
carries the format hint (memo|email|talking_points|generic). Added to
the DB CHECK by migration 0040.

``context_archive`` is the kernel's run-local compaction archive: evicted
transcript history and offloaded bulk tool results, appended in order.
Session-less, one per run (``art_<run12>_ctx``), readable by the model via
``read_canvas`` — the durable half of ledger-grounded compaction, so
compacting can never destroy retrievable context or break a citation.
Added to the DB CHECK by migration 0050."""

TERMINAL_APPROVAL_SETTLE_NOTE = "The run ended before the approval was decided."
"""System note both stores stamp on approvals a terminal run left
pending — held once here so the twins can never drift apart."""

ARTIFACT_STATUSES = ("writing", "ready")
"""``writing`` locks the artifact against user edits: the canvas is
read-only while the agent streams into it."""

REVISION_STATUSES = ("writing", "ready", "draft", "interrupted")
"""What a revision of an artifact records: the status of the row its write
left (:data:`ARTIFACT_STATUSES`), or one of the answer's own. ``draft`` is the
answer a reviewed run shows while its review runs, ``interrupted`` the answer
text a stop cut off; both leave the row ``writing``. A version list skips
``writing`` revisions and names the other two."""

COMPLETE_ANSWER_REVISION_STATUSES = frozenset({"draft", "ready"})
"""The revisions that hold a whole answer. Where one stands, the stop path
keeps no partial text: a complete answer wins over a cut one."""

SESSION_SINGLETON_ARTIFACT_KINDS = frozenset({"memo"})
"""Session-scoped artifact kinds addressed by ``(session_id, kind)``.

Kernel ``deliverable`` documents are deliberately absent: one session may
hold several of them, so they are always addressed by ``artifact_id``.
"""

RUN_SINGLETON_ARTIFACT_KINDS = frozenset(
    {
        "evidence_bundle",
        "critic_report",
        "editor_patch",
        "answer",
        "context_archive",
    }
)
"""Session-less diagnostic kinds addressed by ``(run_id, kind)``.

``deliverable`` is deliberately absent for the same reason as in the
session-scoped contract: one run may create several canvases.
"""

TASK_TOOL_KINDS = (
    "web_research",
    "web_instant",
    "rag_query",
    "file_analysis",
    "synthesis",
)

TASK_STATUSES = (
    "pending",
    "running",
    "cancel_requested",
    "cancelled",
    "completed",
    "failed",
    "insufficient_evidence",
    "skipped",
)
TASK_RESULT_SUMMARY_MAX_WORDS = 300


class PlanNotFound(KeyError):
    """Raised when a run has no plan (yet) or the version is unknown."""


class ApprovalNotFound(KeyError):
    """Raised when an approval id is unknown for the run (HTTP 404)."""


class ApprovalAlreadyDecided(Exception):
    """Raised when a decision hits an approval that is no longer pending.

    Carries the stored record so the caller can distinguish a replay of the
    SAME decision (idempotent 200) from a conflicting one (409).
    """

    def __init__(self, approval: "ApprovalRecord") -> None:
        super().__init__(f"approval {approval.approval_id} already decided")
        self.approval = approval


class ArtifactLocked(Exception):
    """User edit rejected because the agent is writing (409)."""


class ContextArchiveImmutable(Exception):
    """Captured archive content and metadata cannot be edited (409)."""


@dataclass(frozen=True)
class PlanTaskRecord:
    """One task row of a stored plan version of a mission run (read only).

    No run writes plan rows; the attributes say what a stored row holds.

    Attributes:
        task_id: Stable id (``task-...``), unique within the plan version;
            ``depends_on`` references these ids.
        plan_id: Owning plan-version row.
        run_id: Denormalized run id (query convenience; always equals the
            plan's run).
        ordinal: Display/served order (0-based, stable).
        title: User-facing task label (German, like all agent surface text).
        tool_kind: One of :data:`TASK_TOOL_KINDS`.
        objective: What the task had to produce.
        queries: Concrete search/ask strings the task started from.
        gap_ids: The discovery gaps the task covered (empty for synthesis).
        depends_on: Task ids that had to complete before it.
        budget: ``{}``, or the per-task caps a historic row stored; no code
            reads them.
        params: Tool tuning (``profile``/``recency``/
            ``collection_ids``).
        expected_output: Short description of the deliverable shape.
        status: One of :data:`TASK_STATUSES`, the task's last recorded
            execution state. ``cancel_requested`` is non-terminal: a
            synchronous provider call was still unwinding when it was
            recorded.
        child_run_id: The spawned child run of a ``web_research`` task.
        result_summary: Compact result (<= 300 words).
        result_payload: The fields the scalar columns do not hold
            (evidence, claims, usage, complete answer Markdown and failure
            detail); the kernel builds its reading records of an older
            mission from them. Not exposed over HTTP.
    """

    task_id: str
    plan_id: str
    run_id: str
    ordinal: int
    title: str
    tool_kind: str
    objective: str = ""
    queries: tuple[str, ...] = ()
    gap_ids: tuple[str, ...] = ()
    depends_on: tuple[str, ...] = ()
    budget: dict[str, Any] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    expected_output: str = ""
    status: str = "pending"
    child_run_id: str | None = None
    result_summary: str = ""
    result_payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PlanRecord:
    """One stored plan VERSION of a mission run (read only).

    Attributes:
        plan_id: Row id (``plan-...``).
        run_id: The run this plan belongs to.
        version: 1-based, unique per run; a later version (a user's edit or
            a replan) superseded the previous one.
        status: One of :data:`PLAN_STATUSES`.
        created_by: ``agent`` (planner output) or ``user`` (edit decision).
        summary_markdown: The plan's one-paragraph intent.
        assumptions: Non-blocking open points the plan proceeded on.
        success_criteria: Measurable criteria (German) the critic checked
            the memo against.
        reason: Why this version exists — empty for the initial plan,
            ``critic_research``/``replan`` for an agent revision, or
            ``user_edit``. The unconstrained string accepts every persisted
            reason value.
        created_at: Unix seconds.
    """

    plan_id: str
    run_id: str
    version: int
    status: str
    created_by: str
    summary_markdown: str = ""
    assumptions: tuple[str, ...] = ()
    success_criteria: tuple[str, ...] = ()
    reason: str = ""
    created_at: float = 0.0


@dataclass(frozen=True)
class ApprovalRecord:
    """One human-in-the-loop approval request of a run.

    Attributes:
        approval_id: Row id (``apr_...``).
        run_id: The asking run.
        kind: One of :data:`APPROVAL_KINDS`.
        status: One of :data:`APPROVAL_STATUSES`.
        subject_type/subject_id: What is being approved (empty for a tool
            gate; ``plan`` + plan_id on a stored plan/replan approval).
        payload: Kind-specific request context shown to the user (for
            ``tool``: the actions; a stored mission approval keeps what its
            gate showed, for ``plan``/``replan`` ``plan_id`` and
            ``plan_version``, for ``replan`` additionally ``reason`` and
            ``new_tasks``).
        decision: The verb that resolved it (``approve``/``reject``/
            ``edit``), empty while pending.
        decision_payload: The edited actions for ``edit`` decisions;
            decision-scoped keys may ride it (``approval_scope: "run"`` on
            tool gates — a plain approve-once stays ``{}`` so its replay
            identity is unchanged; a stored plan decision also holds the
            composed ``report_guidance`` and the ``report_requirement``
            parts it was composed from). Part of replay identity: a retry
            with a different payload conflicts. Every reader sees
            :func:`public_decision_payload` instead.
        note: Optional free-text the decider attached.
        decided_by_user_id: Verified subject that decided.
        interrupt_key: Checkpoint correlation key for resuming the
            interrupted run (opaque to this layer).
        created_at/decided_at: Unix seconds.
    """

    approval_id: str
    run_id: str
    kind: str
    status: str = "pending"
    subject_type: str = ""
    subject_id: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    decision: str = ""
    decision_payload: dict[str, Any] = field(default_factory=dict)
    note: str = ""
    decided_by_user_id: uuid.UUID | None = None
    interrupt_key: str = ""
    created_at: float = 0.0
    decided_at: float | None = None


def check_creatable_approval(approval: ApprovalRecord) -> None:
    """Refuse an approval of a kind no run asks for any more.

    Both stores call this before they write a new approval row.

    Raises:
        ValueError: *approval* is not of a :data:`DECIDABLE_APPROVAL_KINDS`
            kind.
    """
    if approval.kind not in DECIDABLE_APPROVAL_KINDS:
        raise ValueError(
            f"An approval of kind {approval.kind} is not created any more; a run "
            "asks only for tool approvals."
        )


def public_decision_payload(approval: ApprovalRecord) -> dict[str, Any]:
    """The decision payload as every reader sees it.

    A stored plan-gate decision of a mission run holds the COMPOSED
    requirement under ``report_guidance``, the text the mission rendered into
    its writing prompts. That text carries the full bodies of the attached
    library rules, and an approval outlives the rules it was decided
    under: handing it out would keep a deleted, edited or no longer
    shared rule readable to everyone who can read the run or its
    conversation. Readers get what the user chose instead — the parts
    and the typed text under ``report_requirement``. The composed text is
    never handed out, also not by a decision that stored no parts.
    """
    payload = dict(approval.decision_payload)
    payload.pop("report_guidance", None)
    return payload


@dataclass(frozen=True)
class ArtifactRevisionRecord:
    """One append-only content revision of an artifact (diff history).

    Attributes:
        artifact_id: Owning artifact.
        revision: The revision number this row snapshots.
        created_by: ``agent`` or ``user``.
        content_markdown: Full body at that revision (revision diffs are
            computed client-side from two full bodies).
        created_at: Unix seconds.
        status: What the write recorded (:data:`REVISION_STATUSES`):
            ``writing`` for a write the agent had not finished (the empty
            answer artifact a publication starts with; in a stored mission
            run, each memo flush), ``ready`` for a finished write or a user
            edit, ``draft`` for the answer a reviewed run shows before its
            review, ``interrupted`` for the answer text a stop cut off.
            ``writing`` snapshots stay in the history for diffs and recovery
            but are not versions a reader picks from.
    """

    artifact_id: str
    revision: int
    created_by: str
    content_markdown: str = ""
    created_at: float = 0.0
    status: str = "ready"


@dataclass(frozen=True)
class ArtifactBatchRevision:
    """One content-only artifact update inside an atomic revision batch.

    Attributes:
        artifact_id: Existing session artifact to revise.
        expected_revision: Exact current revision required by CAS.
        content_markdown: Complete replacement body. Metadata and evidence
            references are preserved from the stored artifact.
    """

    artifact_id: str
    expected_revision: int
    content_markdown: str
