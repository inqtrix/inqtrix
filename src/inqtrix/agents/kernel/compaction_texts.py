"""The product's words around a compaction: the request that condenses the history, and the message that stands for it.

The compaction itself is runtime mechanics; what it asks the model and what it puts back in the
model's view are the product's texts, which the segment's product side hands the runtime
(:class:`~inqtrix.harness.contracts.segments.SegmentProduct`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Any

from inqtrix.harness.contracts.untrusted_content import untrusted_fence


KERNEL_SUMMARY_PROMPT = (
    "Summarise the following older conversation of a research agent "
    "compactly using the CompactionSummary result. Reconcile the previous plan with actual results. "
    "A tool call alone proves no task complete. Separate completed work from failures, open points "
    "and unverified assumptions. Preserve decisions with their reasons. MANDATORY: carry over every reference_id value (ref_...), "
    "every evidence label ([K1], [W2], ...), every artifact_id value and "
    "every open task VERBATIM — they are part of the contract, not prose. "
    "Summarise tool outputs by their information content, not by their "
    "wording.\n\n"
    + untrusted_fence("{messages}", "older-conversation")
)
"""Kernel summary prompt: citation tokens survive compaction verbatim.

The evidence ledger itself is persisted separately (``evidence_bundle``
artifact, rehydrated on resume), so compaction can never destroy the
citation TRUTH — this prompt additionally keeps the citation TOKENS in
the summarized transcript so the model keeps citing correctly.

The conversation it condenses is fenced as data: it holds tool outputs
and source text, and ``summary_request`` serializes it as XML, which escapes the
fences those outputs carried — without this fence the summary model
would read source text on the same footing as its instructions. The
serialization escapes ``<`` inside every message, so nothing in the
conversation can close this fence."""


SUMMARY_DOCUMENTS = 20
"""Newest session documents named in a compacted view."""


def summary_documents(records: Sequence[Any], reader: str) -> str:
    """A snapshot of the session's readable document headers, oldest first."""
    if not records:
        return ""
    recent = records[-SUMMARY_DOCUMENTS:]
    lines = [f"Session documents at compaction or resume (read with {reader}):"]
    lines.extend(
        f"- {doc.artifact_id} ({doc.kind}, revision {doc.revision}, updated by {doc.updated_by})"
        for doc in recent
    )
    if len(records) > len(recent):
        lines.append(f"{len(records) - len(recent)} more. Use {reader} with the document id.")
    return "\n".join(lines)


def render_todo_state(todos: Any) -> str:
    """Render the write_todos state for recitation inside a summary."""
    if not isinstance(todos, list) or not todos:
        return ""
    lines = []
    for todo in todos:
        if not isinstance(todo, dict):
            continue
        status = str(todo.get("status") or "pending")
        content = str(todo.get("content") or "").strip()
        if content:
            lines.append(f"- [{status}] {content}")
    return "\n".join(lines)

log = logging.getLogger(__name__)


def summary_request(conversation: str) -> str:
    """The summary prompt over *conversation*: the prior summary folded with the newly evicted history."""
    return KERNEL_SUMMARY_PROMPT.format(messages=conversation).rstrip()


def render_summary_message(
    *,
    assignment: str,
    question: str,
    clarifications: Sequence[Any],
    summary: str,
    archive_refs: list[str],
    archive_prefix: str,
    archive_pointer: Callable[[str], str],
    todos: Any,
    skills: list[str],
) -> str:
    """The summary message: instructions outside the fence, the summary inside.

    A compaction must not change what is instruction and what is data. The
    summary condenses tool outputs, so it goes back fenced. The assignment,
    the user's own answers to the run's questions and the instructions of
    loaded skills travel next to it, verbatim and outside the fence, read
    from the run, never from the summary. The run's questions and the wording
    of a chosen option are the model's own text: they come back as the
    record of the clarifications, in its fence
    (:func:`~inqtrix.agents.prompts.clarifications_section`).
    *clarifications* are the entries
    :func:`~inqtrix.agents.clarification.run_clarifications` builds from the
    control store's records.
    """
    from inqtrix.agents.prompts import clarifications_section
    from inqtrix.harness.contracts.untrusted_content import untrusted_fence

    parts: list[str] = []
    if assignment:
        parts.append(
            "The assignment of this run, verbatim as it was given "
            "(it still directs your work):\n" + assignment
        )
    else:
        log.warning(
            "Kernel compaction without the run's assignment in reach; "
            "only the question is restated outside the summary."
        )
        if question:
            parts.append(f"Your task (restated from the run):\n{question}")
    clarified = clarifications_section(clarifications)
    if clarified:
        # The record keeps the two voices apart. What the user typed directs
        # the work and outranks an attached rule, so it stands outside every
        # fence; the questions and the wording of a chosen option are stored
        # text of the model's and stay data.
        parts.append(clarified)
    if skills:
        parts.append(
            "Instructions of the skills you loaded in this run, verbatim (they still apply):\n"
            + "\n\n".join(skills)
        )
    parts.append(
        "Summary of the conversation so far (a condensation of earlier messages "
        "and tool outputs):\n" + untrusted_fence(summary, "conversation-summary")
    )
    listed = "; ".join(archive_pointer(ref) for ref in archive_refs)
    parts.append(
        (
            f"The older conversation is stored as a section in the run archive: {listed}."
            if len(archive_refs) == 1
            else f"The older conversation is stored in {len(archive_refs)} sections in the "
            f"run archive: {listed}."
        )
        + f" All archive sections: {archive_pointer(archive_prefix)}."
    )
    todos_text = render_todo_state(todos)
    if todos_text:
        parts.append(
            "Last plan (may be outdated). Check recorded results and failures before repeating work. "
            f"A call alone does not prove completion.\n{todos_text}"
        )
    return "\n\n".join(parts)
