"""The contract of an operation: what it is, what it may do, and how the model sees it.

An operation is declared once as an :class:`OperationSpec`; the registry, the
dispatcher and the tool binding read only that declaration. Pure functions stay
synchronous; a handler does its I/O through ports and is async.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Literal

from pydantic import BaseModel

from inqtrix.harness.contracts.budget import BudgetPurpose
from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.evidence import SourceKind
from inqtrix.harness.contracts.progress import FactKey, ProgressReporter, ProgressSpec
from inqtrix.harness.contracts.workflows import ChildCalls


class Effect(StrEnum):
    """What an operation changes.

    ``READ`` leaves nothing outside the run tree; a ``WRITE`` gates under strict; a
    ``DESTRUCTIVE`` operation gates in every mode and is never granted for a run.
    """

    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"


class ExecutionKind(StrEnum):
    """How an operation runs; an inline handler answers within its call, a workflow handler starts child
    runs and answers once they are terminal."""

    INLINE = "inline"
    WORKFLOW = "workflow"


class InterruptKind(StrEnum):
    """Whether a tool's call can halt its segment: to ask the user, or to wait for child runs.

    The kernel's batch guard reads it before dispatch, so that no child run starts next to another
    call of the same turn that halts.
    """

    NONE = "none"
    INPUT = "input"
    CHILDREN = "children"


class TrustedArtifact(StrEnum):
    """What a reader may trust from an operation's tool message: an artifact key or a marker line."""

    SOURCE_RECEIPT = "source_receipt"
    MATERIAL_DEPENDENCIES = "material_dependencies"
    EDITOR_READ_RECEIPT = "editor_read_receipt"
    SKILL_ACTIVATION = "skill_activation"
    CANVAS_WRITE = "canvas_write"
    EVIDENCE_IDS = "evidence_ids"


class IconKey(StrEnum):
    """The glyph the interface shows beside an operation's row: a closed set, whose glyphs the frontend owns.

    A new value changes the contract on both sides; the catalog refuses any other.
    """

    WEB = "web"
    KNOWLEDGE = "knowledge"
    DOCUMENT = "document"
    CANVAS = "canvas"
    GENERIC = "generic"


class TargetKind(StrEnum):
    """What a target argument names, for the approval card: the namespace its title is looked up in.

    A ``field`` is the model's own words and stands as sent; any other value stands under the
    title the run knows in its kind's namespace, else as sent.
    """

    DOCUMENT = "document"
    FIELD = "field"
    REPORT = "report"
    SKILL = "skill"
    EDITOR_DOCUMENT = "editor_document"
    CANVAS_DOCUMENT = "canvas_document"
    CONTEXT_SOURCE = "context_source"


class GateMode(StrEnum):
    """Whether a call waits for an approval in one autonomy mode."""

    FREE = "free"
    GATE = "gate"
    GATE_UNLESS_GRANTED = "gate_unless_granted"


class InvocationStatus(StrEnum):
    """How one call ended; ``deferred`` ends it for now, and it runs again on resume."""

    COMPLETED = "completed"
    FAILED = "failed"
    OUTCOME_UNKNOWN = "outcome_unknown"
    DEFERRED = "deferred"


@dataclass(frozen=True, slots=True)
class ToolCallView:
    """One call of a model tool as a gate condition reads it.

    Attributes:
        name: The tool the model called.
        args: The arguments as the model sent them, read-only at their top level.
        runs: Whether the call runs at all; a call its turn's guard answers instead asks nothing,
            such as a second call of the turn that would halt the segment.
    """

    name: str
    args: Mapping[str, object] = field(default_factory=dict)
    runs: bool = True

    def __post_init__(self) -> None:
        # A condition reads a call and never changes it: the view holds its own, frozen mapping.
        object.__setattr__(self, "args", MappingProxyType(dict(self.args)))


