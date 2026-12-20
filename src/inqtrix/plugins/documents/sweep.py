"""Whole-document analysis as a server-driven window sweep.

When a task needs documents read completely, no model has a reading
decision left to make: the server knows every window. The analysis is
therefore single structured calls over server-fetched windows (map) and a
server-side verbatim check of every quote against the window the model saw
and the document's verified chunks (verify). No model call joins the
verified findings. Coverage, extraction gaps and citability are server
facts, not model discipline:

- every window of a selected document is analysed unless a named limit, a
  failure or a cancellation stops it, and a range counts as analysed only
  after its extraction validated;
- no model output changes what is read: an analysis reads and cites through
  the two calls of its port and nothing else;
- a quote becomes evidence only through ``knowledge.document.cite``;
- a window call sees only its own window: an instruction in one window
  reaches that window's extraction only — never another window's reading,
  the choice of evidence or a later prompt;
- an absence ("nothing answers the task") is claimed only when the reading
  was complete AND nothing verbatim was lost on the way to evidence.

The host lends one analysis its port
(:class:`~inqtrix.plugins.documents.ports.AnalysisSourcesPort`) and the
segment's model; the window calls run side by side on the process loop, up
to the frame's bound.

An analysis reports where it stands through its call's progress reporter, in
windows (:data:`ANALYSIS_PROGRESS`): the windows read, then those mapped,
then the verification of the findings, with the newest documents it opened as
references.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

from inqtrix.harness.contracts.errors import AgentCancelled, AuthorizationRevoked, BudgetExhausted, OperationError
from inqtrix.harness.contracts.model import INCOMPLETE_FINISH_REASONS
from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.progress import (
    PROGRESS_TITLE_MAX,
    ProgressRef,
    ProgressReporter,
    ProgressSpec,
    ProgressStage,
    ProgressUnit,
)
from inqtrix.harness.contracts.sources import ARCHIVE_READ_WINDOW_CHARS
from inqtrix.knowledge.grounding import quote_key
from inqtrix.knowledge.reading import reading_blockers, reading_predicates
from inqtrix.plugins.documents.ports import AnalysisFrame, AnalysisSourcesPort
from inqtrix.provider_failure_contract import classify_provider_failure
from inqtrix.quote_limits import CITE_QUOTE_CHARS_MAX, CITE_QUOTE_MIN_WORDS, CITE_QUOTES_MAX
from inqtrix.text import merge_ranges, numbered_lines, unread_ranges
from inqtrix.harness.contracts.untrusted_content import untrusted_fence

if TYPE_CHECKING:
    from inqtrix.harness.contracts.model import ModelRoute
    from inqtrix.prompt_language import AnswerLanguage

log = logging.getLogger(__name__)

ANALYSIS_NODE = "agent_file_analysis"
"""The routing node of every window call of the sweep."""

WINDOW_OVERLAP_CHARS = 1_000
"""Characters two neighbouring windows share, so a passage cut at one
window's edge stands whole in the next (a quotable sentence is shorter)."""

WINDOW_STEP_CHARS = ARCHIVE_READ_WINDOW_CHARS - WINDOW_OVERLAP_CHARS
"""Characters one window advances over the previous one."""

FINDINGS_PER_FIELD = 5
"""Each field adds this much shared capacity. A field reaching it may have more matches."""

READ_STAGE = "read"
MAP_STAGE = "map"
VERIFY_STAGE = "verify"

ANALYSIS_PROGRESS = ProgressSpec(
    stages=(
        ProgressStage(stage_id=READ_STAGE, label_key="agent.progress.analyzeDocument.read"),
        ProgressStage(stage_id=MAP_STAGE, label_key="agent.progress.analyzeDocument.map"),
        ProgressStage(stage_id=VERIFY_STAGE, label_key="agent.progress.analyzeDocument.verify"),
    ),
    unit=ProgressUnit.WINDOW,
)
"""The progress of an analysis: the windows it reads, the windows it maps, and the verification of its findings."""


