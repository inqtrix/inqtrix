"""The manifest of the canvas plugin: the documents a run writes for its user.

``canvas.write`` creates or revises one document over the segment's artifact port and
reports it on the run's event stream. ``canvas.read`` reads one document whole over the same
port, or the run's own archive in pages and windows over the segment's archive port. What the kernel still checks before a write (the
document's kind and revision, the evidence it cites, the identifiers of the user's own
text, the labels in the text) it does through its host until plugins can register such
duties; the operation gets the document as the kernel prepared it.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, Field, StrictInt, StrictStr, create_model

from inqtrix.harness.contracts.budget import BudgetPurpose
from inqtrix.harness.contracts.errors import ErrorCode, OperationError
from inqtrix.harness.contracts.events import (
    ARTIFACT_CREATED_EVENT,
    ARTIFACT_UPDATED_EVENT,
    artifact_event_payload,
)
from inqtrix.harness.contracts.operations import (
    ApprovalRule,
    Effect,
    ExecutionKind,
    GateMode,
    HandlerContext,
    IconKey,
    InvocationStatus,
    ModelToolSpec,
    OperationResult,
    OperationSpec,
    Presentation,
    PreviewContext,
    TargetKind,
    TrustedArtifact,
)
from inqtrix.harness.contracts.plugins import (
    PLUGIN_CONTRACT_VERSION,
    PluginFactory,
    PluginManifest,
)
from inqtrix.harness.contracts.ports import ArtifactNotFound, ArtifactRevisionConflict
from inqtrix.harness.contracts.sources import (
    ARCHIVE_CATALOGUE_MAX_PAGE_SIZE,
    ARCHIVE_CATALOGUE_PAGE_SIZE,
    ARCHIVE_READ_WINDOW_CHARS,
    archive_prefix,
    is_run_archive,
)
from inqtrix.i18n import reader_position, t
from inqtrix.harness.contracts.untrusted_content import neutralize_fence_delimiters
from inqtrix.version import __display_version__

log = logging.getLogger(__name__)

PLUGIN_ID = "canvas"
REQUIRES: tuple[str, ...] = ()

_GATED_IN_STRICT = ApprovalRule(strict=GateMode.GATE, balanced=GateMode.FREE, autonomous=GateMode.FREE)
"""Free in the standard and the autonomous mode, as the canvas always was; gated in the strict mode."""


WRITE_CANVAS_DESCRIPTION = """Write or update a canvas document for the user.

        Use this tool for self-contained, reusable results (memo, e-mail
        draft, talking points). For a NEW document leave artifact_id
        empty. For an UPDATE give the artifact_id AND the
        expected_revision you know — if the revision differs, the
        document was changed in the meantime and you must take the
        current state into account.

        Args:
            title: Short document title.
            content_markdown: Complete reading text with evidence labels;
                no internal evidence ids or technical evidence lists.
            deliverable_kind: memo | email | talking_points | generic.
            artifact_id: Only for an update: the id of the target document.
            expected_revision: Only for an update: the last seen revision
                of the document (>= 1).
            reference_ids: The evidence ids delivered by the reading or
                research tool that this document actually uses. On an
                UPDATE they are ADDED to the existing evidence — so you
                need not repeat the ones already there. Omitted, the
                evidence list does not change at all.
            replace_references: Only for an update, only when the evidence
                list is to be reset deliberately: then the passed
                reference_ids REPLACE the existing ones completely (empty
                list = remove all evidence). Without this flag no evidence
                is lost.

        Returns:
            Confirmation with artifact_id and the new revision."""
"""What the model reads of the canvas tool, word for word as before the tool was generated."""

WriteCanvasArgs = create_model(
    "write_canvas",
    title=(str, ...),
    content_markdown=(str, ...),
    deliverable_kind=(str, "generic"),
    artifact_id=(str, ""),
    expected_revision=(int, 0),
    reference_ids=(list[str] | None, None),
    replace_references=(bool, False),
)
"""The arguments the model sees: the document and, for an update, its id, revision and evidence."""

WRITE_CANVAS_GUIDANCE = (
    "To {tool:canvas.write} you pass only reference_ids that an Inqtrix tool delivered; in the text "
    "you cite with exactly the evidence labels ([K1], [W2], ...) the tool outputs name — never invent "
    "labels of your own."
)
"""What the kernel's system prompt says of the tool, among the notes of the tools a run has."""

