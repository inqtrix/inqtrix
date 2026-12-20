"""Read retained evidence through the kernel's existing ownership boundary.

Selections come from registered references or retained search ids, never from
model-supplied run ids or URLs. Source passages and provider synthesis remain
distinct. The same projection serves tool reads and final review.
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import logging
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Sequence

from inqtrix.agents.critic_phase import (
    DIAGNOSTIC_BASIS_PREFIX,
    SOURCE_BASIS_PREFIX,
)
from inqtrix.agents.evidence_context import (
    project_evidence_context,
    reference_origins,
)
from inqtrix.harness.contracts.evidence import EVIDENCE_READ_WINDOW_CHARS, RetainedEvidence
from inqtrix.harness.contracts.operations import render_tool_names
from inqtrix.i18n import t
from inqtrix.knowledge.reading import (
    document_complete,
    document_reader_names,
    has_reading,
    reading_blockers,
    reading_predicates,
)
from inqtrix.knowledge.retrieval_warnings import (
    search_notice_lines,
    stored_search_notices,
)

if TYPE_CHECKING:
    from inqtrix.agents.kernel.deps import KernelDeps

log = logging.getLogger(__name__)

ORIGIN_UNAVAILABLE_REASON = "Origin no longer readable or not completed."
"""Why a selection names an origin whose retained evidence it could not read."""


def evidence_read_document(context: dict[str, Any]) -> str:
    """Put retained text before provenance without repeating its large fields.

    The original projection/ledger stays intact. Metadata links to named material
    sections where an identical field has already been rendered in full. Other
    fields, including citation mappings and historical usage, remain available.

    A role sees internal identifiers here BY CONSTRUCTION, and that is not a
    defect to fix in this function: the material header addresses each
    source by ``reference_id``/url/document_id so a continuation can name
    what it is reading, and the provenance section is the reference record
    serialized whole. The single-call evidence cards can name an internal
    document by title alone (``evidence_context.internal_reference_name``);
    this transport cannot, because reading IS addressing. What keeps the
    ids out of the reader's text is therefore the writer guard alone
    (``report_quality.introduced_identifiers``, applied at every writing
    site) — never the assumption that a writer was shown none.
    """
    metadata = deepcopy(context)
    material: list[str] = []
    for index, source in enumerate(metadata.get("sources", []), start=1):
        ref = source["reference"]
        identity = ref.get("reference_id") or ref.get("url") or ref.get("document_id") or str(index)
        for field, aliases, label in (
            ("source_excerpt", ("excerpt", "source_text"), "Stored source excerpt"),
            ("provider_context", ("grounded_support",), "Stored provider excerpt (no original source excerpt)"),
        ):
            text = source.get(field)
            if not isinstance(text, str) or not text:
                continue
            material_id = f"source-{index}-{field}"
            material.append(
                f"## {material_id}: {label}\n"
                f"Evidence: {ref.get('label') or ''} ({identity})\n"
                f"Source: {ref.get('title') or ref.get('url') or ''}\n\n{text}"
            )
            source.pop(field)
            source[field + "_material"] = material_id
            for alias in aliases:
                if ref.get(alias) == text:
                    ref.pop(alias)
                    ref[alias + "_material"] = material_id
    searches = metadata.get("searches", {})
    if isinstance(searches, dict):
        for index, (query_id, search) in enumerate(searches.items(), start=1):
            answer = search.get("provider_answer")
            if not isinstance(answer, str) or not answer:
                continue
            material_id = f"search-{index}"
            material.append(
                f"## {material_id}: Stored provider search answer "
                "(no original source excerpt)\n"
                f"query_id: {query_id}\n"
                f"Origin run: {search.get('source_run_id') or ''}\n"
                f"Search question: {search.get('query') or ''}\n\n{answer}"
            )
            search.pop("provider_answer")
            search["provider_answer_material"] = material_id
    if not material and "references" not in context:
        material.append(
            "No stored original excerpts or provider answers in this "
            "selection; only metadata and, where present, snippets."
        )
    material.append(
        "## Provenance and mapping\n"
        "Fields with _material point to the text sections named above. "
        "Usage and time data belong to the stored origin.\n\n"
        + json.dumps(metadata, ensure_ascii=False, sort_keys=True)
    )
    return "\n\n".join(material)


def evidence_read_window(
    context: dict[str, Any], *, offset: int = 0, content_hash: str = "",
) -> dict[str, Any]:
    """Read a bounded, version-checked range of an already authorized selection."""
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset must be a non-negative integer.")
    document = evidence_read_document(context)
    fingerprint = hashlib.sha256(document.encode("utf-8")).hexdigest()
    if (offset > 0 or content_hash) and content_hash != fingerprint:
        raise ValueError(
            "The evidence selection or its content has changed, or the "
            "content_hash is missing. Read the same selection again from "
            "offset=0 without content_hash; do not mix different states."
        )
    if offset >= len(document) and offset != 0:
        raise ValueError("offset lies outside the evidence selection.")
    end = min(offset + EVIDENCE_READ_WINDOW_CHARS, len(document))
    return {
        "content": document[offset:end],
        "content_hash": fingerprint,
        "offset": offset,
        "end": end,
        "total_chars": len(document),
        "next_offset": end if end < len(document) else None,
    }




async def aretained_search_ledger(
    deps: KernelDeps, run_id: str, result: dict[str, Any],
) -> dict[str, Any]:
    """Read material after the caller has authorized this run's result.

    Research exports its ledger with the report. Agent runs retain it in
    their evidence artifact, which is also the Canvas provenance source.
    Missing material stays empty; storage failures reach the caller.
    """
    from inqtrix.harness.contracts.ports import ArtifactNotFound

    ledger = result.get("web_search_ledger")
    if isinstance(ledger, dict):
        return ledger
    try:
        record, _ = await deps.control.get_artifact(
            run_id, f"art_{run_id[-12:]}_evidence",
        )
    except ArtifactNotFound:
        return {}
    ledger = record.payload.get("web_search_ledger")
    return ledger if isinstance(ledger, dict) else {}


def origins_to_read(deps: KernelDeps, run_ids: Iterable[str]) -> list[str]:
    """The origins whose retained evidence a read loads, each once, in the order named.

    Neither this run's own ledger nor the one its handover released
    needs a completed result: the released run is the parent this
    role works for, parked on the role while it reads. Demanding its
    finished result would shut the role out of the very evidence it
    was handed - its visibility was checked when it was hydrated.
    """
    held = (deps.run_id, deps.released_evidence_run_id)
    return [run_id for run_id in dict.fromkeys(run_ids) if not (run_id and run_id in held)]


async def aload_retained_origins(
    deps: KernelDeps, source_run_ids: Sequence[str]
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Authorize each retained origin, then read its completed result and search ledger.

    Origins are supplied by trusted reference/ledger records. Missing origins
    are returned explicitly so callers also exclude stale local projections.
    The current run's own ledger needs no terminal result to be readable, and
    neither does the ledger a role's handover released: that run is the
    parent the role works for, parked on it while it reads.

    It reads only and touches nothing the segment holds, so it may run on the
    loop: what it read joins the run afterwards (:func:`hand_over_ledgers`).

    Returns:
        Each readable origin's ``summary``, ``result`` and ``ledger`` by run id,
        and the origins that are no longer readable, in the order named.
    """
    loaded: dict[str, dict[str, Any]] = {}
    unavailable: list[str] = []
    store = getattr(deps.run_service, "run_store", None)
    for run_id in origins_to_read(deps, source_run_ids):
        try:
            if store is None:
                raise LookupError("retained result reader unavailable")
            summary = await store.aget(run_id, visible_to=deps.visible_to)
            result = await store.aresult(run_id, visible_to=deps.visible_to)
            if not isinstance(summary, dict) or not isinstance(result, dict):
                raise LookupError("invalid retained result")
            if summary.get("status") != "completed":
                raise LookupError("origin has no completed result")
            ledger = await aretained_search_ledger(deps, run_id, result)
        except Exception as exc:  # noqa: BLE001 — a visible partial read
            log.warning(
                "Evidence provenance unavailable (error_type=%s).",
                type(exc).__name__,
            )
            unavailable.append(run_id)
            continue
        loaded[run_id] = {"summary": summary, "result": result, "ledger": ledger}
    return loaded, unavailable