class WindowFinding(BaseModel):
    """One passage of a document window that serves the objective."""

    model_config = ConfigDict(extra="forbid")

    # No length bounds: a schema violation would discard the whole window,
    # so the server judges each quote instead (knowledge.document.cite).
    quote: str = Field(
        min_length=1,
        description=(
            "The passage copied character for character from THIS window, "
            "within the limits the instructions state."
        ),
    )
    claim: str = Field(
        min_length=1,
        description="What the passage establishes for the objective.",
    )
    criteria: list[Annotated[int, Field(ge=1)]] = Field(
        default_factory=list,
        description="Numbers of every criterion the passage answers; empty when it answers none.",
    )


class WindowExtraction(BaseModel):
    """The relevant passages of ONE document window (map step)."""

    model_config = ConfigDict(extra="forbid")

    findings: list[WindowFinding] = Field(
        description="Relevant passages, covering each field first where possible. Empty when none."
    )
    more_relevant: bool = Field(
        default=False,
        description="True when the window holds more relevant passages than listed.",
    )


def document_analyst_frame(*, passages_max: int, quote_chars_max: int, quote_min_words: int) -> str:
    """Role of the per-window extraction (the map step of the window sweep).

    States exactly the limits the server enforces on every quote, from the
    same constants, so no passage is lost to a limit the model never saw.
    """
    return (
        "You analyse ONE window of a longer document for an objective. The "
        "server shows you every window of the document in turn; you see only "
        "this one. List the passages of THIS window that serve the objective: "
        "copy each quote character for character from the window (no ellipsis, "
        "no paraphrase, no sentences joined from different places), and state "
        "in one sentence what it establishes. Name every criterion a passage "
        f"answers when criteria are given. A quote has at least {quote_min_words} "
        f"words and at most {quote_chars_max:,} characters; the server rejects "
        "any other quote, so quote a longer relevant passage as several shorter "
        f"quotes of its relevant parts. List at most {passages_max} passages, the "
        "most relevant first. If criteria are given, first cover each one with a relevant "
        "passage where possible. List a passage only once even if it serves several criteria. "
        "Share the remaining space across criteria. Do not fill a quota. "
        "Set more_relevant when the window holds further relevant passages. "
        "An empty list is a correct answer for a window without relevant "
        "passages. Page numbers, headers and footers are not passages."
    )


def build_document_analyst_system_prompt(frame: str) -> str:
    """System prompt of one sweep call: its frame. The rule that fenced
    content is data joins every model call centrally, in the provider layer
    (:func:`~inqtrix.harness.contracts.untrusted_content.with_untrusted_content_rule`)."""
    return frame


def _numbered_criteria(criteria: Sequence[str]) -> str:
    if not criteria:
        return ""
    return "Criteria:\n" + numbered_lines(criteria) + "\n\n"


def build_window_extraction_prompt(
    objective: str,
    criteria: Sequence[str],
    *,
    title: str,
    text: str,
    start: int,
    end: int,
    total: int,
    index: int,
    count: int,
    answer_language: AnswerLanguage,
) -> str:
    """One window of the sweep: objective, criteria, and the fenced window.

    Title and position travel INSIDE the fence: a title is user-supplied
    and the window is document data; neither may frame the call. The run's
    answer-language decision opens the prompt with its directive.
    """
    window = (
        f"# {title}\n"
        f"Characters [{start}, {end}) of {total}; window {index} of {count}.\n\n"
        f"{text}"
    )
    return (
        f"{answer_language.directive}\n\n"
        f"Objective:\n{objective}\n\n"
        f"{_numbered_criteria(criteria)}"
        f"Document window:\n{untrusted_fence(window, 'knowledge-base')}"
    )