WRITE_CANVAS_TOOL = ModelToolSpec(
    name="write_canvas",
    description=WRITE_CANVAS_DESCRIPTION,
    prompt_guidance=WRITE_CANVAS_GUIDANCE,
    args_model=WriteCanvasArgs,
    skill_restrictable=True,
    trusted_artifacts=frozenset({TrustedArtifact.CANVAS_WRITE}),
)
"""The tool has no input of its own: the kernel builds the operation's input from its arguments."""


READ_CANVAS_DESCRIPTION = (
    """Read an existing canvas document with its revision and evidence.

        Use this tool before every complete revision of an existing
        document. The returned ``reference_id`` values can be passed on
        to ``write_canvas`` unchanged.

        Args:
            artifact_id: Id from the canvas registry of the session context.

        Returns:
            Complete Markdown content, revision and trusted evidence ids."""
    + "\nRun archive references support exact windows of at most "
    + f"{ARCHIVE_READ_WINDOW_CHARS} decoded text characters. A direct part id starts at that part; an explicit later "
    + "offset requires the returned content_hash. The bare run-archive prefix lists sources "
    + f"with cursor and limit (default {ARCHIVE_CATALOGUE_PAGE_SIZE}, maximum "
    + f"{ARCHIVE_CATALOGUE_MAX_PAGE_SIZE}). These fields apply only to archives; normal "
    + "canvas documents still return their complete Markdown and revision."
)
"""What the model reads of the read tool, word for word as before the tool was generated."""

ARCHIVE_UNAVAILABLE = "The archive of this run is not readable on this server. Name the gap."
"""The failure of an archive read where the host wires no archive port; a document read still works."""


class CanvasReadInput(BaseModel):
    """One read: a canvas document of the session, or the run's archive by its prefix or a part id.

    Attributes:
        artifact_id: The document, the bare archive prefix for the catalogue, or an archive part.
        offset: Where an archive window starts; a document is read whole.
        content_hash: The version an explicit later offset continues.
        cursor: The catalogue page a continuation names.
        limit: The size of a catalogue page.
        max_chars: The size of an archive window.
    """

    artifact_id: str
    offset: StrictInt | None = None
    content_hash: StrictStr = ""
    cursor: StrictStr = ""
    limit: StrictInt = ARCHIVE_CATALOGUE_PAGE_SIZE
    max_chars: StrictInt = ARCHIVE_READ_WINDOW_CHARS


class CanvasDocumentRead(BaseModel):
    """A canvas document read whole: its name, its revision, its text and the evidence it cites."""

    artifact_id: str
    title: str
    revision: int
    content_markdown: str
    refs: list[dict[str, Any]]


class ArchiveCatalogueRead(BaseModel):
    """One page of the run archive's catalogue, with the page size a continuation repeats."""

    sources: list[dict[str, Any]]
    total_sources: int
    snapshot_hash: str
    offset: int
    next_cursor: str | None
    limit: int


class ArchiveWindowRead(BaseModel):
    """One window of an archived source, the window size a continuation repeats and the read's receipt."""

    source_id: str
    title: str
    content_hash: str
    text: str
    offset: int
    end: int
    total_chars: int
    next_offset: int | None
    fidelity: str
    max_chars: int
    receipt: dict[str, Any] | None = None


class CanvasReadOutput(BaseModel):
    """What one read found; exactly one of the three is set."""

    document: CanvasDocumentRead | None = None
    catalogue: ArchiveCatalogueRead | None = None
    window: ArchiveWindowRead | None = None


READ_CANVAS_GUIDANCE = (
    "Before revising an existing canvas document you always read its current content, revision and "
    "evidence with {tool:canvas.read}."
)
"""What the kernel's system prompt says of the tool, among the notes of the tools a run has."""