@dataclass(frozen=True, slots=True)
class GateState:
    """What a segment knows that decides whether a call still owes the user a question.

    The host folds it for every call. Without a segment it is empty: nothing counts as
    granted, picked or read, so the state frees no call. The fields name what the first-party
    rules read today (the knowledge boundary, the editor's read modes); a general form of such
    facts comes with the first rule of a plugin the kernel does not know.

    Attributes:
        granted_tools: The tools granted for the run, as far as the grants count in this segment.
        knowledge_scope_picked: Whether the user picked the run's knowledge boundary.
        knowledge_search_granted: Whether the search of the project knowledge is granted for the run.
        collaboration_documents: The editor documents the run last read in collaboration mode.
    """

    granted_tools: frozenset[str] = frozenset()
    knowledge_scope_picked: bool = False
    knowledge_search_granted: bool = False
    collaboration_documents: frozenset[str] = frozenset()


GatePredicate = Callable[[ToolCallView, GateState], bool]
"""A condition of an approval rule, read for one call in the state of its segment."""


@dataclass(frozen=True, slots=True)
class PreviewContext:
    """What the preview of a call may read of the run that makes it.

    Attributes:
        run_id: The run.
        language: The language the run's reader reads, for example ``de``.
        title_of: The title the run knows for an id it holds (a reference, a search, an
            attached report); ``""`` for an id it does not know.
    """

    run_id: str
    language: str
    title_of: Callable[[str], str]


PreviewFn = Callable[[Mapping[str, object], PreviewContext], str]
"""The words the row of one call shows, built on the server; ``""`` shows none."""


@dataclass(frozen=True)
class ApprovalRule:
    """When a call waits for an approval, per autonomy mode; there is no default.

    A call gates when its mode is not free and ``when`` holds. Where the mode is
    ``GATE_UNLESS_GRANTED``, it gates only until the user consented.

    Attributes:
        strict: The gate in the strict mode.
        balanced: The gate in the balanced mode.
        autonomous: The gate in the autonomous mode.
        always: Gated in every mode, as far as ``when`` holds; a grant for the run is refused.
        when: A condition the call must meet to gate, in every mode; ``None`` is always met. It is
            meant to spare the question only for a call that cannot take effect, such as one the
            tool refuses (a call that does not run asks nothing anyway, ``ToolCallView.runs``); a
            destructive operation takes none.
        consented: Whether the user already consented to the call, read only where the mode is
            ``GATE_UNLESS_GRANTED``; ``None`` reads a grant of the tool for the run. A rule's own
            reading replaces that default: it has to read the grant itself where a grant counts.
        user_conditional: Published classification: the rule's own reading of consent leaves a
            path the user can trigger without a question.
    """

    strict: GateMode
    balanced: GateMode
    autonomous: GateMode
    always: bool = False
    when: GatePredicate | None = None
    consented: GatePredicate | None = None
    user_conditional: bool = False


TOOL_PLACEHOLDER = re.compile(r"\{tool:([a-z0-9_.]+)\}")
"""A tool named in a text the model reads by its operation: ``{tool:web.search.instant}``."""


def render_tool_names(template: str, tool_names: Mapping[str, str]) -> str:
    """*template* with every placeholder ``{tool:<operation id>}`` replaced by the tool the model calls it by.

    *tool_names* maps an operation id to its model tool, as the catalog declares it. Only the
    placeholder form is touched; other braces in the text stay as they are. Only the server's own
    text is rendered: a placeholder in a user's or a source's text is part of that text.

    Raises:
        ValueError: A placeholder names an operation without a model tool in *tool_names*: the
            text would name a tool the model is not given.
    """
    missing = sorted({match.group(1) for match in TOOL_PLACEHOLDER.finditer(template)} - set(tool_names))
    if missing:
        raise ValueError(f"The text names operations that declare no model tool here: {missing}.")
    return TOOL_PLACEHOLDER.sub(lambda match: tool_names[match.group(1)], template)


