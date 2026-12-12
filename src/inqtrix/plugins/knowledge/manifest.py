"""The manifest of the knowledge plugin.

The approval card of a search or a document read names the collections the run may reach.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, create_model

from inqtrix.harness.contracts.evidence import SourceKind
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
    ToolCallView,
    TrustedArtifact,
)
from inqtrix.harness.contracts.plugins import (
    PLUGIN_CONTRACT_VERSION,
    PluginFactory,
    PluginManifest,
)
from inqtrix.harness.contracts.model_args import plain_args_model
from inqtrix.i18n import document_window_preview, t_count
from inqtrix.plugins.knowledge.operations import (
    CollectionsListInput,
    CollectionsListOutput,
    DocumentCiteInput,
    DocumentCiteOutput,
    DocumentReadInput,
    DocumentReadOutput,
    KnowledgeSearchInput,
    KnowledgeSearchOutput,
    as_operation,
    build_handlers,
)
from inqtrix.version import __display_version__

PLUGIN_ID = "knowledge"
REQUIRES = ("knowledge", "segment_host")

def _document_preview(args: Mapping[str, object], context: PreviewContext) -> str:
    """Describe a read window of a project document without its identifiers."""
    return document_window_preview(
        args.get("offset"), comments_next=bool(args.get("comments_cursor")), language=context.language
    )


def _cite_preview(args: Mapping[str, object], context: PreviewContext) -> str:
    """Describe a citation by the window it cites from and its passage count.

    The window reads like the read that brought the text in; the document id, the
    version and the passages themselves stay in the protected content capture.
    """
    passages = args.get("passages")
    count = len(passages) if isinstance(passages, list) else 0
    window = document_window_preview(args.get("window_start"), comments_next=False, language=context.language)
    return t_count({"language": context.language}, "kernel_cite_passages_preview", count, window=window)


_FREE = ApprovalRule(
    strict=GateMode.FREE, balanced=GateMode.FREE, autonomous=GateMode.FREE
)
_GATED_IN_STRICT = ApprovalRule(
    strict=GateMode.GATE, balanced=GateMode.FREE, autonomous=GateMode.FREE
)


def _search_consented(call: ToolCallView, state: GateState) -> bool:
    """Whether the user already consented to this search of the project knowledge.

    Two acts of the user count: the boundary the user picked for the run, and a grant of the
    tool for the run. The pick is no argument of the call: the rule reads it from the segment,
    so the model cannot repeat it in its arguments. Collection ids the model sets itself are no consent: they can name every
    collection of the boundary, which searches as much as the sweep over everything visible.
    """
    return state.knowledge_scope_picked or call.name in state.granted_tools


_SEARCH_GATE = ApprovalRule(
    strict=GateMode.GATE,
    balanced=GateMode.GATE_UNLESS_GRANTED,
    autonomous=GateMode.FREE,
    consented=_search_consented,
    # A search the user scoped stays without a question: a path the user can trigger ungated.
    user_conditional=True,
)
_KNOWLEDGE_SCOPE = frozenset({"knowledge_scope"})


KNOWLEDGE_SEARCH_DESCRIPTION = """Search the user's knowledge base (internal documents).

        Use this tool for facts from the stored project documents. WITHOUT
        collection_ids you search exactly the collections this run has
        released (the list "Knowledge collections released for this run"
        in your assignment) - not necessarily everything that exists in
        the project. With collection_ids you narrow within this release.

        Args:
            query: The search query in natural language.
            collection_ids: Optional collection ids to narrow the search.
            top_k: Number of hits (1-20).

        Returns:
            The most relevant text excerpts with document titles and ids."""
"""What the model reads of the knowledge search, word for word as before the tool was generated."""

KnowledgeSearchArgs = create_model(
    "search_project_knowledge",
    query=(str, ...),
    collection_ids=(list[str] | None, None),
    top_k=(int, 8),
)
"""The arguments the model sees: the query, an optional narrowing and the number of hits."""


def _search_input(args: BaseModel) -> KnowledgeSearchInput:
    """The search the host runs: no narrowing is the run's release, and the number of hits stays in 1 to 20."""
    return KnowledgeSearchInput(
        query=args.query,
        collection_ids=list(args.collection_ids or []),
        top_k=max(1, min(int(args.top_k), 20)),
    )