READ_CANVAS_TOOL = ModelToolSpec(
    name="read_canvas",
    description=READ_CANVAS_DESCRIPTION,
    prompt_guidance=READ_CANVAS_GUIDANCE,
    args_model=CanvasReadInput,
    # The prompt asks for a read before every revision of a document, and the pointers to archived
    # results lead here: a skill's tool list must not close the way back to the session's own material.
    skill_exempt=True,
    trusted_artifacts=frozenset({TrustedArtifact.SOURCE_RECEIPT, TrustedArtifact.EVIDENCE_IDS}),
)


class CanvasWriteInput(BaseModel):
    """One write as the kernel prepared it.

    Attributes:
        artifact_id: The document; a new one carries the id its creating call gives it.
        creates: Whether the call creates the document.
        kind: The document's kind; an update keeps the stored one.
        title: The document's name; an update keeps the stored one.
        requested_title: The name the model asked for, which an update does not take.
        content_markdown: The whole text, normalized.
        deliverable_kind: The format hint the document carries.
        refs: The evidence the document cites.
        expected_revision: The revision the write expects; ``0`` creates.
    """

    artifact_id: str = Field(..., min_length=1)
    creates: bool
    kind: str
    title: str
    requested_title: str
    content_markdown: str
    deliverable_kind: str
    refs: list[dict[str, object]]
    expected_revision: int = Field(..., ge=0)


class CanvasWriteOutput(BaseModel):
    """The revision a write left."""

    artifact_id: str
    revision: int
    title: str


def _receipt(artifact_id: str, revision: int) -> dict[str, object]:
    """The trusted record of the one revision a call wrote; a review reads its own revisions from it."""
    return {
        TrustedArtifact.CANVAS_WRITE.value: {
            "artifact_id": artifact_id,
            "from_revision": revision - 1,
            "revision": revision,
        }
    }


async def _write(payload: CanvasWriteInput, call: HandlerContext) -> OperationResult:
    try:
        record = await call.ctx.artifacts.upsert(
            kind=payload.kind,
            title=payload.title,
            content_markdown=payload.content_markdown,
            payload={"deliverable_kind": payload.deliverable_kind},
            refs=payload.refs,
            artifact_id=payload.artifact_id,
            expected_revision=payload.expected_revision,
        )
    except ArtifactRevisionConflict as exc:
        log.warning(
            "write_canvas revision conflict (run=%s, artifact=%s): expected %s, current %s.",
            call.ctx.run_id,
            payload.artifact_id,
            payload.expected_revision,
            exc.current_revision,
        )
        if payload.creates:
            # The creating call ran again on resume: its document exists, and this very
            # call wrote revision 1, because a new document's id comes from the call. The
            # event of that create may have been lost with the first pass: while the document
            # stands as this call wrote it (its revision and its title: a rename keeps the
            # revision), it is sent again (without the write's line delta, which a read does
            # not know). A later write or rename sent its own, and an event naming that state
            # would credit it to the agent.
            try:
                current = await call.ctx.artifacts.get(payload.artifact_id)
            except ArtifactNotFound:
                current = None
            if current is not None and current.revision == 1 and current.title == payload.title:
                call.ctx.events.emit(ARTIFACT_CREATED_EVENT, artifact_event_payload(current))
            return OperationResult(
                status=InvocationStatus.COMPLETED,
                output=CanvasWriteOutput(artifact_id=payload.artifact_id, revision=1, title=payload.title),
                model_text=f"Canvas document already exists: {payload.artifact_id} (revision {exc.current_revision}).",
                tool_artifact=_receipt(payload.artifact_id, 1),
            )
        raise OperationError.domain(
            "canvas.revision_conflict",
            f"Revision conflict: the document is at revision {exc.current_revision}, not "
            f"{payload.expected_revision}. Read the current state before you update it.",
            http_status=409,
        ) from exc
    except ArtifactNotFound as exc:
        raise OperationError.domain(
            "canvas.not_found", f"Canvas document not found: {payload.artifact_id}.", http_status=404
        ) from exc
    call.ctx.events.emit(
        ARTIFACT_CREATED_EVENT if record.revision == 1 else ARTIFACT_UPDATED_EVENT,
        artifact_event_payload(record),
    )
    verb = "created" if record.revision == 1 else "updated"
    # Never silent: an update that asked for another name says that the name stayed.
    renamed = (
        ""
        if payload.creates or payload.requested_title.strip() == record.title
        else f" The name stays '{neutralize_fence_delimiters(record.title)}' — only the user can rename it."
    )
    return OperationResult(
        status=InvocationStatus.COMPLETED,
        output=CanvasWriteOutput(artifact_id=record.artifact_id, revision=record.revision, title=record.title),
        model_text=(
            f"Canvas document '{neutralize_fence_delimiters(record.title)}' {verb} "
            f"(artifact_id {record.artifact_id}, revision {record.revision}).{renamed}"
        ),
        tool_artifact=_receipt(record.artifact_id, record.revision),
    )


