"""What the kernel still does around the knowledge plugin's operations.

The text of a search with its notices, its hits registered as evidence; the text of a read
window of a project document; and the citation of passages, only of a window this run read.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from inqtrix.agents.kernel.deps import KernelDeps, named_tools
from inqtrix.agents.kernel.projections.common import (
    _fail_call,
    _coverage_artifact,
    _fail_unless_released,
    _knowledge_material,
    _material_window_note,
    _offload_bulky_result,
    _evidence_ids,
    _ref_note,
    _window_coverage,
)
from inqtrix.knowledge.retrieval_warnings import (
    collect_search_notices,
    knowledge_run_entries,
    notice_family,
    notice_severity,
    search_notice_lines,
)
from inqtrix.quote_limits import CITE_QUOTE_CHARS_MAX, CITE_QUOTE_MIN_WORDS, CITE_QUOTES_MAX
from inqtrix.harness.contracts.untrusted_content import (
    neutralize_fence_delimiters as _neutralize,
    untrusted_fence as _untrusted_fence,
)


def _window_was_read(deps: KernelDeps, document_id: str, version: str, start: int, end: int) -> bool:
    """Whether this run transferred ``[start, end)`` of the document version.

    The run's coverage ledger is the record of what readers actually
    transferred (:class:`~inqtrix.agents.context_sources.SourceCoverageLedger`);
    one read range must hold the whole window.
    """
    if not 0 <= start < end:
        return False
    for entry in deps.source_coverage.entries():
        if (entry["kind"], entry["source_id"], entry["version"]) == (
            "knowledge_document", document_id, version,
        ):
            return any(first <= start and end <= last for first, last in entry["read_ranges"])
    return False


_CITE_REFUSALS: dict[str, str] = {
    "too_short": f"too short (at least {CITE_QUOTE_MIN_WORDS} words).",
    "not_in_window": (
        "not verbatim in that window; copy the exact text of the window, "
        "or cite it with the window it stands in."
    ),
    "spans_chunks": (
        "it crosses a section boundary of the document; cite a passage within one section."
    ),
    "chunk_unverified": (
        "no verified section of the document holds it; it cannot be cited, name it as a limit."
    ),
    "chunk_stale": (
        "the stored sections belong to another version of the document; read it again."
    ),
}
"""Why ``knowledge.document.cite`` did not cite a passage, as the model reads it."""


_KNOWLEDGE_OUTAGE_TEXT = (
    "Tool unavailable: {service} did not respond "
    "({detail_code}), so project knowledge "
    "cannot be searched in this run. Do not retry the search; "
    "say so plainly in the answer and continue with the "
    "sources the task allows."
)

KNOWLEDGE_OUTAGE_TEXTS = {
    "knowledge.store_unavailable": _KNOWLEDGE_OUTAGE_TEXT.format(
        service="the knowledge store", detail_code="knowledge.store_unavailable"
    ),
    "knowledge.embedding_unavailable": _KNOWLEDGE_OUTAGE_TEXT.format(
        service="the embedding service", detail_code="knowledge.embedding_unavailable"
    ),
}
"""What the model reads when a service the search needs does not answer: told once, plainly, with no retry loop."""


def _knowledge_search_note(stored_result: Mapping[str, Any]) -> str:
    """The notes of a knowledge child's search, for the model of its parent.

    A hit list the search cut short reads as complete unless the report
    says so. The notes come from the child's stored result, in the reader
    words of the notice contract (one sentence per code over the child's
    searches) and under the header of the agent's own knowledge search.
    """
    notices = collect_search_notices(
        [knowledge_run_entries(stored_result.get("knowledge_retrieval"))]
    )
    return _search_note_block(
        [f"- {line}" for line in search_notice_lines(notices, "en")],
        limited=any(notice.severity == "limit" for notice in notices),
    )


def _search_note_block(lines: list[str], *, limited: bool) -> str:
    """The notes of a knowledge search as one block of a tool text.

    Only a limit may claim the hit list is incomplete; a duplicate collapse
    reports protection and gets the neutral header. No lines, no block.
    """
    if not lines:
        return ""
    header = (
        "Search note – the hit list is no proof of completeness:"
        if limited
        else "Search note:"
    )
    return f"\n\n{header}\n" + "\n".join(lines)


async def knowledge_search_text(deps: KernelDeps, output: Any) -> tuple[str, dict[str, Any]]:
    """What the model reads of one search of project knowledge, and what the run counts of it.

    The kernel still does this for the tool generated from ``knowledge.search``: it counts the
    search and the use of the knowledge base, registers the hits as evidence with their labels,
    names an empty reach apart from an empty result, and keeps the hit documents as material.
    """
    deps.record_source_tool_use("knowledge")
    deps.knowledge_searches += 1
    # One line per family: only a degradation has pool and final
    # evidence counters; every other code counts its observations.
    warning_lines = [
        (
            f"- {warning.message} "
            f"(code {warning.code}; stage {warning.stage or 'retrieval'}; "
            f"candidates {warning.returned_candidate_pool}/"
            f"{warning.requested_candidate_pool}; final evidence "
            f"{warning.returned_hits}/{warning.final_top_k}; "
            f"final_complete="
            f"{'yes' if warning.final_evidence_complete else 'no'})"
            if notice_family(warning.code) == "degradation"
            else f"- {warning.message} (code {warning.code}; count {warning.count})"
        )
        for warning in getattr(output, "warnings", [])
    ]
    warning_block = _search_note_block(
        warning_lines,
        limited=any(
            notice_severity(str(getattr(warning, "code", "") or "")) == "limit"
            for warning in getattr(output, "warnings", [])
        ),
    )
    if not output.hits:
        # "nothing indexed" and "nothing matched" are
        # different answers and must read differently — the model
        # otherwise keeps rephrasing queries against an empty store.
        if any(
            getattr(warning, "code", "") == "knowledge.no_collections"
            for warning in getattr(output, "warnings", [])
        ):
            return (
                "This run has NO knowledge collection in reach — the "
                "knowledge base is empty or not released to you. "
                "Further searches change nothing about that; say so "
                "openly and use another source or ask for a collection.",
                {},
            )
        return (
            f"No hits in the knowledge base for: {output.query}"
            + warning_block,
            {},
        )
    raw_refs = [
        {
            "document_id": hit.document_id,
            "chunk_index": hit.chunk_index,
            "title": hit.document_title,
            "excerpt": hit.excerpt,
            "source_span": hit.source_span,
            "revision_id": hit.revision_id,
            "generation_id": hit.generation_id,
            "provenance_status": hit.provenance_status,
        }
        for hit in output.hits
    ]
    # Render from the REGISTERED (canonical) refs — only those carry
    # the citable K#-label the canvas contract validates against.
    registered = {
        str(ref.get("reference_id") or ""): ref
        for ref in await deps.register_references(raw_refs)
    }
    blocks = [
        (
            f"{hit.rank}. {_neutralize(hit.document_title)} "
            f"(document {hit.document_id}, section {hit.chunk_index})"
            f"\n{_ref_note(registered.get(deps.reference_id(ref), ref))}"
            f"\n{_untrusted_fence(hit.excerpt, 'knowledge-base')}"
        )
        for hit, ref in zip(output.hits, raw_refs, strict=True)
    ]
    ref_lines = "\n".join(
        f"- {_neutralize(hit.document_title)} — "
        f"{_ref_note(registered.get(deps.reference_id(ref), ref))}"
        for hit, ref in zip(output.hits, raw_refs, strict=True)
    )
    # A hit excerpt is document content: the transcript depends on
    # every hit document staying visible to a later reader.
    return (
        await _offload_bulky_result(
            deps,
            "Hits from the knowledge base:\n\n"
            + warning_block.lstrip()
            + ("\n\n" if warning_block else "")
            + "\n\n".join(blocks),
            tool="search_project_knowledge",
            reference_lines=ref_lines,
            status_lines="\n".join(warning_lines),
        ),
        {
            **_knowledge_material(*((hit.document_id, hit.collection_id) for hit in output.hits)),
            **_evidence_ids(registered),
        },
    )


def knowledge_read_input(deps: KernelDeps, tool_call_id: str, args: Mapping[str, Any]) -> Mapping[str, object] | str:
    """The read of a knowledge document, once a role run may re-read it; a block fails the call."""
    _fail_unless_released(deps, "knowledge_document", str(args.get("document_id") or ""))
    return dict(args)


def knowledge_read_text(deps: KernelDeps, output: Any) -> tuple[str, Mapping[str, object]]:
    """What the model reads of a knowledge window, with what it read and the document it depends on; it counts a use."""
    deps.record_source_tool_use("knowledge")
    window = output.window
    # The title is user-supplied (an upload name): document data inside the fence, never framing outside it.
    fenced = _untrusted_fence(f"# {output.title}\n\n{output.text}", "knowledge-base")
    return (
        _material_window_note(output, named_tools("{tool:knowledge.document.read}", deps)) + f"\n{fenced}",
        {
            **_coverage_artifact(_window_coverage(
                "knowledge_document", output.id, window.version,
                window.offset, window.end, window.total_chars,
            )),
            **_knowledge_material((output.id, output.collection_id)),
        },
    )


def _cite_split(passages: list[str]) -> tuple[list[str], list[tuple[int, str]]]:
    """The answer lines of the passages the kernel refuses itself, and the passages it hands on, by position."""
    lines = [""] * len(passages)
    quotes: list[tuple[int, str]] = []
    for index, passage in enumerate(passages):
        if len(passage) > CITE_QUOTE_CHARS_MAX:
            lines[index] = (
                f"{index + 1}. Not citable: longer than {CITE_QUOTE_CHARS_MAX} "
                "characters; cite a shorter passage."
            )
        elif len(quotes) >= CITE_QUOTES_MAX:
            lines[index] = (
                f"{index + 1}. Not citable: more than {CITE_QUOTES_MAX} passages "
                "in one call; cite it in another call."
            )
        else:
            quotes.append((index, passage))
    return lines, quotes


def cite_passages_input(deps: KernelDeps, tool_call_id: str, args: Mapping[str, Any]) -> Mapping[str, object] | str:
    """The quotes of the passages the kernel hands on, for text this run read; a block or an unread window fails the call.

    Citing is part of reading: a role run cites only a document it may re-read, and
    every run only a window it read, under the version and range that window named.
    """
    document_id = str(args.get("document_id") or "")
    _fail_unless_released(deps, "knowledge_document", document_id)
    version, start, end = str(args.get("version") or ""), int(args["window_start"]), int(args["window_end"])
    if not _window_was_read(deps, document_id, version, start, end):
        _fail_call(named_tools(
            "Not read in this run: cite only passages of a window you read "
            "with {tool:knowledge.document.read}, under the document id, source "
            "version and text range that window named.",
            deps,
        ))
    _lines, quotes = _cite_split(list(args.get("passages") or []))
    return {
        "document_id": document_id,
        "version": version,
        "quotes": [{"text": passage, "start": start, "end": end} for _index, passage in quotes],
    }


async def cite_passages_text(deps: KernelDeps, output: Any, args: Mapping[str, object]) -> tuple[str, Mapping[str, object]]:
    """Per passage, in the order given, its evidence label or why it cannot be cited; with the document it quotes.

    A citation labels text the run already read: it counts no use of a source.
    """
    lines, quotes = _cite_split(list(args.get("passages") or []))
    evidence = [citation.evidence for citation in output.citations if citation.status == "cited" and citation.evidence]
    registered = {str(ref.get("reference_id") or ""): ref for ref in await deps.register_references(evidence)}
    collection_id = ""
    for (index, _passage), citation in zip(quotes, output.citations, strict=True):
        if citation.status == "cited" and citation.evidence:
            ref = registered.get(deps.reference_id(citation.evidence), citation.evidence)
            collection_id = collection_id or str(citation.evidence.get("collection_id") or "")
            lines[index] = f"{index + 1}. {_ref_note(ref)}"
        else:
            lines[index] = f"{index + 1}. Not citable: {_CITE_REFUSALS.get(citation.status, citation.status)}"
    return "\n".join(lines), {
        **_knowledge_material((str(args.get("document_id") or ""), collection_id)),
        **_evidence_ids(registered),
    }