@dataclass(frozen=True)
class ModelToolSpec:
    """How the model sees an operation as a tool.

    Attributes:
        name: The stable tool name the model calls.
        description: The English description the model reads. It names the tool of another
            operation as ``{tool:<operation id>}``, which the binding renders from the catalog
            (:func:`render_tool_names`).
        args_model: The arguments the model sends; ``None`` uses the input model.
        to_input: Builds the input from the arguments, with visible clamps.
        skill_restrictable: Whether a skill's tool list may name it.
        skill_exempt: Whether an activated skill's tool list leaves the tool free; the catalog
            accepts it only for the kernel's question to the user, and for a read that reaches
            no kind of source and halts for nothing.
        skill_check_as: The tool under whose name an activated skill's tool list
            allows this one; ``None`` checks its own name. The catalog accepts only a
            registered tool a skill may name, of the same source kind, whose effect is
            the same or stricter.
        trusted_artifacts: What a reader may trust from its tool message.
        blocked_hint: The English text when the tool is not allowed.
        prompt_guidance: The English guidance in the tool section of the prompt.
        max_model_chars: The cap of the model text; a capped text carries a marker
            and a reference to the full text.
        interrupts: Whether a call can halt the segment, and for what.
    """

    name: str
    description: str
    args_model: type[BaseModel] | None = None
    to_input: Callable[[BaseModel], BaseModel] | None = None
    skill_restrictable: bool = False
    skill_exempt: bool = False
    skill_check_as: str | None = None
    trusted_artifacts: frozenset[TrustedArtifact] = frozenset()
    blocked_hint: str = ""
    prompt_guidance: str = ""
    max_model_chars: int | None = None
    interrupts: InterruptKind = InterruptKind.NONE


@dataclass(frozen=True)
class Presentation:
    """How the interface shows an operation; the frontend owns glyphs and wording.

    Attributes:
        label_key: The frontend's translation key, never empty.
        icon_key: The glyph beside the call's row.
        group_key: The group whose consecutive rows the timeline folds into one, for example
            ``evidence``; empty for none.
        gate_title_key: The translation key of the approval card's title.
        gate_hint_key: The translation key of the approval card's hint.
        approval_row: The kind of approval row, for example ``web_search``.
        renderer_id: The renderer of the call's row and approval card; ``gate.fanout`` shows a
            call that starts several child runs as one item per child.
        timeline: Whether the call shows as a row.
        preview: The words the call's row shows, in the reader's language; ``None`` shows the
            first argument that carries the call's intent (``harness.preview.intent_preview``).
        artifact_arg: The argument that names the document the call reads or writes; an id
            under the run's archive names no document.
        gate_context: The facts the approval card shows beside the request: the condition an
            argument names, such as ``recency`` or ``answer_form``, or the run's ``knowledge_scope``.
        target_args: The arguments that name what the call reads or writes, each with its kind
            (:class:`TargetKind`); the approval card lists every value they hold, uncut, under its
            kind, looked up only where that kind lives.
        progress: The stages and the unit a call's progress reports in; ``None`` declares none.
        phase_hint: The phase of the run a call belongs to; ``None`` names none.
        writes_document: A call writes a document: while the model writes such a call, the run's
            model turn shows that it writes a document.
    """

    label_key: str
    icon_key: IconKey = IconKey.GENERIC
    group_key: str = ""
    gate_title_key: str = ""
    gate_hint_key: str = ""
    approval_row: str = ""
    renderer_id: str = "tool.generic"
    timeline: Literal["row", "hidden"] = "row"
    preview: PreviewFn | None = None
    artifact_arg: str = ""
    gate_context: frozenset[str] = frozenset()
    target_args: tuple[tuple[str, TargetKind], ...] = ()
    progress: ProgressSpec | None = None
    phase_hint: str | None = None
    writes_document: bool = False


