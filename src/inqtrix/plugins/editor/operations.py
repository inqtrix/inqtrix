"""The editor plugin's operations: document context and search (read), patch proposal (write).

The read operation bundles a document with its comments; the write operation
(``editor.patch.propose``) is a THIN wrapper over
:class:`~inqtrix.services.editor_patch_service.EditorPatchService` —
proposals created through it always carry ``source='agent'`` and the run
attribution from the segment's context. A proposal is applied by the user in
the editor, never through an operation.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.errors import OperationError
from inqtrix.harness.contracts.operations import HandlerContext, InvocationStatus, OperationHandler, OperationResult
from inqtrix.harness.contracts.ports import SegmentHost
from inqtrix.harness.contracts.sources import MaterialReadInput, MaterialReadOutput, read_material_window
from inqtrix.pagination import decode_cursor
from inqtrix.project.editor_patch_ports import PatchRevisionConflict
from inqtrix.project.editor_ports import (
    COLLABORATION_DOCUMENT_CODE,
    COLLABORATION_DOCUMENT_NOTICE,
    EDITOR_CONTEXT_COMMENT_PAGE_SIZE,
    DocumentNotFound,
)
from inqtrix.project.editor_search import EDITOR_SEARCH_MAX_MATCHES, EDITOR_SEARCH_QUERY_MAX, find_editor_anchors
from inqtrix.services.editor_patch_service import (
    CollaborationDocumentProposalRefused,
    EditorPatchValidationError,
)
from inqtrix.services.editor_persistence_service import (
    COLLABORATION_PROJECTION_UNAVAILABLE_TEXT,
    CollaborationProjectionUnavailable,
)

if TYPE_CHECKING:
    from inqtrix.services.editor_patch_service import EditorPatchService
    from inqtrix.services.editor_persistence_service import (
        EditorPersistenceService,
    )

_PROJECTION_UNAVAILABLE_CODE = "editor.collaboration_projection_unavailable"
"""Failure code of an editor operation whose document has no current
collaboration projection (:class:`CollaborationProjectionUnavailable`)."""


class DocumentContextInput(MaterialReadInput):
    document_id: str = Field(..., min_length=1)
    include_comments: bool = True
    comments_cursor: str = Field(default="", max_length=4096)
    comment_limit: StrictInt = Field(default=EDITOR_CONTEXT_COMMENT_PAGE_SIZE, ge=1, le=EDITOR_CONTEXT_COMMENT_PAGE_SIZE)


class EditorCommentView(BaseModel):
    id: str
    comment_markdown: str
    kind: str
    status: str


class DocumentContextOutput(MaterialReadOutput):
    id: str
    title: str
    content_markdown: str
    revision: int
    content_mode: str
    comments: list[EditorCommentView]
    comments_included: bool
    next_comments: dict | None


class EditorDocumentSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_id: str = Field(min_length=1)
    query: str = Field(min_length=2, max_length=EDITOR_SEARCH_QUERY_MAX)
    offset: StrictInt = Field(default=0, ge=0)
    version: str = ""
    content_hash: str = ""
    max_matches: StrictInt = Field(default=EDITOR_SEARCH_MAX_MATCHES, ge=1, le=EDITOR_SEARCH_MAX_MATCHES)


class EditorDocumentSearchOutput(BaseModel):
    representation: str = "editor_anchor_matches"
    id: str
    title: str
    revision: int
    content_mode: str
    version: str
    content_hash: str
    matches: list[dict]
    total: int
    offset: int
    end: int
    total_chars: int
    next_search: dict | None


def _editor_version_prefix(document) -> str:
    return f"{document.revision}:{document.metadata_revision}:{document.collaboration_generation}:{document.projection_sequence}"


async def _readable_for_the_other_subjects(
    document_id: str,
    ctx: ExecutionContext,
    host: SegmentHost,
    read: Callable[..., Awaitable[Any]],
) -> None:
    """Where another editor continues the run, a document without a pinned target must be readable for the owner too.

    A pinned target is rechecked for both subjects at every safepoint; any other
    document is checked here, when it is read, searched or proposed to. A
    refusal reads like an unknown document. *read* is called only for a second
    subject, so a segment with one subject reads nothing extra.
    """
    if ctx.pins.target_document_id:
        return
    subjects = host.subjects(ctx)
    if subjects is None:
        raise OperationError.domain("editor.document_not_found", "Document not found.", http_status=404)
    for visible_to in subjects[1:]:
        try:
            await read(document_id, visible_to=visible_to)
        except DocumentNotFound as exc:
            raise OperationError.domain("editor.document_not_found", "Document not found.", http_status=404) from exc


def build_document_handlers(
    service: "EditorPersistenceService",
    host: SegmentHost,
) -> dict[str, Callable[[Any, ExecutionContext], Awaitable[BaseModel]]]:
    """The handlers of the two document readers over *service*, by operation; *host* names the reader."""

    async def _read_context(
        payload: DocumentContextInput, ctx: ExecutionContext
    ) -> DocumentContextOutput:
        if ctx.pins.target_document_id and ctx.pins.target_document_id != payload.document_id:
            raise OperationError.domain("editor.wrong_target", "The assignment targets a different editor document.")
        if payload.comments_cursor and (not payload.version or not payload.content_hash):
            raise OperationError.domain("context.invalid_read", "A comment continuation requires the document version and content fingerprint.")
        try:
            after = decode_cursor(payload.comments_cursor) if payload.comments_cursor else None
        except ValueError as exc:
            raise OperationError.domain("context.invalid_read", "Invalid comment cursor.") from exc
        await _readable_for_the_other_subjects(
            payload.document_id, ctx, host,
            lambda document_id, *, visible_to: service.get_document(document_id, visible_to=visible_to),
        )
        try:
            document, comments, cursor = await service.get_document_context(
                payload.document_id,
                visible_to=host.visible_to(ctx),
                comment_limit=payload.comment_limit,
                comment_after=after,
                include_comments=payload.include_comments,
            )
        except DocumentNotFound as exc:
            raise OperationError.domain(
                "editor.document_not_found",
                "Document not found.",
                http_status=404,
            ) from exc
        except CollaborationProjectionUnavailable as exc:
            raise OperationError.domain(
                _PROJECTION_UNAVAILABLE_CODE,
                COLLABORATION_PROJECTION_UNAVAILABLE_TEXT,
                http_status=503,
            ) from exc
        text, window = read_material_window(
            document.content_markdown,
            _editor_version_prefix(document),
            payload,
        )
        if window.next_read is not None:
            window.next_read["include_comments"] = False
            window.next_read["comments_cursor"] = ""
        result = DocumentContextOutput(
            id=document.id,
            title=document.title,
            content_markdown=text,
            revision=document.revision,
            content_mode=document.content_mode,
            comments=[
                EditorCommentView(
                    id=comment.id,
                    comment_markdown=comment.comment_markdown,
                    kind=comment.kind,
                    status=comment.status,
                )
                for comment in comments
            ],
            window=window,
            representation="editor_markdown",
            comments_included=payload.include_comments,
            next_comments={**payload.model_dump(), "version": window.version,
                           "content_hash": window.content_hash, "comments_cursor": cursor}
            if cursor else None,
        )
        return result

    async def _search(payload: EditorDocumentSearchInput, ctx: ExecutionContext) -> EditorDocumentSearchOutput:
        if ctx.pins.target_document_id and ctx.pins.target_document_id != payload.document_id:
            raise OperationError.domain("editor.wrong_target", "The assignment targets a different editor document.")
        if len(payload.query.strip()) < 2:
            raise OperationError.domain("editor.search_query_invalid", "The search text needs at least two characters.")
        await _readable_for_the_other_subjects(
            payload.document_id, ctx, host,
            lambda document_id, *, visible_to: service.get_document(document_id, visible_to=visible_to),
        )
        try:
            document = await service.get_document_for_ai(payload.document_id, visible_to=host.visible_to(ctx))
        except DocumentNotFound as exc:
            raise OperationError.domain("editor.document_not_found", "Document not found.", http_status=404) from exc
        except CollaborationProjectionUnavailable as exc:
            raise OperationError.domain(_PROJECTION_UNAVAILABLE_CODE, COLLABORATION_PROJECTION_UNAVAILABLE_TEXT, http_status=503) from exc
        _, window = read_material_window(document.content_markdown, _editor_version_prefix(document), MaterialReadInput(
            offset=payload.offset, version=payload.version, content_hash=payload.content_hash, max_chars=1,
        ))
        matches, total = find_editor_anchors(document.content_markdown, payload.query, offset=payload.offset, limit=payload.max_matches)
        result = EditorDocumentSearchOutput(
            id=document.id, title=document.title, revision=document.revision,
            content_mode=document.content_mode,
            version=window.version, content_hash=window.content_hash,
            matches=matches, total=total, offset=payload.offset,
            end=len(document.content_markdown), total_chars=len(document.content_markdown),
            next_search={**payload.model_dump(), "offset": matches[-1]["offset"] + 1,
                         "version": window.version, "content_hash": window.content_hash}
            if total > len(matches) else None,
            representation="editor_anchor_matches",
        )
        return result

    return {"editor.document.read": _read_context, "editor.document.search": _search}


# -- patch lifecycle (write pair) ------------------------------------------- #


class PatchEditInput(BaseModel):
    """One anchored edit in the ``editor_instructions`` shape."""

    model_config = ConfigDict(extra="forbid")

    find: str = ""
    quote_before: str = ""
    quote_after: str = ""
    position: Literal["replace", "before", "after", "append"]
    text: str = ""
    note: str = ""


class PatchProposeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: str = Field(..., min_length=1)
    edits: list[PatchEditInput] = Field(..., min_length=1)
    summary: str = ""
    expected_revision: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Document revision the caller read before proposing; "
            "a mismatch refuses the proposal with "
            "editor.patch_revision_conflict. None skips the pin."
        ),
    )


class PatchProposeOutput(BaseModel):
    patch_id: str
    document_id: str
    status: str
    edit_count: int
    revision_before: int


def _caller_user_id(principal: Any) -> uuid.UUID | None:
    """Return the canonical caller ID used by scoped persistence surfaces."""
    if principal is not None and principal.kind in ("oidc_session", "pat"):
        return principal.user_id
    return None


def build_patch_handlers(
    service: "EditorPatchService",
    host: SegmentHost,
) -> dict[str, Callable[[Any, ExecutionContext], Awaitable[BaseModel]]]:
    """The handler of the patch proposal over *service*, by operation; *host* names the proposer.

    A thin wrapper only: the visibility rule and the revision snapshot live
    in the service.
    """

    async def _propose(
        payload: PatchProposeInput, ctx: ExecutionContext
    ) -> PatchProposeOutput:
        if ctx.pins.target_document_id and ctx.pins.target_document_id != payload.document_id:
            raise OperationError.domain("editor.wrong_target", "The assignment targets a different editor document.")
        await _readable_for_the_other_subjects(
            payload.document_id, ctx, host,
            lambda document_id, *, visible_to: service.assert_document_visible(document_id, visible_to=visible_to),
        )
        try:
            patch = await service.propose(
                document_id=payload.document_id,
                run_id=ctx.run_id,
                source="agent",
                edits=[edit.model_dump() for edit in payload.edits],
                summary=payload.summary,
                warnings=[],
                created_by_user_id=_caller_user_id(host.principal(ctx)),
                visible_to=host.visible_to(ctx),
                principal=host.principal(ctx),
                expected_revision=payload.expected_revision,
            )
        except DocumentNotFound as exc:
            raise OperationError.domain(
                "editor.document_not_found",
                "Document not found.",
                http_status=404,
            ) from exc
        except CollaborationDocumentProposalRefused as exc:
            raise OperationError.domain(
                COLLABORATION_DOCUMENT_CODE,
                COLLABORATION_DOCUMENT_NOTICE,
                http_status=409,
            ) from exc
        except CollaborationProjectionUnavailable as exc:
            raise OperationError.domain(
                _PROJECTION_UNAVAILABLE_CODE,
                COLLABORATION_PROJECTION_UNAVAILABLE_TEXT,
                http_status=503,
            ) from exc
        except EditorPatchValidationError as exc:
            raise OperationError.domain(
                "editor.patch_invalid",
                str(exc),
                http_status=400,
            ) from exc
        except PatchRevisionConflict as exc:
            # A proposal pinned to a stale read must fail loudly, never
            # anchor against text the proposer has not seen.
            raise OperationError.domain(
                "editor.patch_revision_conflict",
                f'The document changed in the meantime (current revision {exc.current_revision}). Read it again before proposing changes.',
                http_status=409,
            ) from exc
        return PatchProposeOutput(
            patch_id=patch.patch_id,
            document_id=patch.document_id,
            status=patch.status,
            edit_count=len(patch.edits),
            revision_before=patch.revision_before,
        )

    return {"editor.patch.propose": _propose}


def as_operation(handler: Callable[[Any, ExecutionContext], Awaitable[BaseModel]]) -> OperationHandler:
    """*handler* as an operation: it answers from the segment's context, and the tool renders its output for the model."""

    async def run(payload: BaseModel, call: HandlerContext) -> OperationResult:
        return OperationResult(status=InvocationStatus.COMPLETED, output=await handler(payload, call.ctx), model_text="")

    return run