def unavailable_origins(run_ids: Iterable[str]) -> list[dict[str, str]]:
    """The gaps a selection shows for origins whose retained evidence was not readable."""
    return [
        {"source_run_id": run_id, "status": "unavailable", "reason": ORIGIN_UNAVAILABLE_REASON}
        for run_id in run_ids
    ]


async def hand_over_ledgers(deps: KernelDeps, ledgers: Mapping[str, Mapping[str, Any]]) -> None:
    """Let the search ledgers the origins retained join the run's ledger, in the order they were read.

    The write of a read: the kernel makes it after the read and before
    anything of it is rendered.
    """
    for ledger in ledgers.values():
        if ledger:
            await deps.register_web_search_ledger(dict(ledger))


async def load_retained_sources(
    deps: KernelDeps, source_run_ids: list[str]
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    """Authorize each retained origin before importing its completed result.

    The read (:func:`aload_retained_origins`), then the hand-over of the
    ledgers it read (:func:`hand_over_ledgers`).
    """
    loaded, unavailable = await aload_retained_origins(deps, source_run_ids)
    await hand_over_ledgers(deps, {run_id: data["ledger"] for run_id, data in loaded.items()})
    return (
        {run_id: {"summary": data["summary"], "result": data["result"]} for run_id, data in loaded.items()},
        unavailable_origins(unavailable),
    )






_RESEARCH_EVIDENCE_KEYS = (
    "evidence_contract_status", "confidence", "single_source_ratio",
    "omitted_evidence_record_count", "omitted_evidence_query_count",
)
"""Metrics of a research run every reader gets whenever the run recorded them."""

_RESEARCH_EVIDENCE_REASON_KEYS = (
    "evidence_contract_causes", "evidence_depth_gap_reasons",
    "confidence_cap", "confidence_cap_reasons",
    "cited_reference_count", "provider_only_reference_count",
)
"""Metrics that explain the contract; passed on only where they say something."""

# The research engine records the first three causes. ``evidence_depth_gap``
# is no cause it records: an active depth gap caps the confidence and names
# its own reasons there. A stored result can still carry the word as a
# cause, and it keeps reading in words.
_CONTRACT_CAUSE_WORDS = {
    "unknown_citation": "a cited link has no evidence record",
    "citation_without_claim": "a cited source carries no recorded statement",
    "algorithm_failure": "a processing step failed",
    "evidence_depth_gap": (
        "the evidence-depth check of the supported statements is not met"
    ),
}

# The words say what the engine counted, never more: a statement with a
# primary source counts as primary-sourced however many sources confirm it,
# so "not cross-checked" is not "confirmed by one source only".
_CAP_REASON_WORDS = {
    **_CONTRACT_CAUSE_WORDS,
    "source_context_only": "no cited sentence carries a recorded statement",
    "no_cross_checked_claims": (
        "none of the supported statements counts as cross-checked"
    ),
    "majority_single_source_claims": (
        "most supported statements cite a single source"
    ),
    "central_claim_single_quality_source": (
        "a statement with a figure rests on a single source"
    ),
}


def research_evidence_values(metrics: Mapping[str, Any]) -> dict[str, Any]:
    """The evidence state of a finished research run as a reader gets it.

    The status alone says too little: ``needs_review`` has three causes,
    ``clean`` can still carry a ceiling of the evidence-depth gap, and
    neither says anything about the material behind the cited sources. The
    values therefore carry cause, ceiling and basis wherever the
    run recorded them. A result stored before it recorded a basis says
    ``unknown`` instead of leaving the reader to assume one.
    """
    values = {key: metrics[key] for key in _RESEARCH_EVIDENCE_KEYS if key in metrics}
    values.update({
        key: metrics[key] for key in _RESEARCH_EVIDENCE_REASON_KEYS if metrics.get(key)
    })
    values["evidence_basis"] = str(metrics.get("evidence_basis") or "unknown")
    return values


def research_evidence_note(metrics: Mapping[str, Any]) -> str:
    """What a parent model reads about a research child's evidence state.

    Empty where no contract was audited. Otherwise one paragraph naming the
    status with its cause, the confidence with its ceiling and the ceiling's
    reason, and the material behind the child's cited sources. A clean child
    is not silent: ``clean`` says that the cited sources carry recorded
    statements and a cited sentence restates one, never that a statement
    was checked.
    """
    status = str(metrics.get("evidence_contract_status") or "")
    if status not in {"needs_review", "source_context_only", "clean"}:
        return ""
    values = research_evidence_values(metrics)
    if status == "needs_review":
        causes = [str(cause) for cause in values.get("evidence_contract_causes") or []]
        status += " (" + (
            "; ".join(_CONTRACT_CAUSE_WORDS.get(cause, cause) for cause in causes)
            or "cause not recorded"
        ) + ")"
    confidence = f"confidence {int(metrics.get('confidence', 0) or 0)}/10"
    cap = values.get("confidence_cap")
    if cap:
        reasons = "; ".join(
            _CAP_REASON_WORDS.get(str(reason), str(reason))
            for reason in values.get("confidence_cap_reasons") or []
        )
        confidence += f" (ceiling {cap}{': ' + reasons if reasons else ''})"
    cited = int(values.get("cited_reference_count", 0) or 0)
    provider_only = int(values.get("provider_only_reference_count", 0) or 0)
    basis = {
        "provider_context": (
            "what the search provider returned for the cited sources; the "
            "pages themselves were not read"
        ),
        "evidence": (
            "the stored material of the cited sources, not the search "
            "provider's context alone" + (
                f"; {provider_only} of {cited} carry what the search "
                "provider returned only"
                if provider_only else ""
            )
        ),
        "none": "none, the report cites no source",
    }.get(values["evidence_basis"], "not recorded")
    closing = (
        "'clean' says that the cited sources carry recorded statements and "
        "a cited sentence restates one, not that a statement was checked."
        if status == "clean"
        else "Name it as an open point, do not cite it as evidence."
    )
    return (
        f"Evidence state of the subtask: {status}, {confidence}. "
        f"Basis: {basis}. {closing}"
    )


def project_review_sources(
    references: list[dict[str, Any]],
    web_search_ledger: dict[str, Any],
    *,
    unavailable: Iterable[dict[str, str]] = (),
) -> dict[str, Any]:
    """The review's view of references: every projected source names its basis id.

    Origin-neutral: a finding names its ground as ``source:<reference_id>``
    (:data:`~inqtrix.agents.critic_phase.SOURCE_BASIS_PREFIX`), whichever
    run's ledger the reference comes from.
    """
    from inqtrix.agents.kernel.deps import KernelDeps

    context = project_evidence_context(
        references, web_search_ledger, unavailable=list(unavailable),
    )
    for item in context["sources"]:
        reference_id = KernelDeps.ledger_id(item["reference"])
        # A ledger that files by content hash stores no id on the record;
        # the projection names it, so text and basis id meet in one place.
        item["reference"] = {**item["reference"], "reference_id": reference_id}
        item["basis_id"] = SOURCE_BASIS_PREFIX + reference_id
    return context


READING_RECORD_METHOD = (
    "What the server read in one whole-document analysis of a subtask; server "
    "facts only. documents lists the documents analysed; documents_found counts "
    "every document the subtask's searches found (documents_not_selected of "
    "them were not selected; already_read ones an earlier round read, or "
    "could not open, and were not read here), out of collection_documents in "
    "the searched scope when that count is known. already_read lists found "
    "documents an earlier round of this run already read (state read_to_end, "
    "budget: a re-read would exceed the run's reading budget, beyond_reread: "
    "a re-read cannot reach what stayed unread); an entry with a failure was "
    "never read: every earlier reading of it failed before its first section "
    "with that code, and it was not tried again. This subtask read none of "
    "them, so its criteria were not asked of them. text_read_to_end: every "
    "character of the stored text "
    "of that version was analysed. document_complete: in addition, nothing is "
    "known to be missing from that stored text (no page without a text layer, "
    "extraction recorded). passages_verified: passages checked verbatim against "
    "the document and tied to a stored text section with a verified position; "
    "verified_sources names those sections. passages_not_taken_over: named "
    "passages that did not become evidence, by status - not_in_window (not "
    "verbatim in the section read), too_long and too_short (not checked), "
    "spans_chunks (verbatim, but across two stored text sections), "
    "chunk_unverified (verbatim, but no stored section with a verified position "
    "holds it), chunk_stale (only a section of an older version holds it). "
    "windows_possibly_more: sections that reached the shared passage limit or the threshold "
    "for one criterion, or reported more passages. absence_blocked_by: "
    "everything that prevents the statement that these documents hold nothing "
    "further on the subtask's criteria; its row documents_not_selected counts "
    "both the documents not selected and the already_read ones. source_bound "
    "marks a limit of the stored document version that every re-reading "
    "returns again."
)
"""Describes the reading record; the rule how a review may use it is part
of the trusted review rubric, never of the fenced diagnostic."""

ANALYSIS_RECORD_METHOD = (
    "What the server read in one document analysis this run ran itself (the tool "
    "{tool:documents.analyze}); server facts only. task.objective and task.criteria are "
    "the objective and the fields the run named; every section of each document "
    "was asked for them. documents lists the documents the call named; "
    "documents_found counts them, documents_not_selected and already_read stay "
    "empty, and collection_documents counts the documents in the run's "
    "collections when that count is known. text_read_to_end: every character of "
    "the stored text of that version was analysed. document_complete: in "
    "addition, nothing is known to be missing from that stored text (no page "
    "without a text layer, extraction recorded). passages_verified: passages "
    "checked verbatim against the document and tied to a stored text section with "
    "a verified position; verified_sources names those sections. "
    "passages_not_taken_over: named passages that did not become evidence, by "
    "status - not_in_window, too_long, too_short, spans_chunks, chunk_unverified, "
    "chunk_stale. windows_possibly_more: sections that reached the shared passage limit "
    "or the threshold for one field, or reported more passages. "
    "absence_blocked_by: everything that prevents the statement that these "
    "documents hold nothing further on the fields. source_bound marks a limit of "
    "the stored document version that every re-reading returns again."
)
"""Describes the reading record of an analysis the run itself ran."""


def document_analysis_diagnostic(
    report: dict[str, Any],
    *,
    run_id: str,
    task_id: str,
    title: str,
    objective: str,
    evidence: list[dict[str, Any]],
    language: str,
    title_key: str = "review_diagnostic_document_analysis",
    method: str = READING_RECORD_METHOD,
) -> dict[str, Any] | None:
    """The reading record of one document analysis as a review diagnostic.

    The one builder, for a kernel run's own analyses and for the stored
    analyses of an older mission's plan. Server facts of the stored report
    only: no summary, claim, quote or verdict of the analysis model. The
    title and objective and the report's questions (what every window was
    asked) are model or plan text; document titles and that text have
    their fence delimiters defused. ``language`` gives the record its reader
    title and names the document of every blocker, so a review that quotes a
    limit can say WHICH document it belongs to without printing an id.
    ``None`` when the record is no reading (:func:`~inqtrix.knowledge.
    reading.has_reading`); a record that found only documents an
    earlier round already read is one.
    """
    from inqtrix.agents.kernel.deps import KernelDeps
    from inqtrix.harness.contracts.untrusted_content import neutralize_fence_delimiters

    if not has_reading(report):
        return None
    documents = list(report.get("documents") or [])
    not_selected = list(report.get("not_selected") or [])
    already_read = list(report.get("already_read") or [])
    complete, absence_supported = reading_predicates(report)
    # The reader name per document id, the same one the task's own lines use.
    names = document_reader_names(report, language)
    return {
        "basis_id": f"{DIAGNOSTIC_BASIS_PREFIX}{run_id}:{task_id}:document_analysis",
        "title": t(
            {"language": language},
            title_key,
            title=neutralize_fence_delimiters(title),
        ),
        "source_run_id": run_id,
        "mission_run_id": run_id,
        "task_id": task_id,
        "scope": "document_analysis",
        "method": method,
        "values": {
            "task": {
                "task_id": task_id,
                "title": neutralize_fence_delimiters(title),
                "objective": neutralize_fence_delimiters(objective),
                "criteria": [
                    neutralize_fence_delimiters(str(item)) for item in report.get("questions") or []
                ],
            },
            "documents": [
                {
                    "document_id": str(document.get("document_id") or ""),
                    "title": neutralize_fence_delimiters(str(document.get("title") or "")),
                    "version": str(document.get("version") or ""),
                    "characters": int(document.get("total_chars") or 0),
                    "failure": str(document.get("failure") or ""),
                    "text_read_to_end": bool(document.get("text_read_to_end")),
                    "document_complete": document_complete(document),
                    "windows_analysed": int(document.get("windows_analysed") or 0),
                    "windows_planned": int(document.get("windows_planned") or 0),
                    "unanalysed_ranges": [
                        {"start": gap["start"], "end": gap["end"], "reason": gap["reason"]}
                        for gap in document.get("unanalysed") or []
                    ],
                    "extraction_status": str(document.get("extraction_status") or "none"),
                    "pages": document.get("pages"),
                    "pages_without_text": list(document.get("pages_without_text") or []),
                    "passages_verified": int(document.get("findings_cited") or 0),
                    "passages_not_taken_over": dict(document.get("findings_rejected") or {}),
                    "passages_over_limit": int(document.get("findings_over_limit") or 0),
                    "windows_possibly_more": int(document.get("windows_possibly_more") or 0),
                }
                for document in documents
            ],
            "verified_sources": sorted(
                {SOURCE_BASIS_PREFIX + KernelDeps.ledger_id(ref)
                 for ref in evidence if KernelDeps.ledger_id(ref)}
            ),
            "already_read": [
                {
                    "document_id": str(entry.get("document_id") or ""),
                    "title": neutralize_fence_delimiters(str(entry.get("title") or "")),
                    "version": str(entry.get("version") or ""),
                    "state": str(entry.get("state") or ""),
                    "failure": str(entry.get("failure") or ""),
                }
                for entry in already_read
            ],
            "documents_found": len(documents) + len(not_selected) + len(already_read),
            "documents_not_selected": len(not_selected),
            "collection_documents": report.get("collection_documents"),
            "complete": complete,
            "absence_supported": absence_supported,
            # The reader copy of the blockers: the same rows, each with the
            # document a reader can name. A limit of the whole analysis has
            # no document and keeps the empty title it already carries.
            "absence_blocked_by": [
                {**blocker, "document_title": names.get(blocker["document_id"], "")}
                for blocker in reading_blockers(report)
            ],
            # Reader sentences in English, like every diagnostic value: the
            # review reads what the searches reported, never a code.
            "retrieval_warnings": search_notice_lines(
                stored_search_notices(report.get("retrieval_warnings")), "en"
            ),
        },
    }


def build_review_evidence(
    deps: KernelDeps,
    references: list[dict[str, Any]],
    *,
    language: str,
) -> dict[str, Any]:
    """One review snapshot, with existing result/task diagnostics kept scoped.

    The origins read are the runs the *references* come from. A stored
    mission run among the origins contributes the readings of its latest
    plan.
    ``language`` is the answer language of the run under review: every
    diagnostic carries the title a reader sees when the verdict names it.
    """
    from inqtrix.harness.contracts.ports import PlanNotFound
    from inqtrix.agents.kernel.deps import run_coro
    from inqtrix.harness.contracts.untrusted_content import neutralize_fence_delimiters

    words = {"language": language}
    loaded, unavailable = run_coro(load_retained_sources(deps, reference_origins(references)))
    context = project_review_sources(
        references, deps.web_search_ledger, unavailable=unavailable,
    )
    diagnostics: list[dict[str, Any]] = []
    for run_id, data in loaded.items():
        metrics = data["result"].get("metrics")
        if isinstance(metrics, dict) and metrics.get("evidence_contract_status"):
            diagnostics.append({
                "basis_id": DIAGNOSTIC_BASIS_PREFIX + run_id,
                "title": t(words, "review_diagnostic_research_run"),
                "source_run_id": run_id, "scope": "research_run",
                "values": research_evidence_values(metrics),
            })
        if data["summary"].get("mode") != "workspace_agent":
            continue
        try:
            _, tasks = run_coro(deps.control.get_plan(run_id))
        except PlanNotFound:
            continue
        except Exception as exc:  # noqa: BLE001 — retain an explicit diagnostic gap
            log.warning("Task diagnostics could not be read (error_type=%s).", type(exc).__name__)
            context["unavailable_origins"].append({
                "source_run_id": run_id, "status": "diagnostics_unavailable",
                "reason": "Task diagnostics not readable.",
            })
            continue
        for task in tasks:
            values = task.result_payload or {}
            analysis = values.get("document_analysis") or {}
            if has_reading(analysis):
                reading = document_analysis_diagnostic(
                    analysis,
                    run_id=run_id,
                    task_id=task.task_id,
                    title=task.title,
                    objective=task.objective or task.title,
                    evidence=[dict(ref) for ref in values.get("evidence") or [] if isinstance(ref, dict)],
                    language=language,
                )
                if reading is not None:
                    diagnostics.append(reading)
            # Only a LIMIT is an open point; a duplicate collapse protects
            # the evidence and is no finding for the review.
            notes = search_notice_lines(
                stored_search_notices(values.get("search_notices")), "en",
                severity="limit",
            )
            if (
                not values.get("evidence_contract_status")
                and not values.get("omitted_evidence_count")
                and not notes
            ):
                continue
            diagnostics.append({
                "basis_id": f"{DIAGNOSTIC_BASIS_PREFIX}{run_id}:{task.task_id}",
                "title": t(
                    words, "review_diagnostic_mission_task",
                    title=neutralize_fence_delimiters(task.title),
                ),
                "source_run_id": task.child_run_id, "mission_run_id": run_id,
                "task_id": task.task_id, "scope": "mission_task",
                "values": {
                    **{key: values[key] for key in (
                        "evidence_contract_status", "confidence", "single_source_ratio",
                        "omitted_evidence_count", "omitted_evidence_query_count",
                    ) if key in values},
                    # What the task's searches reported as a limit, as
                    # reader sentences in English like the rest of this
                    # review's diagnostics.
                    **({"search_notes": notes} if notes else {}),
                },
            })
    context["run_diagnostics"] = diagnostics
    return context


def run_reading_diagnostics(
    run_id: str,
    entries: Iterable[dict[str, Any]],
    *,
    titles: dict[str, str],
    language: str,
) -> list[dict[str, Any]]:
    """What a run itself read of each source version, as review diagnostics.

    One diagnostic per entry of the run's coverage ledger
    (:meth:`~inqtrix.agents.context_sources.SourceCoverageLedger.entries`)
    whose source a review may re-read and of which the run transferred any
    text: the ranges it read, the ranges it left and whether it read the
    whole text. The record states what the server transferred, never what
    the run understood. *titles* names a source by its id; an untitled
    source is named by its id.
    """
    from inqtrix.agents.work_profiles import RELEASED_SOURCE_KINDS
    from inqtrix.harness.contracts.untrusted_content import neutralize_fence_delimiters

    words = {"language": language}
    diagnostics: list[dict[str, Any]] = []
    for entry in entries:
        if entry["kind"] not in RELEASED_SOURCE_KINDS or not entry["read_units"]:
            continue
        source_id = str(entry["source_id"])
        version = str(entry["version"] or "")
        digest = hashlib.sha1(version.encode("utf-8")).hexdigest()[:8]
        diagnostics.append({
            "basis_id": (
                f"{DIAGNOSTIC_BASIS_PREFIX}{run_id}:reading:{entry['kind']}:{source_id}:{digest}"
            ),
            "title": t(
                words, "review_diagnostic_run_reading",
                title=neutralize_fence_delimiters(titles.get(source_id) or source_id),
            ),
            "source_run_id": run_id, "scope": "run_reading",
            "values": {
                "source": entry["kind"], "version": version, "unit": entry["unit"],
                "total": entry["total"],
                "read_ranges": [list(pair) for pair in entry["read_ranges"]],
                "unread_ranges": [list(pair) for pair in entry["unread_ranges"]],
                "read_completely": bool(entry["complete"]),
            },
        })
    return diagnostics


CALL_RECORD_SCOPES = frozenset({"run_approval", "run_editor_proposal", "run_tool_use"})
"""The scopes of the review diagnostics that record what a run did: its calls, its proposals to
editor documents and the user's decisions on them. Such a record is no source a statement could
rest on."""


def run_tool_use_diagnostic(run_id: str, messages: Iterable[Any], *, language: str) -> dict[str, Any]:
    """Which tools this run called and how often, as one review diagnostic.

    Counted from the run's tool messages as its checkpoint holds them, success only like the
    run's source counters: a call that failed or that the user refused ran no tool. A run that
    called none gets the record too, so a requirement on the procedure, such as an answer
    without web search, is checkable.
    """
    from inqtrix.harness.contracts.markers import failed_tool_message

    calls = Counter(
        str(getattr(message, "name", "") or "")
        for message in messages
        if getattr(message, "type", "") == "tool" and not failed_tool_message(message)
    )
    return {
        "basis_id": f"{DIAGNOSTIC_BASIS_PREFIX}{run_id}:tool_use",
        "title": t({"language": language}, "review_diagnostic_run_tool_use"),
        "source_run_id": run_id, "scope": "run_tool_use",
        "values": {"tool_calls": dict(sorted(calls.items()))},
    }


def run_editor_proposal_diagnostics(run_id: str, messages: Iterable[Any], *, language: str) -> list[dict[str, Any]]:
    """What this run proposed to editor documents, one review diagnostic per proposal that ran.

    Read from the record a proposal's own result carries
    (:data:`~inqtrix.agents.kernel.projections.editor.EDITOR_PROPOSAL_RECORD`): the document, the
    content mode the run's read of it found and the edits of the executed call. The review can check
    what a proposal adds or replaces and that it changes nothing else. A call that failed or that
    the user refused carries no such record.
    """
    from inqtrix.agents.kernel.projections.editor import EDITOR_PROPOSAL_RECORD
    from inqtrix.harness.contracts.markers import failed_tool_message
    from inqtrix.harness.contracts.untrusted_content import neutralize_fence_delimiters

    words = {"language": language}
    diagnostics: list[dict[str, Any]] = []
    for message in messages:
        artifact = getattr(message, "artifact", None)
        record = artifact.get(EDITOR_PROPOSAL_RECORD) if isinstance(artifact, dict) else None
        if not isinstance(record, dict) or getattr(message, "type", "") != "tool" or failed_tool_message(message):
            continue
        document_id = str(record.get("document_id") or "")
        call_id = str(getattr(message, "tool_call_id", "") or "")
        diagnostics.append({
            "basis_id": f"{DIAGNOSTIC_BASIS_PREFIX}{run_id}:editor_proposal:{call_id}",
            "title": t(
                words, "review_diagnostic_run_editor_proposal",
                title=neutralize_fence_delimiters(str(record.get("title") or "") or document_id),
            ),
            "source_run_id": run_id, "scope": "run_editor_proposal",
            "values": {
                "document_id": document_id,
                "content_mode": str(record.get("content_mode") or ""),
                "edits": list(record.get("edits") or []),
            },
        })
    return diagnostics


def run_approval_diagnostics(run_id: str, approvals: Iterable[Any], *, language: str) -> list[dict[str, Any]]:
    """What the user decided on this run's tool calls, as review diagnostics.

    One per decided approval of tool calls (``ApprovalRecord`` of kind ``tool``): the calls the
    run asked to make and whether the user approved, edited or refused them. A refused call never
    ran; the review reads it as the user's decision, not as something it left unchecked.
    """
    words = {"language": language}
    diagnostics: list[dict[str, Any]] = []
    for record in approvals:
        if record.kind != "tool" or record.status == "pending":
            continue
        tools = [
            str(action["tool"])
            for action in (record.payload or {}).get("actions") or []
            if isinstance(action, dict) and action.get("tool")
        ]
        diagnostics.append({
            "basis_id": f"{DIAGNOSTIC_BASIS_PREFIX}{run_id}:approval:{record.approval_id}",
            "title": t(words, "review_diagnostic_run_approval", title=", ".join(tools) or record.approval_id),
            "source_run_id": run_id, "scope": "run_approval",
            "values": {"decision": record.status, "tools": tools},
        })
    return diagnostics


def run_analysis_diagnostics(
    run_id: str,
    records: Iterable[Mapping[str, Any]],
    *,
    references: Iterable[Mapping[str, Any]],
    language: str,
    tool_names: Mapping[str, str],
) -> list[dict[str, Any]]:
    """The reading record of each document analysis this run ran, as review diagnostics.

    One per record of ``analyze_document`` (``agents.document_table``),
    built by the same :func:`document_analysis_diagnostic` as the reading
    record of a stored mission's analysis, with the method text of an
    analysis the run ran itself. *references* is the run's
    evidence ledger: a record's verified sources are the entries its
    findings name. The title is the run's own objective, shortened.
    """
    from inqtrix.harness.contracts.shortening import shorten_visibly
    from inqtrix.text import LOG_CUT_MARKER

    ledger = [dict(ref) for ref in references]
    diagnostics: list[dict[str, Any]] = []
    for index, record in enumerate(records, start=1):
        named = {str(finding.get("reference_id") or "") for finding in record.get("findings") or []}
        objective = " ".join(str(record.get("objective") or "").split())
        reading = document_analysis_diagnostic(
            dict(record),
            run_id=run_id,
            task_id=str(record.get("call_id") or index),
            title=shorten_visibly(objective, 80, marker=LOG_CUT_MARKER),
            objective=objective,
            evidence=[ref for ref in ledger if str(ref.get("reference_id") or "") in named],
            language=language,
            title_key="review_diagnostic_run_analysis",
            method=render_tool_names(ANALYSIS_RECORD_METHOD, tool_names),
        )
        if reading is not None:
            diagnostics.append(reading)
    return diagnostics


def own_review_diagnostics(
    deps: KernelDeps, *, titles: dict[str, str], language: str,
) -> list[dict[str, Any]]:
    """What this run read itself, for its review: the windows its readers
    transferred (:func:`run_reading_diagnostics`) and the documents its
    analyses read (:func:`run_analysis_diagnostics`)."""
    with deps._evidence_lock:
        references = list(deps.evidence_refs.values())
    return [
        *run_reading_diagnostics(
            deps.run_id, deps.source_coverage.entries(), titles=titles, language=language,
        ),
        *run_analysis_diagnostics(
            deps.run_id, deps.document_analyses, references=references, language=language,
            tool_names=deps.tool_names,
        ),
    ]


def review_released_sources(deps: KernelDeps, *, titles: dict[str, str]) -> list[dict[str, str]]:
    """What the review role may re-read: what this run reached, once per source version.

    The sources its readers transferred text of, and every document one of
    its analyses opened: the server read that document for the run, so the
    role may check what the run says about it. Each as ``{kind, source_id,
    version, title}``; *titles* names a source by its id.
    """
    from inqtrix.agents.document_table import analysed_documents
    from inqtrix.agents.work_profiles import RELEASED_SOURCE_KINDS

    released: dict[tuple[str, str, str], dict[str, str]] = {}

    def release(kind: str, source_id: str, version: str) -> None:
        released.setdefault((kind, source_id, version), {
            "kind": kind, "source_id": source_id, "version": version, "title": titles.get(source_id, ""),
        })

    for entry in deps.source_coverage.entries():
        if entry["kind"] in RELEASED_SOURCE_KINDS and entry["read_units"] > 0:
            release(str(entry["kind"]), str(entry["source_id"]), str(entry["version"] or ""))
    for entry in analysed_documents(deps.document_analyses):
        release("knowledge_document", entry["document_id"], entry["version"])
    return list(released.values())


def own_reading_outputs(
    output_ids: Iterable[str], canvases: dict[str, Any], *, run_id: str,
) -> set[str]:
    """The outputs a run's own reading record belongs to: its chat answer and
    the canvases this run wrote. A canvas another run wrote (the memo of a
    stored mission run) carries that run's reading record, never this
    one's."""
    return {
        output_id for output_id in output_ids
        if output_id == "chat"
        or getattr(canvases.get(output_id), "run_id", "") == run_id
    }


def narrow_review_evidence(
    evidence: dict[str, Any], basis_ids: Iterable[str],
) -> dict[str, Any]:
    """The review snapshot cut down to the bases the findings name.

    The revision repairs named passages from named bases. The whole ledger
    adds nothing to that and costs as much as the review itself.
    """
    wanted = set(basis_ids)
    sources = [item for item in evidence["sources"] if item.get("basis_id") in wanted]
    query_ids = {
        str(context.get("query_id") or "")
        for item in sources
        for context in item.get("citation_contexts") or []
    }
    return {
        **evidence,
        "sources": sources,
        "searches": {
            key: row for key, row in (evidence.get("searches") or {}).items()
            if key in query_ids
        },
        "run_diagnostics": [
            item for item in evidence.get("run_diagnostics") or []
            if item.get("basis_id") in wanted
        ],
    }


def _selected_search(deps: KernelDeps, query_id: str) -> dict[str, Any]:
    """A copy of the stored search *query_id* as the run holds it now."""
    with deps._evidence_lock:
        selected = deepcopy((deps.web_search_ledger.get("searches") or {}).get(query_id))
    if not isinstance(selected, dict):
        raise ValueError("Unknown query_id; read the evidence index first.")
    return selected


def selection_origins(
    deps: KernelDeps, *, reference_id: str = "", query_id: str = ""
) -> list[str]:
    """The other runs a selection's evidence comes from, resolved against the run's own ledger.

    The kernel resolves it before the evidence store reads what those runs
    retained (:func:`origins_to_read`).

    Raises:
        ValueError: The selection names both ids, or an id the run does not hold.
    """
    if reference_id and query_id:
        raise ValueError("Choose reference_id OR query_id, not both.")
    if reference_id:
        return origins_to_read(deps, reference_origins(deps.resolve_reference_ids([reference_id])))
    if query_id:
        selected = _selected_search(deps, query_id)
        return origins_to_read(deps, [selected["source_run_id"]] if selected.get("source_run_id") else [])
    return []


async def _hand_over_selection(
    deps: KernelDeps,
    *,
    query_id: str,
    ledgers: Mapping[str, Mapping[str, Any]],
    unavailable: Sequence[str],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """The writes of a read, made before anything of it is rendered.

    The ledgers the origins retained join the run's ledger. A stored search
    answer from a readable origin hands its sources to the run as well.

    Returns:
        The selected search as the run held it before the hand-over, and the
        sources it handed over; ``None`` and none for every other selection.
    """
    selected = _selected_search(deps, query_id) if query_id else None
    await hand_over_ledgers(deps, ledgers)
    if selected is None or unavailable:
        return selected, []
    # Only the explicitly selected search can introduce additional known
    # references. Reading does not assign claim verification or answer use.
    refs = [
        {
            "url": item.get("url"),
            "title": item.get("title"),
            "provider_snippet": item.get("snippet"),
            "grounded_support": item.get("grounded_support"),
        }
        for item in (selected.get("citations") or [])
        if isinstance(item, dict) and item.get("url")
    ]
    # Re-reading a stored search hands its references to the run; it
    # does not search again, so they are not what this run gathered.
    return selected, await deps.register_web_search_ledger(
        {"searches": {query_id: selected}}, refs, gathered=False,
    )


async def read_registered_evidence(
    deps: KernelDeps,
    *,
    reference_id: str = "",
    query_id: str = "",
    ledgers: Mapping[str, Mapping[str, Any]],
    unavailable: Sequence[str],
) -> dict[str, Any]:
    """Index retained evidence or resolve one registered selection, after the store read its origins.

    The kernel calls it with what the evidence store read of the selection's
    origins (*ledgers*, *unavailable*).
    The writes come first, so that every label the text shows exists; the
    selection is then read from what the run holds and nothing more is written.
    """
    if reference_id and query_id:
        raise ValueError("Choose reference_id OR query_id, not both.")
    selected, registered = await _hand_over_selection(
        deps, query_id=query_id, ledgers=ledgers, unavailable=unavailable,
    )
    gaps = unavailable_origins(unavailable)
    if reference_id:
        references = deps.resolve_reference_ids([reference_id])
        return project_evidence_context(
            references, deps.web_search_ledger, unavailable=gaps,
        )
    if selected is not None:
        if gaps:
            return {"sources": [], "searches": {}, "unavailable_origins": gaps}
        context = project_evidence_context(
            registered, {"searches": {query_id: selected}},
        )
        # A source-less provider response is still readable, but not citable.
        context["searches"] = {query_id: selected}
        return context
    with deps._evidence_lock:
        searches = deepcopy(deps.web_search_ledger.get("searches") or {})
        references = deepcopy(list(deps.evidence_refs.values()))
    return {
        "references": [
            {key: ref.get(key) for key in (
                "reference_id", "label", "title", "url", "document_id",
                "source_run_ids", "query_ids",
            )}
            for ref in references
        ],
        "searches": [
            {"query_id": key, "query": row.get("query"), "status": row.get("status")}
            for key, row in searches.items() if isinstance(row, dict)
        ],
    }


@dataclass(frozen=True)
class KernelEvidencePort:
    """What other runs retained, read for the kernel segment of *deps* (an ``EvidenceStorePort``).

    It only reads: it takes no lock of the segment and writes nothing to it.
    The kernel hands what it read to the run afterwards
    (:func:`read_registered_evidence`).
    """

    deps: Any

    async def read_view(self, ctx: Any, *, run_ids: Sequence[str]) -> RetainedEvidence:
        loaded, unavailable = await aload_retained_origins(self.deps, run_ids)
        return RetainedEvidence(
            ledgers={run_id: data["ledger"] for run_id, data in loaded.items()},
            unavailable=tuple(unavailable),
        )
