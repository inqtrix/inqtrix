"""The manifest of the editor plugin.

The model reads a document and searches it through the tools its two readers declare; what the kernel still checks and records around them,
it does through its host. A proposal to a document changes nothing until the
person accepts it in the editor, change by change: that acceptance is the
review, so only the strict mode asks before a proposal as well.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, create_model

from inqtrix.harness.contracts.budget import BudgetPurpose
from inqtrix.harness.contracts.operations import (
    ApprovalRule,
    Effect,
    ExecutionKind,
    GateMode,
    GateState,
    IconKey,
    ModelToolSpec,
    OperationSpec,
    Presentation,
    PreviewContext,
    TargetKind,
    ToolCallView,
    TrustedArtifact,
)
from inqtrix.harness.contracts.plugins import (
    PLUGIN_CONTRACT_VERSION,
    PluginFactory,
    PluginManifest,
)
from inqtrix.harness.contracts.model_args import plain_args_model
from inqtrix.i18n import document_window_preview
from inqtrix.plugins.editor.operations import (
    DocumentContextInput,
    DocumentContextOutput,
    EditorDocumentSearchInput,
    EditorDocumentSearchOutput,
    PatchProposeInput,
    PatchProposeOutput,
    as_operation,
    build_document_handlers,
    build_patch_handlers,
)
from inqtrix.version import __display_version__

PLUGIN_ID = "editor"
REQUIRES = ("editor_documents", "editor_patches")

def _document_preview(args: Mapping[str, object], context: PreviewContext) -> str:
    """Describe a read window of an editor document, or the next page of its comments, without its identifiers."""
    return document_window_preview(
        args.get("offset"), comments_next=bool(args.get("comments_cursor")), language=context.language
    )


_GATED_IN_STRICT = ApprovalRule(
    strict=GateMode.GATE, balanced=GateMode.FREE, autonomous=GateMode.FREE
)


def _proposal_needs_review(call: ToolCallView, state: GateState) -> bool:
    """Condition of the editor write's question in the strict mode: every proposal asks but one the tool refuses.

    A document the run last read in collaboration mode accepts no proposal of the agent, and
    the tool refuses such a call without effect. A card for it would park an approval whose
    approve does nothing and whose edit cannot change that. Every other call asks: an unread
    document, one read in another mode, and a call without a valid ``document_id``.
    """
    document_id = call.args.get("document_id")
    return not (isinstance(document_id, str) and document_id in state.collaboration_documents)


_PROPOSAL_GATE = ApprovalRule(
    strict=GateMode.GATE,
    balanced=GateMode.FREE,
    autonomous=GateMode.FREE,
    when=_proposal_needs_review,
)


READ_EDITOR_DOCUMENT_DESCRIPTION = """Read a versioned editor text window and a page of comments.

        Mandatory BEFORE every propose_editor_patch: read first, then
        propose — a proposal without a prior read is rejected. The
        output names the current revision; when proposing, the server
        checks it against the then-current state. The output also names
        the document's content_mode: a document in collaboration mode
        accepts no proposal, so describe the change in your answer
        instead. Follow the exact next-read arguments for more text;
        search_editor_document locates exact anchors anywhere in the
        document. Comment pages have a separate continuation.

        Args:
            document_id: The editor document.
            offset: Unicode text offset from the prior window.
            content_hash: Original text fingerprint, required for continuation.
            version: Source version, required for continuation.
            max_chars: Text characters to transfer in this window.
            include_comments: Include a current comment page.
            comments_cursor: Cursor for the next comment page.
            comment_limit: Maximum comments in one page.

        Returns:
            Title, revision, content (delimited as data) and the open
            comments of the document."""
"""What the model reads of the document reader, word for word as before the tool was generated."""

SEARCH_EDITOR_DOCUMENT_DESCRIPTION = """Find exact anchors in an editor document.

        The search is whitespace-tolerant (line breaks and multiple
        spaces in the search text do not matter) but delivers per hit
        the BYTE-EXACT original Markdown excerpt as the ``find``
        candidate plus original context as quote_before/quote_after
        candidates — take these values over unchanged into
        propose_editor_patch, then the server anchors exactly. The result
        names the document's content_mode: a document in collaboration
        mode accepts no proposal, so describe the change in your answer
        instead. Limits: search text at most 300 characters; at most 5
        hits are shown, further ones have exact next-search arguments.
        Counts apply to the part at or after offset; the version is
        checked on every continuation.

        Args:
            document_id: The editor document.
            query: The text to find (2 to 300 characters).
            offset: Original character offset from the prior search page.
            content_hash: Fingerprint from the prior search page.
            version: Source version from the prior search page.
            max_matches: Matches to return on this page.

        Returns:
            Hit list with exact find/quote candidates and the current
            revision."""
"""What the model reads of the anchor search, word for word as before the tool was generated."""

PROPOSE_EDITOR_PATCH_DESCRIPTION = """Propose changes to one of the user's editor documents.

        The proposal is NEVER applied directly — the user reviews it as
        a tracked change in the editor. Prerequisite: you have read the
        document in THIS run with read_editor_document or
        search_editor_document — unread targets are rejected, and if
        the document changed in the meantime the proposal is refused
        with a revision conflict (then read again). A document whose
        read result says content_mode: collaboration accepts no
        proposal: do not call this tool for it, describe the change in
        your answer instead. Every change is an anchored edit object
        with the fields: position (replace | before | after | append),
        find (the text to replace/anchor on, exactly as in the
        document), text (new text), optional quote_before/quote_after
        (anchor context) and note (reason).

        Args:
            document_id: The target document in the editor.
            edits: List of anchored edit objects (at least one).
            summary: One sentence on what the patch does as a whole.

        Returns:
            Patch id and status of the proposal, or the tool error that
            refused it."""
"""What the model reads of the proposal tool, word for word as before the tool was generated."""

PROPOSE_EDITOR_PATCH_GUIDANCE = (
    "Changes to the user's editor documents you propose exclusively via {tool:editor.patch.propose} — "
    "they are never applied directly, the user reviews them in the editor. Before that you ALWAYS "
    "read the document in this run: {tool:editor.document.read} for the full text, "
    "{tool:editor.document.search} for byte-exact anchors (take over its find/quote candidates "
    "unchanged) — a proposal without a prior read is rejected, and after a revision conflict you read "
    "again. A document whose read result names content_mode: collaboration accepts no proposal: you "
    "describe the change in your answer instead of calling {tool:editor.patch.propose}."
)
"""What the kernel's system prompt says of the tool, among the notes of the tools a run has."""