def _window_prompt(limit: int) -> str:
    """The system prompt shared by all windows of one analysis."""
    return build_document_analyst_system_prompt(document_analyst_frame(
        passages_max=limit, quote_chars_max=CITE_QUOTE_CHARS_MAX, quote_min_words=CITE_QUOTE_MIN_WORDS,
    ))


def window_plan(total: int) -> list[tuple[int, int]]:
    """``[start, end)`` of every window of a *total*-character text (pure).

    Windows are :data:`ARCHIVE_READ_WINDOW_CHARS` long and overlap by
    :data:`WINDOW_OVERLAP_CHARS`: 4 windows for 66,389 characters, 32 for
    602,381.
    """
    if total <= 0:
        return []
    starts = [0]
    while starts[-1] + ARCHIVE_READ_WINDOW_CHARS < total:
        starts.append(starts[-1] + WINDOW_STEP_CHARS)
    return [(start, min(total, start + ARCHIVE_READ_WINDOW_CHARS)) for start in starts]


class UnanalysedRange(BaseModel):
    start: int
    end: int
    reason: str


class AnalysedDocument(BaseModel):
    """What the server read of one document, and what came of it."""

    document_id: str
    title: str
    version: str = ""
    total_chars: int = 0
    windows_planned: int = 0
    windows_analysed: int = 0
    analysed_ranges: list[list[int]] = Field(default_factory=list)
    unanalysed: list[UnanalysedRange] = Field(default_factory=list)
    text_read_to_end: bool = False
    """Every character of the stored text of this version analysed. Not the
    same as the document being complete (see
    :func:`~inqtrix.knowledge.reading.document_complete`)."""
    failure: str = ""
    extraction_status: str = "none"
    pages: int | None = None
    pages_without_text: list[int] = Field(default_factory=list)
    findings: int = 0
    findings_cited: int = 0
    findings_rejected: dict[str, int] = Field(default_factory=dict)
    findings_over_limit: int = 0
    windows_possibly_more: int = 0
    """Windows that reached a field or window threshold or reported more passages."""


class AnalysisFinding(BaseModel):
    """One VERIFIED finding: its quote is in its window and in a cited chunk."""

    id: str
    document_id: str
    window: int
    quote: str | None = None
    claim: str | None = None
    criterion: int | None = None
    """The first criterion of the passage's first naming, as the model gave it."""
    criteria: list[int] = Field(default_factory=list)
    """Every valid criterion number the passage was named for, ascending: those
    of its first naming and of the same passage named again (in the window
    overlap, or by one window for other criteria). A record written before the
    field existed reads as empty."""
    chunk_index: int
    page_number: int | None = None


class DocumentAnalysisReport(BaseModel):
    """Server-built record of one analysis (the kernel keeps its reading
    record, ``agents.document_table.reading_record``, in the analysing
    call's tool artifact; a stored mission run holds the report with its
    plan task).

    Counts, ranges, reasons and extraction facts are server facts. The
    quotes, claims, summary, verdicts and open points are model text over
    verified passages: rendered for the reader, never into another prompt.
    """

    documents: list[AnalysedDocument] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list)
    """The criteria every window was asked (the fields of an
    ``analyze_document`` call; a stored mission report: its task's
    questions)."""
    findings: list[AnalysisFinding] = Field(default_factory=list)
    not_selected: list[dict[str, str]] = Field(default_factory=list)
    """Documents the caller found but did not select (its document limit, or
    a re-read the analysis's window budget no longer fits)."""
    already_read: list[dict[str, str]] = Field(default_factory=list)
    """Found documents an earlier round of a mission run already read, not
    read again (stored reports; the kernel passes none):
    ``{document_id, title, version, state, failure}`` with ``state``
    ``read_to_end``, ``budget`` (a re-read would exceed the run's windows) or
    ``beyond_reread`` (a re-read cannot reach what stayed unread). An entry
    with a ``failure`` was never read: every earlier reading of it failed
    before its first window with that code, and it was not tried again.
    They count as not selected (:func:`reading_blockers`)."""
    document_limit: int = 0
    retrieval_warnings: list[dict[str, Any]] = Field(default_factory=list)
    """What the caller's searches reported, as text-free search notices
    (``knowledge.retrieval_warnings.SearchNotice.as_dict``)."""
    windows_granted: int = 0
    """Windows this analysis claimed from the run's budget (read or not)."""
    collection_documents: int | None = None
    """Documents in the scope the caller searched (``None``: not known)."""
    absence_blocked_by: list[dict[str, Any]] = Field(default_factory=list)
    """Every limit that keeps the analysis from claiming completeness or
    absence (:func:`reading_blockers`)."""
    complete: bool = False
    """Output of :func:`reading_predicates`, stored for the API."""
    absence_supported: bool = False
    """Output of :func:`reading_predicates`, stored for the API."""
    summary: str = ""
    summary_status: str = "skipped"
    criteria: list[dict[str, Any]] = Field(default_factory=list)
    open_points: list[str] = Field(default_factory=list)


