"""What the kernel still does around ``documents.analyze``.

Before the analysis it checks that a role run may re-read each document it names; after it,
the analysis becomes the text the model reads, its evidence registered with the run.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from inqtrix.agents.kernel.deps import KernelDeps
from inqtrix.agents.kernel.projections.common import (
    _fail_unless_released,
    _knowledge_material,
    _offload_bulky_result,
    _evidence_ids,
    _ref_note,
)
from inqtrix.harness.contracts.untrusted_content import untrusted_fence as _untrusted_fence


def analyze_document_input(deps: KernelDeps, tool_call_id: str, args: Mapping[str, Any]) -> Mapping[str, object]:
    """The analysis of knowledge documents, once a role run may re-read each one it names; a block fails the call.

    A named id is checked as the analysis reads it, trimmed; an empty one is refused by the analysis's own rules.
    """
    for document_id in args.get("document_ids") or []:
        if str(document_id).strip():
            _fail_unless_released(deps, "knowledge_document", str(document_id).strip())
    return dict(args)


async def analyze_document_text(deps: KernelDeps, output: Any) -> tuple[str, Mapping[str, object]]:
    """The table of one analysis with the verified text of its cited sections, its record and the documents it opened.

    The record stays with the run also when the reading delivered nothing: the windows it
    claimed stay booked. Such a reading reads as a failed step and counts no use of a source.
    """
    from inqtrix.agents.document_table import (
        RECORD_KEY,
        analysis_failure,
        analysis_text,
        evidence_split,
        reading_record,
    )

    report = output.report
    registered = {
        str(ref.get("reference_id") or ""): ref
        for ref in ((await deps.register_references(list(output.evidence))) if output.evidence else [])
    }
    sections = {
        (str(evidence["document_id"]), int(evidence["chunk_index"])):
            registered.get(deps.reference_id(evidence), evidence)
        for evidence in output.evidence
    }
    record = reading_record(
        report,
        objective=output.objective,
        references={key: str(ref.get("reference_id") or "") for key, ref in sections.items()},
        call_id=output.call_id,
    )
    deps.remember_document_analysis(record)
    numbers = {document.document_id: index for index, document in enumerate(report.documents, start=1)}

    def evidence_note(ref: dict[str, Any]) -> str:
        page = ref.get("page_number")
        return (
            f"{_ref_note(ref)} — document {numbers.get(str(ref.get('document_id') or ''), '?')}"
            + (f", page {page}" if page else "")
        )

    shown, rest = evidence_split(list(sections.values()))
    window_limited = any(
        gap.reason == "window_limit" for document in report.documents for gap in document.unanalysed
    )
    text = analysis_text(
        report, record,
        labels={
            str(ref.get("reference_id") or ""): str(ref.get("label") or "")
            for ref in sections.values() if ref.get("label")
        },
        evidence_blocks=[
            f"{evidence_note(ref)}\n{_untrusted_fence(str(ref.get('excerpt') or ''), 'knowledge-base')}"
            for ref in shown
        ],
        overflow_lines=[f"- {evidence_note(ref)}" for ref in rest],
        scope_documents=report.collection_documents,
        tool_names=deps.tool_names,
        run_windows=(
            (deps.document_windows_used, int(deps.platform.document_analysis_max_windows_per_run))
            if window_limited else None
        ),
    )
    if output.stop_reason is not None:
        text = f"Partial reading: {output.stop_reason.value} budget reached. Name the uncovered ranges.\n\n{text}"
    failure = analysis_failure(report, output.halted)
    if failure:
        # A failed step under the contract of the tool texts; the record stays.
        text = f"Tool error ({failure}): the analysis read nothing it could report.\n\n{text}"
    else:
        deps.record_source_tool_use("knowledge")
    artifact: dict[str, Any] = {RECORD_KEY: record, **_evidence_ids(registered)}
    if output.opened:
        artifact.update(_knowledge_material(*output.opened.items()))
    return (
        await _offload_bulky_result(
            deps,
            text,
            tool="analyze_document",
            reference_lines="\n".join(f"- {evidence_note(ref)}" for ref in sections.values()),
        ),
        artifact,
    )