@dataclass(frozen=True)
class Invocation:
    """One call of an operation.

    Attributes:
        run_id: The run.
        operation_id: The operation called.
        spec_version: The version of the operation's declaration.
        args_sha256: The digest of the canonical arguments.
        invocation_id: The model's tool call id, or a stable key the caller supplies;
            the same for every attempt of the call.
        origin: Who called: ``model`` (its approval is the approval middleware's), ``workflow``
            (``dispatch`` asks the operation's approval rule), or ``host`` (the host's own call,
            which asks nobody and may only read).
        attempt: The attempt of this call as its host counts it; the hosts set 1, and ``dispatch``
            refuses an attempt above 1 of a call that is not idempotent.
    """

    run_id: str
    operation_id: str
    spec_version: int
    args_sha256: str
    invocation_id: str
    origin: Literal["model", "workflow", "host"]
    attempt: int


@dataclass(frozen=True)
class OperationWarning:
    """One remark of a call that succeeded, for the model to take into account.

    Attributes:
        code: The stable code of the remark.
        message: The English line the model reads.
    """

    code: str
    message: str

    def model_line(self) -> str:
        """The remark as the line after the call's text: its code, then its message."""
        return f"Note ({self.code}): {self.message}"


@dataclass(frozen=True)
class OperationResult:
    """What one call returns.

    Attributes:
        status: How the call ended.
        output: The validated output, if any.
        model_text: The text the model reads, built by the plugin.
        tool_artifact: The keys the checkpointed tool message carries.
        evidence_refs: The evidence the call registered.
        artifact_refs: The documents the call wrote.
        warnings: The remarks the model reads after the text, one line each.
        interrupt_payload: What a deferred call hands the person it waits for.
        facts: What the call counted, by fact: the one source of the facts its finished event carries.
    """

    status: InvocationStatus
    output: BaseModel | None
    model_text: str
    tool_artifact: Mapping[str, object] = field(default_factory=dict)
    evidence_refs: tuple[str, ...] = ()
    artifact_refs: tuple[str, ...] = ()
    warnings: tuple[OperationWarning, ...] = ()
    interrupt_payload: Mapping[str, object] | None = None
    facts: Mapping[FactKey, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class HandlerContext:
    """What a handler gets for exactly one call; the dispatcher builds it, never a plugin.

    Attributes:
        ctx: The segment's context.
        invocation: The call.
        progress: The call's progress, bound to it for as long as its handler runs: the segment's
            publisher where the call has an event path, else a reporter that only marks its span.
        children: The call's children, started once and awaited through the segment's child-run port;
            ``None`` where the segment has no such port.
    """

    ctx: ExecutionContext
    invocation: Invocation
    progress: ProgressReporter
    children: ChildCalls | None = None


OperationHandler = Callable[[BaseModel, HandlerContext], Awaitable[OperationResult]]
"""The handler of an operation: it awaits ports only and never blocks the loop."""


@dataclass(frozen=True, kw_only=True)
class OperationSpec:
    """The one declaration of an operation.

    Every field is a keyword; ``approval`` and ``source_kind`` have no default, so a
    declaration states both, ``source_kind=None`` for an operation that reaches no source.

    Attributes:
        operation_id: The id, prefixed by the plugin's namespace.
        version: Raised on any change of input, output or meaning.
        summary: The English summary.
        input_model: The input the handler validates.
        output_model: The output the handler returns.
        effect: What the operation changes.
        idempotent: Whether a second attempt repeats no effect.
        execution_kind: How the operation runs.
        budget_purpose: The purpose bound while the handler runs.
        approval: When a call waits for an approval.
        handler: The handler.
        presentation: How the interface shows it.
        model_tool: How the model sees it; ``None`` for an operation only the host calls.
        source_kind: The kind of source it reaches, or ``None``.
        counts_source_use: Whether a call counts against the source caps.
    """

    operation_id: str
    version: int
    summary: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    effect: Effect
    idempotent: bool
    execution_kind: ExecutionKind
    budget_purpose: BudgetPurpose
    approval: ApprovalRule
    handler: OperationHandler
    presentation: Presentation
    model_tool: ModelToolSpec | None = None
    source_kind: SourceKind | None
    counts_source_use: bool = True