@dataclass
class DocumentAnalysisOutcome:
    report: DocumentAnalysisReport
    evidence: list[dict[str, Any]]
    opened: dict[str, str]
    """Every document whose text a read returned, with its collection: what the call binds as material."""
    halted: BaseException | None = None
    """The provider failure that stopped the window calls, if one did."""


@dataclass
class _Window:
    document: int
    number: int
    count: int
    start: int
    end: int
    text: str


@dataclass
class _Sweep:
    """What one analysis carries through its steps: the call's segment, the port, its frame and route, its progress."""

    ctx: ExecutionContext
    sources: AnalysisSourcesPort
    frame: AnalysisFrame
    route: ModelRoute
    progress: ProgressReporter
    system: str
    opened: dict[str, str] = field(default_factory=dict)

    async def read(self, payload: Mapping[str, object]) -> Any:
        output = await self.sources.read(self.ctx, payload)
        self.opened.setdefault(str(output.id), str(getattr(output, "collection_id", "") or ""))
        return output

    def check_cancelled(self) -> None:
        if self.ctx.cancellation.is_set():
            raise AgentCancelled("Document analysis cancelled.")


async def _read_windows(
    sweep: _Sweep,
    document_id: str,
    title: str,
    budget: list[int],
) -> tuple[AnalysedDocument, int, list[tuple[int, int, str]], list[tuple[int, int, str]]]:
    """Read one document's windows in order, pinned to window 0's version.

    Returns the document record, the windows claimed from the budgets, the
    windows read and the planned windows left unread with their reason.
    ``budget`` is the analysis's remaining allowance (one-element list,
    mutated). Claimed windows stay claimed even when a read fails, so the
    run's booking matches what was granted. A version change after window 0
    fails the whole document: a mix of two versions is no reading of either.
    """
    try:
        first = await sweep.read(
            {"document_id": document_id, "offset": 0, "max_chars": ARCHIVE_READ_WINDOW_CHARS}
        )
    except OperationError as exc:
        return AnalysedDocument(document_id=document_id, title=title, failure=exc.failure_code), 0, [], []
    window = first.window
    facts = first.extraction or {}
    document = AnalysedDocument(
        document_id=document_id,
        title=first.title,
        version=window.version,
        total_chars=window.total_chars,
        extraction_status=getattr(first, "extraction_status", "none"),
        pages=facts.get("pages"),
        pages_without_text=list(facts.get("pages_without_text") or []),
    )
    plan = window_plan(window.total_chars)
    document.windows_planned = len(plan)
    granted = min(len(plan), budget[0])
    budget[0] -= granted
    texts: list[tuple[int, int, str]] = []
    for number, (start, end) in enumerate(plan[:granted], start=1):
        sweep.check_cancelled()
        if number == 1:
            text = first.text[: end - start]
        else:
            try:
                output = await sweep.read(
                    {
                        "document_id": document_id,
                        "offset": start,
                        "max_chars": end - start,
                        "version": window.version,
                        "content_hash": window.content_hash,
                    }
                )
            except OperationError as exc:
                document.failure = (
                    "document_changed" if exc.detail_code == "context.version_changed" else exc.failure_code
                )
                return document, granted, [], []
            text = output.text
        texts.append((start, end, text))
    unread = [(start, end, "cancelled") for start, end in plan[len(texts):granted]]
    unread.extend((start, end, "window_limit") for start, end in plan[granted:])
    return document, granted, texts, unread


