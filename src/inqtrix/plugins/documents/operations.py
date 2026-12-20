"""``documents.analyze``: the server reads whole project documents and answers named fields.

The rules a call's input must meet (:func:`checked_request`), the tool the model sees, and the handler
over the plugin's port. The window sweep is :mod:`inqtrix.plugins.documents.sweep`; the table the model
reads of an analysis, the kernel still builds from the output (``agents.document_table``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, create_model

from inqtrix.harness.contracts.workflows import CHILD_RUNS_UNAVAILABLE, ChildRequest, ChildStatus
from inqtrix.harness.contracts.budget import BudgetMeter
from inqtrix.harness.contracts.errors import ErrorCode, OperationError
from inqtrix.harness.contracts.operations import (
    HandlerContext,
    InterruptKind,
    InvocationStatus,
    ModelToolSpec,
    OperationResult,
    TrustedArtifact,
)
from inqtrix.plugins.documents.ports import AnalysisSourcesPort
from inqtrix.plugins.documents.sweep import DocumentAnalysisReport

FIELDS_MAX = 5
"""Maximum number of distinct fields in a document analysis request."""

FIELD_CHARS_MAX = 200
OBJECTIVE_CHARS_MAX = 1_000
"""Bounds of the texts every window call repeats."""

ANALYZE_DOCUMENT_DESCRIPTION = """Read whole project documents for named facts or absence. Use one call per turn.
Group documents with the same questions. Use separate turns for different objectives.

The server checks each reported passage against its document. Each field gets
one state with its evidence labels or reasons: verified passages (what they say stands in their
text), not found (only after a complete reading), not found in the verified passages, or not read.
The evidence labels it returns are verified passages: cite them as they are, without
cite_document_passages. For details, read a window with read_project_document to follow
one passage in its context or to render a document's course section by section.

Args:
    document_ids: Ids of the documents to analyse, from search hits, at most {document_limit} per call.
    objective: The goal in one or two sentences.
    fields: The facts to pull out, one short line each, at most five per call; keep fields
        distinct. Field assignment is a model judgment.

Returns:
    States, labels or reasons, and verified section texts."""
"""The model reads the same document limit the operation applies."""

AnalyzeDocumentArgs = create_model(
    "analyze_document",
    document_ids=(list[str], ...),
    objective=(str, ...),
    fields=(list[str], ...),
)
"""The arguments the model sends: the documents, what the analysis is for, and the fields of its table."""


class DocumentAnalysisInput(BaseModel):
    """One analysis as the model asks for it; its rules are :func:`checked_request`'s.

    Attributes:
        document_ids: The documents to analyse.
        objective: What the analysis is for.
        fields: The facts to pull out, one column each.
    """

    model_config = ConfigDict(extra="forbid")

    document_ids: list[str]
    objective: str
    fields: list[str]


class AnalysisJob(BaseModel):
    """The validated scope a parent gives a single document-reading child."""

    model_config = ConfigDict(extra="forbid")
    document_ids: list[str] = Field(min_length=1)
    fields: list[str] = Field(min_length=1, max_length=FIELDS_MAX)
    windows: int = Field(ge=0, strict=True)


class DocumentAnalysisOutput(BaseModel):
    """One analysis: the server's report and what it read.

    Attributes:
        call_id: The call, so the reader's record names it.
        objective: The objective as the analysis took it, trimmed.
        report: The server's report of the reading.
        evidence: The evidence of every cited section, once per section.
        opened: Every document whose text a read returned, with its collection.
        stop_reason: The budget boundary of a partial reading.
        halted: Whether a provider failure stopped the window calls.
    """

    call_id: str
    objective: str
    report: DocumentAnalysisReport
    evidence: list[dict[str, Any]]
    opened: dict[str, str]
    halted: bool
    stop_reason: BudgetMeter | None = None


@dataclass(frozen=True)
class AnalysisRequest:
    """A call's input after its rules: ids, objective and fields, trimmed."""

    document_ids: tuple[str, ...]
    objective: str
    fields: tuple[str, ...]


def _field_key(field: str) -> str:
    return " ".join(field.split()).casefold()


