"""What a document analysis read, as every reader of its record judges it.

The record of an analysis names per document what was read and every limit
that kept it from reading more or from turning a named passage into evidence.
The predicates here are the one source of whether a reading was complete and
whether it may claim that nothing answers the task: the analysis itself, its
table, the evidence reader and the review read them here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from inqtrix.i18n import t
from inqtrix.harness.contracts.untrusted_content import neutralize_fence_delimiters


@dataclass(frozen=True)
class Reason:
    """What one named limit of a reading blocks.

    ``coverage``: part of the document is not known to be analysed, so
    neither completeness nor absence can be claimed. ``evidence``: the text
    was analysed, but a passage the reading named did not become evidence,
    so absence cannot be claimed. ``source_bound``: a property of the stored
    document version; every re-reading of that version returns it again.
    """

    blocks: str
    source_bound: bool = False


REASONS: dict[str, Reason] = {
    "budget_exhausted": Reason("coverage"),
    "window_limit": Reason("coverage"),
    "provider_error": Reason("coverage"),
    "not_called_after_failure": Reason("coverage"),
    "content_refused": Reason("coverage"),
    "extraction_failed": Reason("coverage"),
    "cancelled": Reason("coverage"),
    "not_read": Reason("coverage"),
    "document_failed": Reason("coverage"),
    "no_text": Reason("coverage"),
    "documents_not_selected": Reason("coverage"),
    "pages_without_text": Reason("coverage", source_bound=True),
    "extraction_not_recorded": Reason("coverage", source_bound=True),
    "not_in_window": Reason("evidence"),
    "too_short": Reason("evidence"),
    "too_long": Reason("evidence"),
    "spans_chunks": Reason("evidence"),
    "chunk_unverified": Reason("evidence"),
    "chunk_stale": Reason("evidence"),
    "passages_over_limit": Reason("evidence"),
    "windows_possibly_more": Reason("evidence"),
    "analysis_stopped": Reason("evidence"),
}
"""Every limit a reading can name, and what it blocks. A reason missing here
blocks as much as its kind can (see :func:`reading_blockers`): the table is
closed on the blocking side."""


def document_complete(document: dict[str, Any]) -> bool:
    """The whole document analysed: its stored text read to the end, and
    nothing known to be missing from that text."""
    return (
        not document.get("failure")
        and bool(document.get("text_read_to_end"))
        and int(document.get("total_chars") or 0) > 0
        and not document.get("pages_without_text")
        and document.get("extraction_status") != "not_recorded"
    )


def reading_blockers(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Every limit that keeps an analysis from claiming completeness or absence.

    One entry per (reason, document): ``{reason, document_id, count,
    blocks, source_bound}``; ``document_id`` is empty for a limit of the
    whole analysis. An empty list means the analysis may claim absence.
    ``documents_not_selected`` counts the found documents this analysis did
    not read: the ones it did not select and the ones an earlier round
    already read (their criteria were never asked of them).
    ``analysis_stopped`` names a stored mission report whose task stopped
    it (``stopped``); a kernel analysis ends only with its run.
    """
    blockers: list[dict[str, Any]] = []

    def add(reason: str, document_id: str, count: int, kind: str) -> None:
        if count <= 0:
            return
        row = REASONS.get(reason, Reason(kind))
        blockers.append(
            {
                "reason": reason,
                "document_id": document_id,
                "count": count,
                "blocks": row.blocks,
                "source_bound": row.source_bound,
            }
        )

    for document in report.get("documents") or []:
        document_id = str(document.get("document_id") or "")
        if document.get("failure"):
            add("document_failed", document_id, 1, "coverage")
            continue
        if int(document.get("total_chars") or 0) <= 0:
            add("no_text", document_id, 1, "coverage")
        gaps: dict[str, int] = {}
        for gap in document.get("unanalysed") or []:
            gaps[str(gap["reason"])] = gaps.get(str(gap["reason"]), 0) + 1
        for reason, count in gaps.items():
            add(reason, document_id, count, "coverage")
        add("pages_without_text", document_id, len(document.get("pages_without_text") or []), "coverage")
        add(
            "extraction_not_recorded",
            document_id,
            int(document.get("extraction_status") == "not_recorded"),
            "coverage",
        )
        for status, count in (document.get("findings_rejected") or {}).items():
            add(str(status), document_id, int(count), "evidence")
        add("passages_over_limit", document_id, int(document.get("findings_over_limit") or 0), "evidence")
        add("windows_possibly_more", document_id, int(document.get("windows_possibly_more") or 0), "evidence")
    add(
        "documents_not_selected",
        "",
        len(report.get("not_selected") or []) + len(report.get("already_read") or []),
        "coverage",
    )
    add("analysis_stopped", "", int(bool(report.get("stopped"))), "evidence")
    return blockers


def has_reading(report: Mapping[str, Any] | None) -> bool:
    """Whether *report* is a reading: it read documents, or found only
    documents an earlier round already read."""
    return bool(report) and bool(report.get("documents") or report.get("already_read"))


def reading_predicates(report: dict[str, Any]) -> tuple[bool, bool]:
    """``(complete, absence_supported)`` of an analysis record — the one source.

    Complete: every selected document analysed to its end with nothing known
    missing, and every found document selected — the predicate for gap
    coverage. Absence supported: complete, and every passage the reading
    named became evidence — the only case that allows the words "nothing
    answers the task".
    """
    blockers = reading_blockers(report)
    complete = bool(report.get("documents")) and not any(
        blocker["blocks"] == "coverage" for blocker in blockers
    )
    return complete, complete and not blockers


def _title(document: dict[str, Any], words: dict[str, str], number: int) -> str:
    """A document title for a reader line: user text, its fence delimiters defused.

    ``number`` is the document's place in this record — the analysed
    documents in reading order, then the ones no analysis selected, then the
    ones an earlier round already read. A
    document the upload left without a title is named by that number and
    never by its id: an id tells a reader nothing and reads as bookkeeping
    that leaked into the text.
    """
    title = str(document.get("title") or "").strip()
    return (
        neutralize_fence_delimiters(title)
        if title
        else t(words, "document_analysis_untitled_document", number=number)
    )


def _record_documents(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Every document of one record: in reading order, then the unselected
    ones, then the ones an earlier round already read."""
    return [
        *(report.get("documents") or []),
        *(report.get("not_selected") or []),
        *(report.get("already_read") or []),
    ]


def _reader_titles(report: dict[str, Any], words: dict[str, str]) -> list[str]:
    """The reader name of every document of one record, in the record's order.

    THE numbering: every reader of a record takes its titles from here, so
    an untitled document cannot be "Nr. 2" in one line and "Nr. 3" in the
    next.
    """
    return [
        _title(document, words, number)
        for number, document in enumerate(_record_documents(report), start=1)
    ]


def document_reader_names(report: dict[str, Any], language: str) -> dict[str, str]:
    """Reader name per document id of one analysis record.

    For the records that address a document by its id (the reading
    diagnostic's blockers): they keep the id AND carry the name the task's
    own lines use, so both readers of the record say the same thing.
    """
    names: dict[str, str] = {}
    for document, title in zip(
        _record_documents(report), _reader_titles(report, {"language": language})
    ):
        document_id = str(document.get("document_id") or "")
        if document_id:
            names.setdefault(document_id, title)
    return names