async def _extract(
    sweep: _Sweep,
    job: _Window,
    *,
    objective: str,
    criteria: list[str],
    title: str,
    total: int,
) -> tuple[WindowExtraction | None, str]:
    model = sweep.ctx.model
    assert model is not None
    outcome = await model.complete_structured(
        sweep.route,
        build_window_extraction_prompt(
            objective,
            criteria,
            title=title,
            text=job.text,
            start=job.start,
            end=job.end,
            total=total,
            index=job.number,
            count=job.count,
            answer_language=sweep.frame.answer_language,
        ),
        schema=WindowExtraction,
        system=sweep.system,
    )
    if outcome.finish_reason in INCOMPLETE_FINISH_REASONS:
        return None, "content_refused" if outcome.finish_reason == "content_filter" else "extraction_failed"
    value = outcome.value
    assert value is None or isinstance(value, WindowExtraction)
    return value, "extraction_failed" if value is None else ""


def _gap_pieces(
    start: int, end: int, windows: list[tuple[int, int, str]]
) -> list[tuple[int, int, str]]:
    """One unanalysed gap cut into pieces, each with its window's reason.

    Windows overlap, so a position belongs to the FIRST unanalysed window
    covering it; a position no such window covers was simply not read.
    """
    pieces: list[tuple[int, int, str]] = []
    cursor = start
    for w_start, w_end, reason in sorted(windows):
        if w_end <= cursor or w_start >= end:
            continue
        if w_start > cursor:
            pieces.append((cursor, w_start, "not_read"))
            cursor = w_start
        stop = min(w_end, end)
        if stop > cursor:
            pieces.append((cursor, stop, reason))
            cursor = stop
    if cursor < end:
        pieces.append((cursor, end, "not_read"))
    merged: list[tuple[int, int, str]] = []
    for piece in pieces:
        if merged and merged[-1][2] == piece[2] and merged[-1][1] == piece[0]:
            merged[-1] = (merged[-1][0], piece[1], piece[2])
        else:
            merged.append(piece)
    return merged


def _close_coverage(
    document: AnalysedDocument, unanalysed_windows: list[tuple[int, int, str]]
) -> None:
    """Analysed ranges merged; every other character named with its reason.

    The gaps are the complement of the analysed ranges (a window's own
    bounds overstate what is missing, because windows overlap), cut where
    the reason changes.
    """
    analysed = merge_ranges(tuple(pair) for pair in document.analysed_ranges)
    document.analysed_ranges = [[start, end] for start, end in analysed]
    document.unanalysed = [
        UnanalysedRange(start=piece_start, end=piece_end, reason=reason)
        for gap_start, gap_end in unread_ranges(analysed, document.total_chars)
        for piece_start, piece_end, reason in _gap_pieces(gap_start, gap_end, unanalysed_windows)
    ]
    document.text_read_to_end = not document.unanalysed