def checked_request(
    document_ids: Sequence[str],
    objective: str,
    fields: Sequence[str],
    *,
    document_limit: int,
) -> AnalysisRequest | str:
    """The call's input after its rules, or the sentence that refuses it.

    Ids are trimmed, none empty, none twice, at most *document_limit*. The
    objective is not empty and at most :data:`OBJECTIVE_CHARS_MAX`
    characters. One to :data:`FIELDS_MAX` fields, each one line, not empty,
    at most :data:`FIELD_CHARS_MAX` characters, none repeating another in
    spacing or case (two fields alike split one passage's answer).
    """
    ids = [str(item).strip() for item in document_ids]
    if not ids:
        return "Name at least one document id."
    if any(not item for item in ids):
        return "A document id is empty."
    for item in ids:
        if ids.count(item) > 1:
            return f"Document {item} is named more than once; name each document once."
    if len(ids) > document_limit:
        return f"One call analyses at most {document_limit} documents; split them over several calls."
    clean = objective.strip()
    if not clean:
        return "The objective is empty; say what the analysis is for."
    if len(clean) > OBJECTIVE_CHARS_MAX:
        return f"The objective has more than {OBJECTIVE_CHARS_MAX} characters; state it shorter."
    names = [str(item).strip() for item in fields]
    if not names:
        return "Name at least one field."
    if len(names) > FIELDS_MAX:
        return f"One call takes at most {FIELDS_MAX} fields; split them over several calls."
    keys: list[str] = []
    for number, name in enumerate(names, start=1):
        if not name:
            return f"Field {number} is empty."
        if len(name.splitlines()) != 1:
            return f"Field {number} spans several lines; name each field in one line."
        if len(name) > FIELD_CHARS_MAX:
            return f"Field {number} has more than {FIELD_CHARS_MAX} characters."
        key = _field_key(name)
        if key in keys:
            return f"Field {number} repeats field {keys.index(key) + 1}; name each field once."
        keys.append(key)
    return AnalysisRequest(tuple(ids), clean, tuple(names))


ANALYZE_DOCUMENT_GUIDANCE = (
    "Analysis instead of window reading: when the assignment needs named facts out of whole project "
    "documents — several points of one document, the same points across a few documents, a table, or "
    "whether a document says something at all — call {tool:documents.analyze} with the document ids, "
    "the objective and one short line per fact instead of reading the documents window by window. The "
    "server reads every window and verifies every passage it reports; the evidence labels in its "
    "result are citable as they are. What a document says about a field stands in the text of the "
    "passages of its cell; say that a document does not contain something only for a cell in the "
    "state not_found, or when the document was read completely, its cell names no limit of the "
    "reading and the passages of its cell do not state it. Read with {tool:knowledge.document.read} "
    "to follow a passage in its context, to render a document's course section by section or page by "
    "page, or when the analysis is not available."
)
"""What the kernel's system prompt says of the tool, among the notes of the tools a run has."""


def analyze_document_tool(sources: AnalysisSourcesPort) -> ModelToolSpec:
    """The tool the model sees, with the documents one call may name from *sources*."""
    return ModelToolSpec(
        name="analyze_document",
        description=ANALYZE_DOCUMENT_DESCRIPTION.format(document_limit=sources.document_limit),
        prompt_guidance=ANALYZE_DOCUMENT_GUIDANCE,
        interrupts=InterruptKind.CHILDREN,
        args_model=AnalyzeDocumentArgs,
        # Analysing is reading: a skill that lets the run read project documents lets it analyse them.
        skill_check_as="read_project_document",
        blocked_hint="read the document window by window with read_project_document",
        # Its evidence is text of the documents it opened.
        trusted_artifacts=frozenset({TrustedArtifact.MATERIAL_DEPENDENCIES, TrustedArtifact.EVIDENCE_IDS}),
    )


def build_analyze_handler(sources: AnalysisSourcesPort) -> Any:
    """The handler of ``documents.analyze`` over the port *sources*."""

    async def _analyze(payload: DocumentAnalysisInput, call: HandlerContext) -> OperationResult:
        request = checked_request(
            payload.document_ids, payload.objective, payload.fields, document_limit=sources.document_limit
        )
        if isinstance(request, str):
            raise OperationError(ErrorCode.INVALID_INPUT, f"{request} Nothing was read.")
        if call.children is None:
            raise OperationError(ErrorCode.RESOURCE_UNAVAILABLE, CHILD_RUNS_UNAVAILABLE)
        key = call.invocation.invocation_id
        job = AnalysisJob(
            document_ids=list(request.document_ids), fields=list(request.fields), windows=sources.frame(call.ctx).max_windows,
        )
        child_id = await call.children.submit(ChildRequest(
            origin_key=key, workflow_id="document_analysis", question=request.objective,
            workflow_input=job.model_dump(mode="json"),
        ))
        (child,) = await call.children.wait([child_id])
        if child.status is ChildStatus.CANCELLED:
            raise OperationError(
                ErrorCode.CANCELLED,
                "Document analysis cancelled. No reading was returned. Explain the gap and do not repeat "
                "this analysis unless the user asks for it.",
            )
        if child.status is not ChildStatus.COMPLETED:
            raise OperationError(
                ErrorCode.RESOURCE_UNAVAILABLE,
                f"Document analysis {child.status.value}. No reading was returned. Account for the gap.",
            )
        output = DocumentAnalysisOutput.model_validate({
            **child.workflow_output, "call_id": key, "objective": request.objective, "stop_reason": child.stop_reason or None,
        })
        await sources.check_access(call.ctx, output.opened)
        return OperationResult(status=InvocationStatus.COMPLETED, output=output, model_text="")

    return _analyze
