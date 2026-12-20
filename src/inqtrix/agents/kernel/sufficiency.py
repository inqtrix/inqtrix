"""The product's judgement of a run's evidence before the next model turn: advice, or nothing.

After enough successful source-tool calls (adaptive threshold, deep raises it), one cheap fast-tier
judgement summarizes coverage, and the advice tells the model to either answer now or search ONLY
for the named gaps. Advisory by design: the hard stops stay the tool budget and the recursion
ceiling. Simple runs below the threshold NEVER pay a judge call. The runtime places the advice before the next turn
(:class:`~inqtrix.harness.contracts.segments.SegmentProduct`).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING

from inqtrix.agents.prompts import HARNESS_NOTE_PREFIX
from inqtrix.harness.contracts.events import SUFFICIENCY_JUDGED_EVENT
from inqtrix.harness.contracts.segments import SufficiencyAdvice

if TYPE_CHECKING:
    from inqtrix.agents.kernel.deps import KernelDeps

log = logging.getLogger(__name__)


async def sufficiency_advice(deps: "KernelDeps", judged: Sequence[int]) -> SufficiencyAdvice | None:
    """The advice on the evidence so far, or ``None`` where the run is not due for a judgement.

    *judged* are the evidence states earlier advice was given for, read from the model's view: a
    state judged before (a park/resume replay, a turn without new source evidence) is not judged
    again, and the run gets at most the configured number of judgements.
    """
    platform = deps.platform
    if not platform.kernel_sufficiency_gate:
        return None
    uses = deps.tool_use_counts.get("web", 0) + deps.tool_use_counts.get(
        "knowledge", 0
    )
    threshold = deps.preset.quality.sufficiency_min_tool_calls
    if threshold is None or uses < threshold:
        return None
    if len(judged) >= platform.kernel_sufficiency_max_judgements:
        return None
    if uses in judged:
        # This evidence state was already judged — a park/resume
        # replay or a turn without new source evidence.
        return None
    from inqtrix.agents.kernel.cognition import judge_kernel_sufficiency
    from inqtrix.harness.contracts.errors import AgentCancelled

    from inqtrix.observability import semconv
    from inqtrix.observability.otel import operation_span

    try:
        # Real span around the judge LLM call: its generation child
        # nests here, and the verdict marker lands on the span.
        with operation_span(
            "kernel.judge", {semconv.INQTRIX_STEP: "sufficiency_judge"}
        ) as judge_span:
            outcome = await judge_kernel_sufficiency(deps)
            if judge_span is not None:
                judge_span.set_attribute(
                    semconv.INQTRIX_JUDGE_MARKER,
                    str(getattr(outcome, "marker", "") or ""),
                )
    except AgentCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 — advisory, never fatal
        # A hard provider failure must not fail a run the judge only
        # ADVISES: visible in the event stream, then unadvised on.
        log.warning(
            "Sufficiency judge failed (error_type=%s); the run continues without "
            "its advice.",
            type(exc).__name__,
        )
        await deps.aemit(
            SUFFICIENCY_JUDGED_EVENT,
            {"marker": "error", "nudge": False, "tool_uses": uses},
        )
        return None
    verdict = outcome.value
    if verdict is None:
        # No-silent-fallback: the failed judgement stays visible in
        # the event stream; the loop continues UNADVISED (budget and
        # recursion remain the hard stops).
        await deps.aemit(
            SUFFICIENCY_JUDGED_EVENT,
            {"marker": outcome.marker, "nudge": False, "tool_uses": uses},
        )
        return None
    coverage = str(getattr(verdict, "coverage", "") or "")
    missing = [
        str(item) for item in (getattr(verdict, "missing", None) or [])
    ]
    # Sources the model started reading and has not finished:
    # derived from the checkpointed coverage ledger, never from the
    # judge's prose. Advice never overrides the assignment, so a
    # "covered" verdict must not order the model to abandon them.
    # A document the server read for an analysis is read: its ranges
    # close the remainder the model's own windows left.
    from inqtrix.agents.document_table import also_read

    analysed = also_read(deps.document_analyses)
    open_sources = deps.source_coverage.open_entries(also_read=analysed)
    remainders = deps.source_coverage.remainder_summary(also_read=analysed)
    await deps.aemit(
        SUFFICIENCY_JUDGED_EVENT,
        {
            "marker": outcome.marker,
            "nudge": True,
            "tool_uses": uses,
            "coverage": coverage,
            "missing": missing,
            "open_continuations": len(open_sources),
            "open_sources": [
                f"{entry['kind']}:{entry['source_id']}" for entry in open_sources
            ],
        },
    )
    if coverage == "covered" and open_sources:
        text = (
            "Interim evidence state: the registered evidence covers the "
            f"assignment, but these sources have unread remainders: {remainders}. "
            "Continue reading if the assignment requires the complete source; "
            "otherwise answer now and name the unread remainder visibly in the answer."
        )
    elif coverage == "covered":
        text = (
            "Interim evidence state: sufficient for the assignment. "
            "Stop researching and formulate the answer now on the "
            "basis of the evidence at hand."
        )
    else:
        gaps = "; ".join(missing) if missing else "none named"
        text = (
            "Interim evidence state: still incomplete "
            f"(missing: {gaps}). Search ONLY for these gaps, or "
            "answer now and name the gaps visibly in the answer."
        )
        if open_sources:
            text += f" Unread source remainders: {remainders}."
    text = HARNESS_NOTE_PREFIX + text
    return SufficiencyAdvice(text=text, tool_uses=uses)