async def analyse_documents(
    ctx: ExecutionContext,
    sources: AnalysisSourcesPort,
    *,
    progress: ProgressReporter,
    objective: str,
    criteria: list[str],
    documents: list[tuple[str, str]],
    collection_documents: int | None = None,
    window_limit: int | None = None,
) -> DocumentAnalysisOutcome:
    """Analyse *documents* (``(id, title)`` pairs) completely; see the module docstring.

    *ctx* is the segment of the call, whose model the window calls ask;
    *progress* is the call's reporter, which the analysis tells its stage and
    its windows; it sends no event of its own. With no *documents* nothing is read: no
    read, no citation and no model call. The report keeps ``summary_status``
    ``skipped`` and no criterion verdicts: no model text of the analysis is
    handed on.
    Raises :class:`AgentCancelled` when the run is cancelled. A provider failure
    stops the remaining window calls (one failure, not N), keeps what was
    analysed and comes back as ``halted``: the report and its window booking
    survive even when nothing could be analysed, and the caller decides the
    outcome.
    """
    from inqtrix.observability import semconv
    from inqtrix.observability.otel import operation_span

    model = ctx.model
    if model is None:
        raise ValueError("A document analysis needs the segment's model port.")
    report = DocumentAnalysisReport(
        questions=list(criteria), collection_documents=collection_documents,
    )
    limit = FINDINGS_PER_FIELD * max(1, len(criteria))
    sweep = _Sweep(ctx, sources, sources.frame(ctx), model.route(ANALYSIS_NODE), progress, _window_prompt(limit))
    with operation_span(
        semconv.SPAN_DOCUMENT_ANALYSIS,
        {semconv.INQTRIX_DOCUMENT_COUNT: len(documents)},
    ) as span:
        budget = [max(0, int(sweep.frame.max_windows))]
        if window_limit is not None:
            budget[0] = min(budget[0], window_limit)
        jobs: list[_Window] = []
        unanalysed_windows: dict[int, list[tuple[int, int, str]]] = {}
        progress.update(stage=READ_STAGE, done=0, total=0, unit=ProgressUnit.WINDOW)
        for index, (document_id, title) in enumerate(documents):
            document, granted, texts, unread = await _read_windows(sweep, document_id, title, budget)
            report.documents.append(document)
            report.windows_granted += granted
            unanalysed_windows[index] = list(unread)
            jobs.extend(
                _Window(index, number, document.windows_planned, start, end, text)
                for number, (start, end, text) in enumerate(texts, start=1)
            )
            # Read so far of the windows granted so far: the total grows with each document opened.
            progress.update(done=len(jobs), total=report.windows_granted, latest=[_document_ref(document)])
        progress.update(stage=MAP_STAGE, done=0, total=len(jobs))
        outcomes, halted = await _map_windows(
            sweep, report, jobs, objective=objective, criteria=criteria
        )
        pending: dict[int, list[tuple[_Window, Any]]] = {}
        for job in jobs:
            document = report.documents[job.document]
            value, reason = outcomes[(job.document, job.number)]
            if value is None:
                unanalysed_windows[job.document].append((job.start, job.end, reason))
                continue
            document.windows_analysed += 1
            document.analysed_ranges.append([job.start, job.end])
            kept = value.findings[:limit]
            # One passage can serve several fields, but counts only once per field.
            counts = Counter(
                number for finding in kept for number in set(finding.criteria) if number <= len(criteria)
            )
            document.windows_possibly_more += int(
                value.more_relevant or len(kept) == limit or max(counts.values(), default=0) >= FINDINGS_PER_FIELD
            )
            document.findings_over_limit += len(value.findings) - len(kept)
            document.findings += len(kept)
            pending.setdefault(job.document, []).extend((job, finding) for finding in kept)
        for index, document in enumerate(report.documents):
            if not document.failure:
                _close_coverage(document, unanalysed_windows[index])
        progress.update(stage=VERIFY_STAGE)
        evidence = await _cite_findings(sweep, report, pending)
        record = report.model_dump()
        report.absence_blocked_by = reading_blockers(record)
        report.complete, report.absence_supported = reading_predicates(record)
        _warn_limits(report)
        if span is not None:
            span.set_attribute(semconv.INQTRIX_DOCUMENT_WINDOWS_PLANNED, sum(d.windows_planned for d in report.documents))
            span.set_attribute(semconv.INQTRIX_DOCUMENT_WINDOWS_ANALYSED, sum(d.windows_analysed for d in report.documents))
            span.set_attribute(semconv.INQTRIX_DOCUMENT_QUOTES_CITED, len(report.findings))
            span.set_attribute(
                semconv.INQTRIX_DOCUMENT_QUOTES_REJECTED,
                sum(sum(d.findings_rejected.values()) for d in report.documents),
            )
            span.set_attribute(
                semconv.INQTRIX_DOCUMENT_PAGES_WITHOUT_TEXT,
                sum(len(d.pages_without_text) for d in report.documents),
            )
            span.set_attribute(
                semconv.INQTRIX_DOCUMENT_EXTRACTION_UNRECORDED,
                sum(d.extraction_status == "not_recorded" for d in report.documents),
            )
    return DocumentAnalysisOutcome(report=report, evidence=evidence, opened=sweep.opened, halted=halted)


