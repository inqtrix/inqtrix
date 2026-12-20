"""The one emitter of a run's transcript lines (``inqtrix.agent.narration``).

A line the runtime writes names a template and carries its parameters
(:class:`~inqtrix.harness.contracts.narration.NarrationPayload`); the desk
words it in the line's language. Every line is built DETERMINISTICALLY
from what the run already produced — no extra LLM call, no invented
chain-of-thought. Paragraph granularity by design: narration events are
persisted rows that replay after a reload, so the channel stays bounded
(~10-30 events per run); the typewriter feel is a frontend rendering
concern.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from inqtrix.harness.contracts.events import NARRATION_EVENT
from inqtrix.harness.contracts.narration import NarrationPayload, RelatedKey

log = logging.getLogger(__name__)


async def emit_narration(
    emit: Callable[[str, dict[str, Any]], Awaitable[None]],
    line: NarrationPayload,
    *,
    guard: Callable[[str], str],
    knows: Callable[[RelatedKey], bool],
) -> None:
    """THE one transcript line: its words through the reader guard, its references checked; awaited on the process loop.

    One emitter because the transcript is one reader surface. If each emit
    site built the payload itself, "does a narration line pass the writer
    guard" would have as many answers as there are emit sites.

    ``guard`` is the run's own projection of that one question: which
    internal identifiers could this text have copied, and which of them
    did the USER write. It sees the model's prose and every string
    parameter: a child's title is the model's text too. It is required,
    not defaulted — a default would be a way to emit an unguarded line,
    which is the state this emitter exists to end.

    ``knows`` says whether the run knows what a reference of ``related``
    names, from what it holds in memory. A reference it does not know is
    dropped loudly (a WARNING and ``inqtrix_narration_references_dropped``);
    the line goes out without it, so the reader still reads it.

    ``narration_id`` is DETERMINISTIC per emission site (a review, a
    child's report, a limit ...), never a running counter — checkpointed
    nodes may re-execute after an interrupt, and a stable id keeps the
    replayed line recognizable instead of multiplying. ``final`` is False
    only for a line that is still being written; the reader sees it
    replaced, not repeated.
    """
    known = tuple(ref for ref in line.related if knows(ref))
    if len(known) < len(line.related):
        unknown = [ref for ref in line.related if ref not in known]
        log.warning(
            "Narration %s names what its run does not know (%s); it goes out without those references.",
            line.narration_id,
            ", ".join(f"{ref.kind}={ref.key}" for ref in unknown),
        )
        from inqtrix.observability.metrics_defs import active_metrics

        metrics = active_metrics()
        if metrics is not None:
            for ref in unknown:
                metrics.count_dropped_narration_reference(ref.kind)
    guarded = line.model_copy(
        update={
            "text": guard(line.text) if line.text is not None else None,
            "params": {name: guard(value) if isinstance(value, str) else value for name, value in line.params.items()},
            "related": known,
        }
    )
    await emit(NARRATION_EVENT, guarded.model_dump(mode="json"))