PROPOSE_EDITOR_PATCH_TOOL = ModelToolSpec(
    name="propose_editor_patch",
    description=PROPOSE_EDITOR_PATCH_DESCRIPTION,
    prompt_guidance=PROPOSE_EDITOR_PATCH_GUIDANCE,
    args_model=create_model(
        "propose_editor_patch",
        document_id=(str, ...),
        edits=(list[dict[str, Any]], ...),
        summary=(str, ""),
    ),
    skill_restrictable=True,
    trusted_artifacts=frozenset({TrustedArtifact.MATERIAL_DEPENDENCIES}),
)
"""The model sends the document, its anchored edits and a summary; the kernel adds the revision it read."""

_READER_ARTIFACTS = frozenset({TrustedArtifact.MATERIAL_DEPENDENCIES, TrustedArtifact.EDITOR_READ_RECEIPT})
"""A reader's message carries the document it read and the marker of the revision it saw."""

_READ_ARGS = ("document_id", "offset", "content_hash", "version", "max_chars", "include_comments", "comments_cursor",
              "comment_limit")
_SEARCH_ARGS = ("document_id", "query", "offset", "content_hash", "version", "max_matches")
"""The arguments the model sees, in the order it always saw them."""


def _reader_tool(name: str, description: str, input_model: type[BaseModel], fields: tuple[str, ...]) -> ModelToolSpec:
    """The model tool of one reader: the arguments of its input, with the input's defaults and without its bounds."""
    return ModelToolSpec(
        name=name,
        description=description,
        args_model=plain_args_model(name, input_model, fields),
        skill_restrictable=True,
        trusted_artifacts=_READER_ARTIFACTS,
    )