KNOWLEDGE_SEARCH_GUIDANCE = (
    "{tool:knowledge.search} for internal knowledge; never cite a search hit's label for text its "
    "excerpt does not contain."
)
"""What the kernel's system prompt says of the tool, among the notes of the tools a run has."""

KNOWLEDGE_SEARCH_TOOL = ModelToolSpec(
    name="search_project_knowledge",
    description=KNOWLEDGE_SEARCH_DESCRIPTION,
    prompt_guidance=KNOWLEDGE_SEARCH_GUIDANCE,
    args_model=KnowledgeSearchArgs,
    to_input=_search_input,
    skill_restrictable=True,
    trusted_artifacts=frozenset({TrustedArtifact.MATERIAL_DEPENDENCIES}),
)


READ_PROJECT_DOCUMENT_GUIDANCE = (
    "{tool:knowledge.document.read} for the full text of a hit. Its text carries no evidence label: "
    "to cite it, pass the exact passages to {tool:knowledge.document.cite} and cite only the label it "
    "returns for each."
)
"""What the kernel's system prompt says of the tool, among the notes of the tools a run has."""


READ_PROJECT_DOCUMENT_DESCRIPTION = """Read a versioned text window from a knowledge document.

        Use this tool when search hits are not enough and you need the
        context of one specific document.

        Args:
            document_id: The document id from a search hit.
            offset: Unicode character position from the next-read arguments.
            content_hash: Fingerprint returned by the previous window.
            version: Exact source version returned by the previous window.
            max_chars: Maximum text characters to transfer in this window.

        Returns:
            Title, original text range and exact continuation arguments.
            Follow the continuation when more context is needed; a partial
            window is not the complete document."""
"""What the model reads of the document reader, word for word as before the tool was generated."""

_READ_ARGS = ("document_id", "offset", "content_hash", "version", "max_chars")
"""The arguments the model sees, in the order it always saw them."""

CITE_DOCUMENT_PASSAGES_DESCRIPTION = """Make passages you read with read_project_document citable.

        Text from read_project_document carries no evidence label. Pass the
        exact passages you want to cite, copied verbatim from ONE window you
        read, with the source version and text range that window named; each
        accepted passage returns the evidence label to cite.

        Args:
            document_id: The document id of the window.
            version: The window's source version.
            window_start: The start of the window's text range.
            window_end: The end of the window's text range.
            passages: Verbatim passages of that window, each at least three
                words and at most 1200 characters.

        Returns:
            Per passage, numbered in the given order, its evidence label and
            reference_id, or why it cannot be cited."""
"""What the model reads of the citation tool, word for word as before the tool was generated."""

CiteDocumentPassagesArgs = create_model(
    "cite_document_passages",
    document_id=(str, ...),
    version=(str, ...),
    window_start=(int, ...),
    window_end=(int, ...),
    passages=(list[str], ...),
)
"""The arguments the model sees: one window it read and the passages it copied; the kernel builds the quotes."""