def _document_ref(document: AnalysedDocument) -> ProgressRef:
    """An opened document as a reference of the progress: its id, and its title cut visibly to what a frame carries."""
    title = document.title
    if len(title) > PROGRESS_TITLE_MAX:
        title = title[: PROGRESS_TITLE_MAX - 1] + "…"
    return ProgressRef(kind="document", ref_id=document.document_id, title=title)


async def _map_windows(
    sweep: _Sweep,
    report: DocumentAnalysisReport,
    jobs: list[_Window],
    *,
    objective: str,
    criteria: list[str],
) -> tuple[dict[tuple[int, int], tuple[WindowExtraction | None, str]], BaseException | None]:
    """Extract every window; each result is ``(value, reason-when-none)``.

    Up to the frame's bound of window calls run at the same time; a call that
    stops the run ends the analysis and every call still running. A failure
    of the provider stops the calls not yet made (one failure, not N) and is
    returned; a content refusal of one window is that window's own reason
    and stops nothing — it is bound to that window's text, not to the
    provider.
    """
    halted: list[BaseException] = []
    processed = {index: 0 for index in range(len(report.documents))}
    gate = asyncio.Semaphore(max(1, int(sweep.frame.max_parallel)))

    async def call(job: _Window) -> tuple[WindowExtraction | None, str]:
        document = report.documents[job.document]
        try:
            return await _extract(
                sweep, job, objective=objective, criteria=criteria,
                title=document.title, total=document.total_chars,
            )
        except (AgentCancelled, AuthorizationRevoked):
            raise
        except BudgetExhausted as exc:
            halted.append(exc)
            return None, "budget_exhausted"
        except Exception as exc:  # noqa: BLE001 — one provider failure stops the rest, visibly
            if classify_provider_failure(exc).content_refused:
                log.warning(
                    "Document window %d of %d was refused by the provider's content "
                    "filter; only that window stays unanalysed.",
                    job.number,
                    job.count,
                )
                return None, "content_refused"
            halted.append(exc)
            log.warning(
                "Document window call failed (error_type=%s); the remaining windows of "
                "this analysis are not called.",
                type(exc).__name__,
            )
            return None, "provider_error"

    async def run_one(job: _Window) -> tuple[WindowExtraction | None, str]:
        async with gate:
            sweep.check_cancelled()
            if halted:
                result = (None, "budget_exhausted" if isinstance(halted[0], BudgetExhausted) else "not_called_after_failure")
            else:
                result = await call(job)
        processed[job.document] += 1
        sweep.progress.update(done=sum(processed.values()))
        return result

    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(run_one(job)) for job in jobs]
    except BaseExceptionGroup as failed:
        # The first failure ends the analysis as itself: a stop, a revoked authority.
        raise failed.exceptions[0] from None
    outcomes = {(job.document, job.number): task.result() for job, task in zip(jobs, tasks, strict=True)}
    return outcomes, (halted[0] if halted else None)


