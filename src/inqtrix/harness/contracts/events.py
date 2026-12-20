"""The event types of a run, in one place: every emitter imports them from here."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from inqtrix.harness.contracts.budget import BudgetView
from inqtrix.harness.contracts.narration import NarrationPayload
from inqtrix.harness.contracts.progress import ProgressPayload, ToolFinishedPayload
from inqtrix.harness.contracts.review import ReviewFindingsPayload
from inqtrix.harness.contracts.workflows import PhaseChangedPayload

if TYPE_CHECKING:
    from inqtrix.harness.contracts.ports import ArtifactRecord

EVENT_CONTRACT_VERSION = 3
"""The version of the run event contract this server speaks. ``/v1/capabilities`` and the
``inqtrix.stream.live`` marker publish it, so a client built against another version can stop applying
frames before it renders one wrong. The snapshot of the published catalog
(``tests/fixtures/registry_manifest.json``) pins it beside the event types, and the desk reads it there:
raising it is a recorded decision about the contract. It rises when a type is no longer sent or changes its
durability: version 2 retired ``inqtrix.agent.activity`` and ``inqtrix.node.started``, ``.finished`` and
``.failed`` (``EventTypeSpec.retired_in``); version 3 ended the stored parts of a published answer's text: the
schema revision ``0110_drop_output_text_delta`` deleted their rows, and the catalog keeps no entry of their type.
The text of an answer reaches a stream as transient ``inqtrix.answer.delta`` frames."""

# Run lifecycle
RUN_QUEUED_EVENT = "inqtrix.run.queued"
RUN_STARTED_EVENT = "inqtrix.run.started"
RUN_WAITING_EVENT = "inqtrix.run.waiting"
RUN_RESUMED_EVENT = "inqtrix.run.resumed"
RUN_CANCEL_REQUESTED_EVENT = "inqtrix.run.cancel_requested"
RUN_CANCELLED_EVENT = "inqtrix.run.cancelled"
RUN_COMPLETED_EVENT = "inqtrix.run.completed"
RUN_FAILED_EVENT = "inqtrix.run.failed"
RUN_TRACE_EVENT = "inqtrix.run.trace"
SNAPSHOT_EVENT = "inqtrix.run.snapshot"
STREAM_LIVE_EVENT = "inqtrix.stream.live"
STREAM_GAP_EVENT = "inqtrix.stream.gap"
"""Frames did not reach this stream (:class:`StreamGapPayload`); never stored. A gap of stored events (``scope``
``durable``) ends the stream, and its reader resumes with ``after``: sent when a viewer's queue overflowed. A gap
of live text (``scope`` ``live``) ends nothing: the live text of one attempt of a message stops for this viewer,
and the answer comes complete once it is published."""
STREAM_DEGRADED_EVENT = "inqtrix.stream.degraded"
"""The live channel cannot be read (:class:`StreamDegradedPayload`): the stream goes on with its stored events,
without live text, and the answer comes complete once it is published. Sent once per stream; never stored."""
STREAM_UNAVAILABLE_EVENT = "inqtrix.stream.unavailable"
"""A subscription of the bundled event stream that its user may not see, or no longer: it ends, the others go
on. Never stored."""
BUDGET_UPDATED_EVENT = "inqtrix.budget.updated"
PROGRESS_EVENT = "inqtrix.operation.progress"
"""The newest state of one scope of a run (``harness.contracts.progress.ProgressPayload``): sent by the segment's
progress publisher over the live channel to the run and its ancestors, never stored."""
ANSWER_DELTA_EVENT = "inqtrix.answer.delta"
"""One bundle of a model turn's text while the model writes it (:class:`AnswerDeltaPayload`): sent by the segment's
answer writer over the live channel into the answer stream of its own run, never of an ancestor, never stored."""

USER_CANCEL_REASONS = frozenset(
    {
        # The reasons of a run's own stop (``POST /v1/runs/{id}/cancel``) by
        # the state it found the run in; the subtree it takes along ends with
        # the same ones.
        "client_requested_cancel",
        "cancelled_before_start",
        "cancelled_while_waiting",
        # The user's choice to end the run at a kernel limit question.
        "limit_cancelled_by_user",
    }
)
"""The reasons of a cancel the user asked for, as ``inqtrix.run.cancelled`` names
them; a run's row keeps no reason. Every other reason (an admin, a binding that
ended, an expired wait, a cascade, a deleted session) names an end the system
made."""

# Answer
ANSWER_STARTED_EVENT = "inqtrix.answer.started"
ANSWER_READY_EVENT = "inqtrix.answer.ready"
ANSWER_INTERRUPTED_EVENT = "inqtrix.answer.interrupted"
ANSWER_DRAFT_EVENT = "inqtrix.answer.draft"
"""The answer a reviewed run shows while its review runs: the draft after its
citation check, stored whole as a ``draft`` revision of the run's answer, which
the event names (:class:`AnswerDraftPayload`), once before the review starts.
The published answer replaces it when it is ready; the draft keeps its own
text. A stored row of the first version carries the text itself."""

# Research
RESEARCH_QUERY_STARTED_EVENT = "inqtrix.research.query.started"
RESEARCH_QUERY_FINISHED_EVENT = "inqtrix.research.query.finished"

# Agent
PHASE_CHANGED_EVENT = "inqtrix.agent.phase.changed"
TODO_UPDATED_EVENT = "inqtrix.agent.todo.updated"
ACTIVITY_EVENT = "inqtrix.agent.activity"
NARRATION_EVENT = "inqtrix.agent.narration"
CHILD_PROGRESS_EVENT = "inqtrix.agent.child.progress"
CHILD_BATCH_GUARDED_EVENT = "inqtrix.agent.child_batch.guarded"
INPUT_CONSUMED_EVENT = "inqtrix.agent.input.consumed"
"""A message was saved in the thread. Contains only input and checkpoint message ids."""
OUTCOME_EVENT = "inqtrix.agent.outcome"
"""An agent run's outcome record: how its review ended and what stayed open.
It stays in the run's own stream; a kernel role run sends none."""
REVIEW_FINDINGS_EVENT = "inqtrix.agent.review.findings"