def build_manifest(knowledge: Any, segment_host: Any) -> PluginManifest:
    """The knowledge plugin over the service *knowledge*; *segment_host* names the reader."""
    handlers = build_handlers(knowledge, segment_host)
    return PluginManifest(
        plugin_id=PLUGIN_ID,
        version=__display_version__,
        contract_version=PLUGIN_CONTRACT_VERSION,
        namespaces=("knowledge",),
        requires=REQUIRES,
        operations=(
            OperationSpec(
                operation_id="knowledge.collections.list",
                version=1,
                summary="List the knowledge collections the caller can see.",
                input_model=CollectionsListInput,
                output_model=CollectionsListOutput,
                effect=Effect.READ,
                idempotent=True,
                execution_kind=ExecutionKind.INLINE,
                approval=_FREE,
                handler=as_operation(handlers["knowledge.collections.list"]),
                presentation=Presentation(
                    label_key="agent.activityOperations.knowledgeCollectionsSummary",
                    icon_key=IconKey.KNOWLEDGE,
                ),
                source_kind=None,
            ),
            OperationSpec(
                operation_id="knowledge.search",
                version=1,
                summary=(
                    "Search project knowledge collections; requested collections "
                    "must all be visible (strict)."
                ),
                input_model=KnowledgeSearchInput,
                output_model=KnowledgeSearchOutput,
                effect=Effect.READ,
                idempotent=True,
                execution_kind=ExecutionKind.INLINE,
                approval=_SEARCH_GATE,
                handler=as_operation(handlers["knowledge.search"]),
                presentation=Presentation(
                    label_key="agent.tools.knowledgeSearch",
                    icon_key=IconKey.KNOWLEDGE,
                    gate_title_key="agent.timeline.gateKnowledgeTitle",
                    gate_hint_key="agent.timeline.gateKnowledgeHint",
                    approval_row="knowledge_search",
                    gate_context=_KNOWLEDGE_SCOPE,
                ),
                source_kind=SourceKind.KNOWLEDGE,
                model_tool=KNOWLEDGE_SEARCH_TOOL,
            ),
            OperationSpec(
                operation_id="knowledge.document.read",
                version=1,
                summary="Read one knowledge document's full text and provenance.",
                input_model=DocumentReadInput,
                output_model=DocumentReadOutput,
                effect=Effect.READ,
                idempotent=True,
                execution_kind=ExecutionKind.INLINE,
                approval=_GATED_IN_STRICT,
                handler=as_operation(handlers["knowledge.document.read"]),
                presentation=Presentation(
                    label_key="agent.tools.readProjectDocument",
                    icon_key=IconKey.KNOWLEDGE,
                    gate_context=_KNOWLEDGE_SCOPE,
                    preview=_document_preview,
                    target_args=("document_id",),
                ),
                source_kind=SourceKind.KNOWLEDGE,
                model_tool=ModelToolSpec(
                    name="read_project_document",
                    description=READ_PROJECT_DOCUMENT_DESCRIPTION,
                    prompt_guidance=READ_PROJECT_DOCUMENT_GUIDANCE,
                    args_model=plain_args_model("read_project_document", DocumentReadInput, _READ_ARGS),
                    skill_restrictable=True,
                    trusted_artifacts=frozenset({TrustedArtifact.MATERIAL_DEPENDENCIES}),
                ),
            ),
            # A citation labels text the run already read: it reaches no new source.
            OperationSpec(
                operation_id="knowledge.document.cite",
                version=1,
                summary=(
                    "Map verbatim quotes from windows of one pinned document "
                    "version to verified chunk evidence."
                ),
                input_model=DocumentCiteInput,
                output_model=DocumentCiteOutput,
                effect=Effect.READ,
                idempotent=True,
                execution_kind=ExecutionKind.INLINE,
                approval=_FREE,
                handler=as_operation(handlers["knowledge.document.cite"]),
                presentation=Presentation(
                    label_key="agent.tools.citeDocumentPassages", icon_key=IconKey.KNOWLEDGE, preview=_cite_preview
                ),
                source_kind=SourceKind.KNOWLEDGE,
                counts_source_use=False,
                model_tool=ModelToolSpec(
                    name="cite_document_passages",
                    description=CITE_DOCUMENT_PASSAGES_DESCRIPTION,
                    args_model=CiteDocumentPassagesArgs,
                    # Citing is part of reading: a skill that lets the run read lets it cite.
                    skill_check_as="read_project_document",
                    trusted_artifacts=frozenset({TrustedArtifact.MATERIAL_DEPENDENCIES}),
                ),
            ),
        ),
    )


FACTORY = PluginFactory(
    plugin_id=PLUGIN_ID,
    requires=REQUIRES,
    build=lambda ports: build_manifest(ports.knowledge, ports.segment_host),
)