CANVAS_WRITE = OperationSpec(
    operation_id="canvas.write",
    budget_purpose=BudgetPurpose.AGENT_TURN,
    version=1,
    summary="Create or revise one canvas document of the run's session.",
    input_model=CanvasWriteInput,
    output_model=CanvasWriteOutput,
    effect=Effect.WRITE,
    idempotent=True,
    execution_kind=ExecutionKind.INLINE,
    approval=_GATED_IN_STRICT,
    handler=_write,
    presentation=Presentation(
        label_key="agent.tools.writeCanvas", icon_key=IconKey.CANVAS,
        # The card names the one change to approved text that does not ask again: the revision of a final review.
        gate_hint_key="agent.timeline.gateCanvasWriteHint",
        target_args=(("artifact_id", TargetKind.CANVAS_DOCUMENT),),
        writes_document=True,
    ),
    model_tool=WRITE_CANVAS_TOOL,
    source_kind=None,
    counts_source_use=False,
)
"""Idempotent: a repeated call names the same document and revision, and the second write meets its conflict."""


def _ranged(payload: CanvasReadInput) -> bool:
    """Whether the call names a range or a page, which only the archive has."""
    return (
        payload.offset is not None
        or bool(payload.content_hash)
        or bool(payload.cursor)
        or payload.limit != ARCHIVE_CATALOGUE_PAGE_SIZE
        or payload.max_chars != ARCHIVE_READ_WINDOW_CHARS
    )


async def _read_archive(payload: CanvasReadInput, prefix: str, call: HandlerContext) -> OperationResult:
    archives = call.ctx.archives
    if archives is None:
        raise OperationError(ErrorCode.RESOURCE_UNAVAILABLE, ARCHIVE_UNAVAILABLE)
    try:
        if payload.artifact_id == prefix:
            if payload.offset is not None or payload.content_hash or payload.max_chars != ARCHIVE_READ_WINDOW_CHARS:
                raise ValueError("Archive catalogue reads use cursor and limit, not text offsets.")
            page = await archives.catalogue(cursor=payload.cursor, limit=payload.limit)
            return OperationResult(
                status=InvocationStatus.COMPLETED,
                output=CanvasReadOutput(catalogue=ArchiveCatalogueRead(
                    sources=[dataclasses.asdict(entry) for entry in page.entries],
                    total_sources=page.total_sources,
                    snapshot_hash=page.snapshot_hash,
                    offset=page.offset,
                    next_cursor=page.next_cursor,
                    limit=payload.limit,
                )),
                model_text=f"Run archive catalogue: {len(page.entries)} of {page.total_sources} sources.",
            )
        if payload.cursor or payload.limit != ARCHIVE_CATALOGUE_PAGE_SIZE:
            raise ValueError("Archive text reads use offset and content_hash, not a catalogue cursor.")
        read = await archives.read(
            payload.artifact_id,
            offset=payload.offset,
            content_hash=payload.content_hash,
            max_chars=payload.max_chars,
        )
    except (ArtifactNotFound, ValueError, OperationError) as exc:
        # The archive's own message, as the model always read it.
        raise OperationError.domain("canvas.archive_unreadable", f"Tool error (archive.read): {exc}") from exc
    return OperationResult(
        status=InvocationStatus.COMPLETED,
        output=CanvasReadOutput(window=ArchiveWindowRead(
            **dataclasses.asdict(read.window),
            max_chars=payload.max_chars,
            receipt=dict(read.receipt) if read.receipt is not None else None,
        )),
        model_text=(
            f"Archive window of {read.window.source_id}: characters {read.window.offset} to "
            f"{read.window.end} of {read.window.total_chars}."
        ),
    )