# Tools
TOOL_STARTED_EVENT = "inqtrix.agent.tool.started"
TOOL_FINISHED_EVENT = "inqtrix.agent.tool.finished"
"""The two events of one tool row in a run's timeline, joined by their
``invocation_id``. A delegation row uses the child's origin key as that id. The
finished one is the one tool event that carries the server's call counter (its
snapshot) and the call's own position."""
TOOL_ATTEMPT_EVENT = "inqtrix.agent.tool.attempt"
"""The durable marker of one attempt of a call that is not idempotent, written right
before its handler. It names the call by its ``invocation_id``; no timeline row shows
it, and readers that do not know it skip it."""
TOOL_LIMIT_REACHED_EVENT = "inqtrix.agent.tool_limit.reached"
SKILL_LOADED_EVENT = "inqtrix.agent.skill.loaded"

# Interaction
APPROVAL_REQUESTED_EVENT = "inqtrix.agent.approval.requested"
APPROVAL_DECIDED_EVENT = "inqtrix.agent.approval.decided"
CLARIFICATION_REQUESTED_EVENT = "inqtrix.agent.clarification.requested"
CLARIFICATION_ANSWERED_EVENT = "inqtrix.agent.clarification.answered"
LIMIT_REACHED_EVENT = "inqtrix.agent.limit.reached"
"""Audit/event signal emitted when a run parks at a recoverable limit."""
LIMIT_DECIDED_EVENT = "inqtrix.agent.limit.decided"
"""Audit signal emitted when a terminal partial/cancel choice is applied.

Extensions are already durably visible through the canonical
``clarification.answered`` event and row. Emitting a second apply event on
every checkpoint redelivery would make an exactly-once claim the event stream
cannot guarantee.
"""

# Artifacts
ARTIFACT_CREATED_EVENT = "inqtrix.agent.artifact.created"
ARTIFACT_UPDATED_EVENT = "inqtrix.agent.artifact.updated"


