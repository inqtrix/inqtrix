"""What the kernel still does around ``research.report.read``.

The segment's port to the stored reports, and the report as the text the model reads, its
sources taken over into the run's evidence.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from inqtrix.agents.kernel.deps import KernelDeps
from inqtrix.agents.kernel.projections.children import _merge_child_evidence
from inqtrix.agents.kernel.projections.common import _evidence_ids, _offload_bulky_result
from inqtrix.harness.contracts.errors import OperationError
from inqtrix.harness.contracts.ports import ResearchReport
from inqtrix.harness.contracts.untrusted_content import untrusted_fence as _untrusted_fence

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class KernelReportsPort:
    """The research reports of the kernel segment *deps* (a ``ResearchReportsPort``).

    It reads the run store with the actor's visibility, on the loop, and takes no lock of the segment.
    """

    deps: Any

    async def read(self, report_id: str) -> ResearchReport:
        deps = self.deps
        store = getattr(deps.run_service, "run_store", None)
        if store is None:
            raise OperationError.domain(
                "research.reports_unavailable", "Research reports are not readable in this instance."
            )
        try:
            summary = await store.aget(report_id, visible_to=deps.visible_to)
            payload = await store.aresult(report_id, visible_to=deps.visible_to)
        except Exception as exc:  # noqa: BLE001 - a visible tool error
            log.warning("read_research_report failed (run=%s, error_type=%s).", deps.run_id, type(exc).__name__)
            raise OperationError.domain(
                "research.report_unreadable", f"Report {report_id} is not readable: {type(exc).__name__}."
            ) from exc
        ledger = payload.get("web_search_ledger")
        return ResearchReport(
            report_id=report_id,
            status=str(summary.get("status") or ""),
            question=str(summary.get("question") or ""),
            question_clipped=bool(summary.get("question_clipped")),
            answer=str(payload.get("answer") or ""),
            references=tuple(dict(ref) for ref in (payload.get("references") or [])),
            web_search_ledger=ledger if isinstance(ledger, dict) else None,
        )


def report_read_input(deps: KernelDeps, tool_call_id: str, args: Mapping[str, Any]) -> Mapping[str, object] | str:
    """The read of a report the user attached; any other id is refused as before.

    Only what the user attached to this run: otherwise the model could read any run id it can
    see, and the attachment is the consent, not the visibility.
    """
    wanted = str(args.get("report_id") or "").strip()
    if wanted not in set(deps.attached_report_ids or ()):
        attached = ", ".join(deps.attached_report_ids or ()) or "(none)"
        return f"The report {wanted or '(empty)'} is not attached to this assignment. Attached are: {attached}."
    return {"report_id": wanted}


async def report_read_text(deps: KernelDeps, output: Any) -> tuple[str, Mapping[str, object]]:
    """What the model reads of an attached report: its text with the run's labels and its evidence."""
    from inqtrix.agents.prompts import REPORT_TITLE_SOURCE, attached_report_title
    from inqtrix.evidence import attach_web_search_lineage

    references = [dict(ref) for ref in output.references]
    if isinstance(output.web_search_ledger, dict):
        await deps.register_web_search_ledger(output.web_search_ledger)
        references = attach_web_search_lineage(references, output.web_search_ledger)
    # The SAME merge the child-run path uses: register the report's references in this run's
    # ledger and translate the labels in the text. The model is never handed a mapping: a
    # verbatim-copied [E3] would be invisible to the citation check, and a copied [W3] would
    # silently resolve to a DIFFERENT source.
    body, rename_note, source_lines, ids = await _merge_child_evidence(
        deps, output.answer, references, gathered=False
    )
    # A report has no title of its own (no H1 anywhere in the corpus): the run's question is
    # what the UI shows, so it is the name here. It is stored text, sometimes another user's
    # and several lines long: like in the first message it stands in a fence, never on the
    # server's own lines of this answer.
    title = attached_report_title({
        "title": str(output.question or output.report_id).strip(),
        "title_clipped": bool(output.question_clipped),
    })
    text = (
        f"Research report {output.report_id}\n"
        "Title (stored text, sometimes written by another user):\n"
        f"{_untrusted_fence(title, REPORT_TITLE_SOURCE)}\n"
        f"Sources in the report: {len(references)}\n\n"
        f"{_untrusted_fence(body, 'research-report')}{rename_note}"
        + (f"\n\nEvidence:\n{source_lines}" if source_lines else "")
    )
    text = await _offload_bulky_result(deps, text, tool="read_research_report", reference_lines=source_lines)
    return text, _evidence_ids(ids)