async def _read(payload: CanvasReadInput, call: HandlerContext) -> OperationResult:
    prefix = archive_prefix(call.ctx.run_id)
    if payload.artifact_id.startswith(prefix):
        return await _read_archive(payload, prefix, call)
    if _ranged(payload):
        raise OperationError.domain(
            "canvas.read_arguments",
            "Tool error (canvas.read): range and catalogue parameters apply only to run archives.",
        )
    if not call.ctx.session_id:
        raise OperationError.domain("canvas.no_session", "Reading a canvas needs a session_id.")
    try:
        record = await call.ctx.artifacts.get(payload.artifact_id)
    except ArtifactNotFound as exc:
        raise OperationError.domain(
            "canvas.not_found", f"Canvas document not found: {payload.artifact_id}.", http_status=404
        ) from exc
    return OperationResult(
        status=InvocationStatus.COMPLETED,
        output=CanvasReadOutput(document=CanvasDocumentRead(
            artifact_id=record.artifact_id,
            title=record.title,
            revision=record.revision,
            content_markdown=record.content_markdown,
            refs=[dict(ref) for ref in record.refs],
        )),
        model_text=(
            f"Canvas document '{neutralize_fence_delimiters(record.title)}' read "
            f"(artifact_id {record.artifact_id}, revision {record.revision})."
        ),
    )


def _canvas_preview(args: Mapping[str, object], context: PreviewContext) -> str:
    """Describe a read of the run's archive without its identifiers.

    A canvas document read has no words here: the row carries its id as data
    (``artifact_arg``), and the client names the document by the title it knows.
    """
    artifact_id = args.get("artifact_id")
    if not isinstance(artifact_id, str) or not is_run_archive(artifact_id, context.run_id):
        return ""
    words = {"language": context.language}
    if artifact_id == archive_prefix(context.run_id):
        return t(words, "kernel_archive_catalogue_next_preview" if args.get("cursor") else "kernel_archive_catalogue_preview")
    offset = args.get("offset")
    if type(offset) is int and offset >= 0:
        # The tool uses zero-based offsets; the reader sees one-based positions.
        return t(words, "kernel_archive_range_preview", position=reader_position(offset, context.language))
    return t(words, "kernel_archive_read_preview")


CANVAS_READ = OperationSpec(
    operation_id="canvas.read",
    budget_purpose=BudgetPurpose.EXTRACTION,
    version=1,
    summary="Read one canvas document of the run's session whole, or the run's own archive in pages and windows.",
    input_model=CanvasReadInput,
    output_model=CanvasReadOutput,
    effect=Effect.READ,
    idempotent=True,
    execution_kind=ExecutionKind.INLINE,
    approval=_GATED_IN_STRICT,
    handler=_read,
    presentation=Presentation(
        label_key="agent.tools.readCanvas", icon_key=IconKey.CANVAS, preview=_canvas_preview, artifact_arg="artifact_id",
        target_args=(("artifact_id", TargetKind.CANVAS_DOCUMENT),),
    ),
    model_tool=READ_CANVAS_TOOL,
    source_kind=None,
    counts_source_use=False,
)
"""Reads only; the kernel hands a document's evidence to the run and keeps the receipt of an archive read."""


def build_manifest() -> PluginManifest:
    """The canvas plugin; its documents come from the segment's artifact port, its archive from the archive port."""
    return PluginManifest(
        plugin_id=PLUGIN_ID,
        version=__display_version__,
        contract_version=PLUGIN_CONTRACT_VERSION,
        namespaces=("canvas",),
        requires=REQUIRES,
        operations=(CANVAS_WRITE, CANVAS_READ),
    )


FACTORY = PluginFactory(plugin_id=PLUGIN_ID, requires=REQUIRES, build=lambda ports: build_manifest())