def artifact_event_payload(record: ArtifactRecord) -> dict[str, Any]:
    """The payload of ``artifact.created`` and ``artifact.updated`` for an agent write.

    ONE builder for every agent-side writer (the canvas operation, the deep-revision
    batch, the answer publisher), so that the durable payloads never drift apart: they
    all carry title and ``updated_by``, plus the write's line delta when the store
    counted it; absent fields mean "honestly not counted", never zero. The user's own
    save keeps its deliberately kind-less payload (it must not chip).
    """
    payload: dict[str, Any] = {
        "artifact_id": record.artifact_id,
        "kind": record.kind,
        "revision": record.revision,
        "title": record.title,
        "status": record.status,
        "updated_by": record.updated_by,
        "from_revision": record.revision - 1,
    }
    if record.lines_added is not None and record.lines_removed is not None:
        payload["lines_added"] = record.lines_added
        payload["lines_removed"] = record.lines_removed
    return payload

# Context
CANVAS_CONTEXT_ATTACHED_EVENT = "inqtrix.agent.canvas_context.attached"
"""The durable record of WHICH canvas comments rode a submission: run summaries
deliberately never carry the canvas context, so the transcript surfaces it from
this replayable event."""
REQUIREMENT_ATTACHED_EVENT = "inqtrix.agent.requirement.attached"
"""The durable record of the result requirement a run starts under: which library
rules at which frozen revision, how long the typed half is and whether a review
pass checks the result. Emitted once, when the first segment seeds the run."""
CONTEXT_COMPACTED_EVENT = "inqtrix.agent.context.compacted"

# Model and judgement
MODEL_RECOVERY_EVENT = "inqtrix.agent.model.recovery"
SUFFICIENCY_JUDGED_EVENT = "inqtrix.agent.sufficiency.judged"
"""Event type of one advisory sufficiency verdict (nudge or fallback)."""
CITATION_VALIDATION_EVENT = "inqtrix.agent.citation.validation"


# The write path

class EventOutcome(StrEnum):
    """What became of one event handed to the event sink."""

    LANDED = "landed"
    """The event is a row of the run's log."""
    SUPERSEDED = "superseded"
    """A newer attempt owns the run: nothing of this attempt is written."""
    DROPPED_TERMINAL = "dropped_terminal"
    """The run had ended: its log ends with the terminal event, so nothing is added."""


PAYLOAD_SCHEMA_VERSION = 1
"""The first version of a payload model: the version of a type's catalog entry until a change of its model
raises it. Each row of a run's log records the version of its type as its ``schema_version``; rows stored
before the column existed read 1."""


@dataclass(frozen=True)
class PendingEvent:
    """One event on its way into a run's log, with the time it was queued.

    The segment that queued it names itself and its attempt, and the call the event belongs to; an event no
    segment queued (a state transition, the user's own write) names none of them.
    """

    event_type: str
    payload: dict[str, Any]
    created_at: float = field(default_factory=time.time)
    segment_id: str | None = field(default=None, kw_only=True)
    attempt: int | None = field(default=None, kw_only=True)
    invocation_id: str | None = field(default=None, kw_only=True)


class EmittedEvent:
    """What ``emit`` hands back: the place where the event's outcome appears once its flush has run."""

    __slots__ = ("outcome",)

    def __init__(self) -> None:
        self.outcome: EventOutcome | None = None


# The catalog

class Durability(StrEnum):
    """Where an event lives: a row of the run's log, or only the live channel."""

    DURABLE = "durable"
    TRANSIENT = "transient"


class OpenEventPayload(BaseModel):
    """The payload model of a type that has no model of its own yet: any field.

    What such a payload may carry is what its allowlist in ``runtime_logging`` keeps; a model of its own
    replaces that list once it refuses what the list now drops. The published catalog names this schema
    by its hash like any other, so a type that gets its own model shows as a changed schema.
    """

    model_config = ConfigDict(frozen=True, extra="allow")