def build_manifest(editor_documents: Any, editor_patches: Any) -> PluginManifest:
    """The editor plugin over its two services; the segment's host names the reader."""
    handlers = {
        **build_document_handlers(editor_documents),
        **build_patch_handlers(editor_patches),
    }
    return PluginManifest(
        plugin_id=PLUGIN_ID,
        version=__display_version__,
        contract_version=PLUGIN_CONTRACT_VERSION,
        namespaces=("editor",),
        requires=REQUIRES,
        operations=(
            OperationSpec(
                operation_id="editor.document.read",
                budget_purpose=BudgetPurpose.EXTRACTION,
                version=1,
                summary="Read one editor document with its comments as context.",
                input_model=DocumentContextInput,
                output_model=DocumentContextOutput,
                effect=Effect.READ,
                idempotent=True,
                execution_kind=ExecutionKind.INLINE,
                approval=_GATED_IN_STRICT,
                handler=as_operation(handlers["editor.document.read"]),
                presentation=Presentation(
                    label_key="agent.tools.readEditorDocument", icon_key=IconKey.DOCUMENT, preview=_document_preview,
                    target_args=(("document_id", TargetKind.EDITOR_DOCUMENT),), phase_hint="read_evidence",
                ),
                source_kind=None,
                model_tool=_reader_tool(
                    "read_editor_document", READ_EDITOR_DOCUMENT_DESCRIPTION, DocumentContextInput, _READ_ARGS,
                ),
            ),
            OperationSpec(
                operation_id="editor.document.search",
                budget_purpose=BudgetPurpose.SEARCH,
                version=1,
                summary="Find exact, versioned anchors across an editor document.",
                input_model=EditorDocumentSearchInput,
                output_model=EditorDocumentSearchOutput,
                effect=Effect.READ,
                idempotent=True,
                execution_kind=ExecutionKind.INLINE,
                approval=_GATED_IN_STRICT,
                handler=as_operation(handlers["editor.document.search"]),
                presentation=Presentation(
                    label_key="agent.tools.searchEditorDocument", icon_key=IconKey.DOCUMENT,
                    target_args=(("document_id", TargetKind.EDITOR_DOCUMENT),), phase_hint="research",
                ),
                source_kind=None,
                model_tool=_reader_tool(
                    "search_editor_document", SEARCH_EDITOR_DOCUMENT_DESCRIPTION, EditorDocumentSearchInput,
                    _SEARCH_ARGS,
                ),
            ),
            OperationSpec(
                operation_id="editor.patch.propose",
                budget_purpose=BudgetPurpose.AGENT_TURN,
                version=1,
                summary="Propose anchored edits against one editor document.",
                input_model=PatchProposeInput,
                output_model=PatchProposeOutput,
                effect=Effect.WRITE,
                idempotent=False,
                execution_kind=ExecutionKind.INLINE,
                approval=_PROPOSAL_GATE,
                handler=as_operation(handlers["editor.patch.propose"]),
                presentation=Presentation(
                    label_key="agent.tools.proposeEditorPatch",
                    icon_key=IconKey.DOCUMENT,
                    gate_title_key="agent.timeline.gatePatchTitle",
                    approval_row="editor_patch",
                    target_args=(("document_id", TargetKind.EDITOR_DOCUMENT),),
                ),
                source_kind=None,
                model_tool=PROPOSE_EDITOR_PATCH_TOOL,
            ),
        ),
    )


FACTORY = PluginFactory(
    plugin_id=PLUGIN_ID,
    requires=REQUIRES,
    build=lambda ports: build_manifest(ports.editor_documents, ports.editor_patches),
)