async def _cite_findings(
    sweep: _Sweep,
    report: DocumentAnalysisReport,
    pending: dict[int, list[tuple[_Window, Any]]],
) -> list[dict[str, Any]]:
    """Verify every finding through the cite operation; keep the cited ones.

    Quotes longer than the operation accepts are rejected here (named,
    counted) instead of failing the call; the rest travel in batches of
    what one call carries. The same passage cited again is no second
    finding; the finding it repeats takes over its valid criteria
    (:attr:`AnalysisFinding.criteria`).
    """
    evidence: list[dict[str, Any]] = []
    cited_chunks: set[tuple[str, int]] = set()
    kept: dict[tuple[str, str, int], AnalysisFinding] = {}
    criteria_count = len(report.questions)
    for index, document in enumerate(report.documents):
        findings = pending.get(index, [])
        if not findings or document.failure:
            continue
        citable = []
        for job, finding in findings:
            if len(finding.quote) > CITE_QUOTE_CHARS_MAX:
                document.findings_rejected["too_long"] = document.findings_rejected.get("too_long", 0) + 1
            else:
                citable.append((job, finding))
        citations: list[Any] = []
        try:
            for batch_start in range(0, len(citable), CITE_QUOTES_MAX):
                batch = citable[batch_start : batch_start + CITE_QUOTES_MAX]
                output = await sweep.sources.cite(
                    sweep.ctx,
                    {
                        "document_id": document.document_id,
                        "version": document.version,
                        "quotes": [
                            {"text": finding.quote, "start": job.start, "end": job.end}
                            for job, finding in batch
                        ],
                    },
                )
                citations.extend(output.citations)
        except OperationError as exc:
            document.failure = (
                "document_changed" if exc.detail_code == "context.version_changed" else exc.failure_code
            )
            continue
        for (job, finding), citation in zip(citable, citations, strict=True):
            if citation.status != "cited" or citation.evidence is None:
                document.findings_rejected[citation.status] = (
                    document.findings_rejected.get(citation.status, 0) + 1
                )
                continue
            chunk = (document.document_id, int(citation.evidence["chunk_index"]))
            # The same words in another section are another passage: only a
            # citation of the same section is the same passage.
            key = (document.document_id, quote_key(finding.quote), chunk[1])
            named = finding.criteria
            numbers = sorted({number for number in named if number <= criteria_count})
            if key in kept:
                # The same passage again: from the window overlap, or named by
                # one window for other criteria. One finding, every criterion
                # it was named for.
                kept[key].criteria = sorted({*kept[key].criteria, *numbers})
                continue
            document.findings_cited += 1
            if chunk not in cited_chunks:
                cited_chunks.add(chunk)
                evidence.append(dict(citation.evidence))
            kept[key] = AnalysisFinding(
                id=f"F{len(report.findings) + 1}",
                document_id=document.document_id,
                window=job.number,
                quote=finding.quote,
                claim=finding.claim,
                criterion=named[0] if named else None,
                criteria=numbers,
                chunk_index=chunk[1],
                page_number=citation.evidence.get("page_number"),
            )
            report.findings.append(kept[key])
    return evidence


def _warn_limits(report: DocumentAnalysisReport) -> None:
    """One WARNING per document with a limit, and one for the analysis's own
    limits — read through :func:`reading_blockers`, so the log names exactly
    what keeps the analysis from claiming completeness or absence."""
    by_document: dict[str, list[str]] = {}
    for blocker in reading_blockers(report.model_dump()):
        by_document.setdefault(blocker["document_id"], []).append(
            f"{blocker['reason']}={blocker['count']}"
        )
    for document_id, limits in by_document.items():
        if document_id:
            log.warning("Document analysis of %s left limits: %s", document_id, ", ".join(limits))
        else:
            log.warning("Document analysis left limits: %s.", ", ".join(limits))