class AnswerDraftPayload(BaseModel):
    """What one ``inqtrix.answer.draft`` event of the second version carries: the revision that holds the draft.

    The draft's text is a ``draft`` revision of the run's answer artifact, and a reader reads it there. The
    first version carried the text itself (``markdown``); its stored rows stay readable.

    Attributes:
        artifact_id: The run's answer artifact, which the published answer revises too.
        draft_id: The draft's identity; one per run.
        revision: The revision of the answer artifact that holds the draft.
        reference_labels: The labels the draft cites, for its citations before the sources exist.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    artifact_id: str = Field(min_length=1)
    draft_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    reference_labels: tuple[str, ...] = ()


class MessageRef(BaseModel):
    """One attempt of one message of a run's model turns, as its answer frames name it.

    A message is one model turn, named by the run, the segment and the step of the run's graph it runs in
    (:func:`answer_message_id`). A turn that runs again in the same step (the recovery after a broken stream or
    refused calls, or a new execution of the segment after another worker took the run over) is a later attempt of
    the same message, whose frames take the place of the earlier attempt's. This attempt is no claim attempt of the
    run, but the claim attempt orders it (:func:`message_attempt`). A run without model turns sends its finished
    answer as one message of one attempt per execution, at the step :data:`FINAL_ANSWER_STEP`.

    Attributes:
        message_id: The message.
        attempt: Which model run of the turn wrote the frames: a later one has a higher number, also in a later
            execution of the segment; the numbers need not follow each other.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    message_id: str = Field(min_length=1)
    attempt: int = Field(ge=1)


FINAL_ANSWER_STEP = "final"
"""The step that names the one message of a run without model turns: the finished answer a research, knowledge or
direct run sends once its publication starts."""


def answer_message_id(run_id: str, segment_id: str, step: int | str) -> str:
    """The id of the message one model turn writes: its run, the ordinal of its segment and its step of the graph;
    at :data:`FINAL_ANSWER_STEP` the finished answer of a run without model turns."""
    return f"msg_{run_id[-12:]}_{segment_id.rsplit('_', 1)[-1]}_{step}"


MESSAGE_ATTEMPTS_PER_EXECUTION = 1000
"""How many attempts of one message one execution of a run numbers: far more than the model runs one step makes,
which the provider's attempt budget bounds (``inqtrix.providers.base.MAX_PROVIDER_ATTEMPTS``)."""


def message_attempt(claim_attempt: int, model_run: int) -> int:
    """The attempt of a message that the *model_run*-th model run of its turn (from 1) writes in the execution of the
    run under claim attempt *claim_attempt*.

    The memory of the turn's model runs ends with its execution. A worker that takes the run over runs the segment
    again under the next claim attempt, and its graph runs the turn of the same step anew: each execution numbers its
    attempts above every attempt of the executions before it, so that turn is a later attempt of the same message,
    whose frames take the place of the earlier ones.
    """
    return (claim_attempt - 1) * MESSAGE_ATTEMPTS_PER_EXECUTION + model_run


TurnOutcome = Literal["tool_call", "answer"]
"""How a model turn ended: with tool calls, so its text was a note on the way, or with the answer."""


class AnswerDeltaPayload(BaseModel):
    """What one ``inqtrix.answer.delta`` frame carries: the next bundle of a message's text, through the run's reader guard.

    Attributes:
        message: The message and its attempt.
        ordinal: The frame's place within the attempt, counted from 0 without a gap.
        offset: The UTF-8 bytes of the attempt's text before the frame.
        delta: The frame's text; empty only on a last frame whose text went out before.
        after_sequence: The newest stored event of the run when the message began: the frame follows it.
        turn_outcome: How the turn ended, on its last frame only; ``None`` on every other.
        received_at: The wall-clock time at which the first part of the frame's text reached the writer.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    message: MessageRef
    ordinal: int = Field(ge=0)
    offset: int = Field(ge=0)
    delta: str
    after_sequence: int = Field(ge=0)
    turn_outcome: TurnOutcome | None = None
    received_at: float


class StreamGapPayload(BaseModel):
    """What one ``inqtrix.stream.gap`` frame of the second version says, in the frame itself beside its type and its
    run (or job): which frames did not reach the stream. The first version said ``durable: false`` in place of
    ``scope``.

    Attributes:
        scope: ``durable``: stored events after ``after`` did not reach the stream, which ends here, and its reader
            resumes after ``after``. ``live``: the live text of one attempt of a message stops for this viewer at
            ``requested_ordinal``; the stream goes on.
        after: The last stored event the stream delivered; a gap of stored events only.
        message: The message and attempt whose live text stops; a live gap only.
        requested_ordinal: The frame of the attempt the viewer was to get next; a live gap only.
        earliest_ordinal: The first frame of the attempt the server held for the viewer from there on: the requested
            one where its frames were dropped for the viewer, a later one where the frames in between never reached
            the server (a live channel that restarted or trimmed its stream); a live gap only.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    scope: Literal["durable", "live"]
    after: int | None = Field(default=None, ge=0)
    message: MessageRef | None = None
    requested_ordinal: int | None = Field(default=None, ge=0)
    earliest_ordinal: int | None = Field(default=None, ge=0)


class StreamDegradedPayload(BaseModel):
    """What one ``inqtrix.stream.degraded`` frame says, in the frame itself beside its type and its run.

    Attributes:
        reason: Why the stream goes on without live text: ``live_channel_unavailable``, its live channel cannot be
            read.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: Literal["live_channel_unavailable"]


@dataclass(frozen=True)
class EventPresentation:
    """How the desk shows a type it has no handler of its own for: from words and fields, never from its name.

    Attributes:
        timeline: ``step`` and ``notice`` show a row in the run's timeline; ``control`` and ``hidden`` none.
        label_key: The translation key of the row's words.
        detail_fields: The payload fields the row names after its words, in this order.
    """

    timeline: Literal["step", "notice", "control", "hidden"] = "hidden"
    label_key: str | None = None
    detail_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class EventTypeSpec:
    """One event type of the catalog: its name, who owns it, where it lives, and how its readers take it.

    Attributes:
        event_type: The type's name; a plugin's type carries the plugin's prefix.
        owner: ``harness``, or the id of the plugin that declares it.
        durability: A row of the run's log, or only the live channel.
        payload_model: The model of its payload; the published catalog names its schema by a hash.
        schema_version: The version of that model; each row of the type records it.
        entity_key: The payload field by which the desk keeps one row per entity, for a type it shows
            from its presentation.
        child_visible: Whether an event of the type in a child run crosses into the log of its direct parent.
        projected_fields: The payload fields that cross with it into the parent's row. A dotted
            ``group.key`` takes one key of the payload's mapping ``group`` into the row's ``group``, and
            ``group.key=field`` puts the payload's own ``field`` there; any other name crosses as the
            payload holds it. :data:`CHILD_SUMMARY_FIELDS` names the parent row's own fields.
        presentation: How the desk shows the type where it has no handler of its own.
        retired_in: The release from which no code sends the type any more; ``None`` while it is sent. A
            retired type keeps its entry so that stored runs replay, and an emitter refuses it.
    """

    event_type: str
    owner: str
    durability: Durability = Durability.DURABLE
    payload_model: type[BaseModel] = OpenEventPayload
    schema_version: int = PAYLOAD_SCHEMA_VERSION
    entity_key: str | None = None
    child_visible: bool = False
    projected_fields: frozenset[str] = frozenset()
    presentation: EventPresentation = EventPresentation()
    retired_in: str | None = None


CHILD_SUMMARY_FIELDS: frozenset[str] = frozenset(
    {
        "message",
        "current_node",
        "error",
        *(
            f"snapshot.{key}"
            for key in (
                "current_node",
                "completed_rounds",
                "active_round",
                "max_rounds",
                "total_queries",
                "executed_queries",
                "knowledge_queries",
                "total_citations",
                "total_sources",
                "confidence",
                "source_tier_counts",
                "claim_status_counts",
                "evidence_record_count",
                "consolidated_claim_count",
                "done",
                "progress_estimate",
                "last_message",
                "phase",
                "writing_section",
                "sections_total",
            )
        ),
        *(
            f"metrics.{key}"
            for key in ("rounds", "queries", "sources", "citations", "claims", "result_count", "reference_count", "claim_count")
        ),
    }
)
"""What the parent's row of every type that crosses carries: the child's line, its node and its error, and of
its snapshot and its metrics the keys a parent reads. The snapshot of an event that carries none is the
child's as it stands. The line, the node and the error are the row's own fields, read by fixed rules
(``EventCatalog.parent_fields``); so is ``tool_calls``, the server's count of a role child's calls."""


CORE_EVENT_TYPES: tuple[EventTypeSpec, ...] = (
    EventTypeSpec(event_type=RUN_QUEUED_EVENT, owner="harness", child_visible=True, projected_fields=CHILD_SUMMARY_FIELDS),
    EventTypeSpec(event_type=RUN_STARTED_EVENT, owner="harness", child_visible=True, projected_fields=CHILD_SUMMARY_FIELDS),
    EventTypeSpec(event_type=RUN_WAITING_EVENT, owner="harness", child_visible=True, projected_fields=CHILD_SUMMARY_FIELDS),
    EventTypeSpec(event_type=RUN_RESUMED_EVENT, owner="harness", child_visible=True, projected_fields=CHILD_SUMMARY_FIELDS),
    EventTypeSpec(
        event_type=RUN_CANCEL_REQUESTED_EVENT, owner="harness", child_visible=True, projected_fields=CHILD_SUMMARY_FIELDS
    ),
    EventTypeSpec(event_type=RUN_CANCELLED_EVENT, owner="harness", child_visible=True, projected_fields=CHILD_SUMMARY_FIELDS),
    EventTypeSpec(
        event_type=RUN_COMPLETED_EVENT, owner="harness", child_visible=True,
        projected_fields=CHILD_SUMMARY_FIELDS | {"snapshot.stop_reason"},
    ),
    EventTypeSpec(event_type=RUN_FAILED_EVENT, owner="harness", child_visible=True, projected_fields=CHILD_SUMMARY_FIELDS),
    EventTypeSpec(event_type=RUN_TRACE_EVENT, owner="harness"),
    EventTypeSpec(event_type=SNAPSHOT_EVENT, owner="harness", child_visible=True, projected_fields=CHILD_SUMMARY_FIELDS),
    EventTypeSpec(event_type=STREAM_LIVE_EVENT, owner="harness", durability=Durability.TRANSIENT),
    # The second version: ``scope`` in place of ``durable: false``, and the live gap, which ends no stream.
    EventTypeSpec(
        event_type=STREAM_GAP_EVENT,
        owner="harness",
        durability=Durability.TRANSIENT,
        payload_model=StreamGapPayload,
        schema_version=2,
    ),
    EventTypeSpec(
        event_type=STREAM_DEGRADED_EVENT,
        owner="harness",
        durability=Durability.TRANSIENT,
        payload_model=StreamDegradedPayload,
    ),
    EventTypeSpec(event_type=STREAM_UNAVAILABLE_EVENT, owner="harness", durability=Durability.TRANSIENT),
    EventTypeSpec(
        event_type=BUDGET_UPDATED_EVENT, owner="harness", payload_model=BudgetView,
        child_visible=True, projected_fields=frozenset(BudgetView.model_fields),
    ),
    EventTypeSpec(
        event_type=PROGRESS_EVENT,
        owner="harness",
        durability=Durability.TRANSIENT,
        payload_model=ProgressPayload,
        entity_key="scope_id",
    ),
    EventTypeSpec(
        event_type=ANSWER_DELTA_EVENT, owner="harness", durability=Durability.TRANSIENT, payload_model=AnswerDeltaPayload
    ),
    EventTypeSpec(event_type=ANSWER_STARTED_EVENT, owner="harness"),
    EventTypeSpec(event_type=ANSWER_READY_EVENT, owner="harness"),
    EventTypeSpec(event_type=ANSWER_INTERRUPTED_EVENT, owner="harness"),
    # The second version: the revision of the answer that holds the draft, where the first carried its text.
    EventTypeSpec(event_type=ANSWER_DRAFT_EVENT, owner="harness", payload_model=AnswerDraftPayload, schema_version=2),
    EventTypeSpec(event_type=RESEARCH_QUERY_STARTED_EVENT, owner="harness"),
    EventTypeSpec(event_type=RESEARCH_QUERY_FINISHED_EVENT, owner="harness"),
    # A phase's change crosses with its counts; the run's snapshot a research phase carries stays in the child's log.
    EventTypeSpec(
        event_type=PHASE_CHANGED_EVENT,
        owner="harness",
        payload_model=PhaseChangedPayload,
        schema_version=2,
        child_visible=True,
        projected_fields=frozenset({"phase_id", "state", "count", "total", "counts"}),
    ),
    EventTypeSpec(event_type=TODO_UPDATED_EVENT, owner="harness"),
    # Retired: its rows went to the progress of a call or of the model turn, the phases, the narration and the
    # review's findings. A stored run shows each of its rows by the label and the detail it stored.
    EventTypeSpec(
        event_type=ACTIVITY_EVENT,
        owner="harness",
        entity_key="activity_id",
        presentation=EventPresentation(
            timeline="step", label_key="agent.timeline.storedActivity", detail_fields=("label", "detail")
        ),
        retired_in="0.2.0.15",
    ),
    # The second version: a template with its parameters, where the first carried the server's prose.
    EventTypeSpec(event_type=NARRATION_EVENT, owner="harness", payload_model=NarrationPayload, schema_version=2),
    EventTypeSpec(event_type=CHILD_PROGRESS_EVENT, owner="harness"),
    EventTypeSpec(event_type=CHILD_BATCH_GUARDED_EVENT, owner="harness"),
    EventTypeSpec(event_type=INPUT_CONSUMED_EVENT, owner="harness"),
    EventTypeSpec(event_type=OUTCOME_EVENT, owner="harness"),
    EventTypeSpec(event_type=REVIEW_FINDINGS_EVENT, owner="harness", payload_model=ReviewFindingsPayload),
    EventTypeSpec(event_type=TOOL_STARTED_EVENT, owner="harness"),
    # The second version: how the call ended, where its last frame stood and what its result counted, where the
    # first carried a status and a preview of the result. A kernel role child's settled steps cross sampled, by
    # the fixed rule of ``harness/events.py``.
    EventTypeSpec(
        event_type=TOOL_FINISHED_EVENT,
        owner="harness",
        payload_model=ToolFinishedPayload,
        schema_version=2,
        child_visible=True,
        projected_fields=CHILD_SUMMARY_FIELDS | {"tool", "tool_calls"},
    ),
    EventTypeSpec(event_type=TOOL_ATTEMPT_EVENT, owner="harness"),
    EventTypeSpec(event_type=TOOL_LIMIT_REACHED_EVENT, owner="harness"),
    EventTypeSpec(event_type=SKILL_LOADED_EVENT, owner="harness"),
    EventTypeSpec(event_type=APPROVAL_REQUESTED_EVENT, owner="harness"),
    EventTypeSpec(event_type=APPROVAL_DECIDED_EVENT, owner="harness"),
    EventTypeSpec(event_type=CLARIFICATION_REQUESTED_EVENT, owner="harness"),
    EventTypeSpec(event_type=CLARIFICATION_ANSWERED_EVENT, owner="harness"),
    EventTypeSpec(event_type=LIMIT_REACHED_EVENT, owner="harness"),
    EventTypeSpec(event_type=LIMIT_DECIDED_EVENT, owner="harness"),
    EventTypeSpec(event_type=ARTIFACT_CREATED_EVENT, owner="harness"),
    EventTypeSpec(event_type=ARTIFACT_UPDATED_EVENT, owner="harness"),
    EventTypeSpec(event_type=CANVAS_CONTEXT_ATTACHED_EVENT, owner="harness"),
    EventTypeSpec(event_type=REQUIREMENT_ATTACHED_EVENT, owner="harness"),
    EventTypeSpec(event_type=CONTEXT_COMPACTED_EVENT, owner="harness"),
    EventTypeSpec(event_type=MODEL_RECOVERY_EVENT, owner="harness"),
    EventTypeSpec(event_type=SUFFICIENCY_JUDGED_EVENT, owner="harness"),
    EventTypeSpec(event_type=CITATION_VALIDATION_EVENT, owner="harness"),
    # Retired: a research run tells its graph's nodes by their phases (``phase.changed``). Stored runs replay them.
    EventTypeSpec(
        event_type="inqtrix.node.started",
        owner="harness",
        child_visible=True,
        projected_fields=CHILD_SUMMARY_FIELDS,
        retired_in="0.2.0.15",
    ),
    EventTypeSpec(
        event_type="inqtrix.node.finished",
        owner="harness",
        child_visible=True,
        projected_fields=CHILD_SUMMARY_FIELDS,
        retired_in="0.2.0.15",
    ),
    EventTypeSpec(
        event_type="inqtrix.node.failed",
        owner="harness",
        child_visible=True,
        projected_fields=CHILD_SUMMARY_FIELDS,
        retired_in="0.2.0.15",
    ),
    # Sent by the research engine under their own names until they move.
    EventTypeSpec(event_type="inqtrix.node.model_resolution", owner="harness"),
    EventTypeSpec(event_type="inqtrix.progress.message", owner="harness", child_visible=True, projected_fields=CHILD_SUMMARY_FIELDS),
)
"""The types the harness owns; a plugin declares its own in its manifest."""
