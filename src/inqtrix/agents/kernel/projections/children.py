"""What the kernel still does around the child runs of ``agent.delegate`` and ``web.research``.

The admission of each assignment, the child-run port of the segment, and the report of each
finished child, its evidence merged into the run.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from inqtrix.agents.kernel.deps import KernelDeps, RESEARCH_WINDOWS
from inqtrix.agents.kernel.projections.common import (
    _fail_call,
    _knowledge_material,
    _offload_bulky_result,
    _evidence_ids,
    _ref_note,
    _require_allowed,
    _source_name,
)
from inqtrix.agents.kernel.projections.knowledge import _knowledge_search_note
from inqtrix.agents.scheduler import task_result_summary
from inqtrix.citation_labels import (
    citation_pattern,
    cited_labels,
    DELEGATED_FAMILIES,
    mark_malformed_citations,
)
from inqtrix.evidence import evidence_cut_words
from inqtrix.harness import batch_assignment_mode
from inqtrix.harness.contracts.errors import SOURCE_TOOL_FAILURE_PREFIXES
from inqtrix.harness.contracts.events import RUN_CANCELLED_EVENT, USER_CANCEL_REASONS
from inqtrix.harness.contracts.narration import RelatedKey
from inqtrix.harness.contracts.ports import ChildRunPort
from inqtrix.harness.contracts.workflows import ChildOutcome, ChildStatus
from inqtrix.i18n import t
from inqtrix.harness.contracts.shortening import shorten_visibly
from inqtrix.text import LOG_CUT_MARKER
from inqtrix.harness.contracts.untrusted_content import untrusted_fence as _untrusted_fence

log = logging.getLogger(__name__)


_BATCH_MODES = ("research", "knowledge")
"""What one assignment of a batch may be, as its refusal names them."""


_ADMISSION_MARKS = tuple(
    f"{prefix} " for prefix in SOURCE_TOOL_FAILURE_PREFIXES if prefix.endswith(":")
)
"""The marks an assignment's refusal may open with, read from the one
contract of the tool texts: unavailable, blocked. The batch puts the one of
its reason in front of the assignment's number: a batch that names two
marks, or none, is not the failed call the run settles."""


_RECENCY_ECHO_CHARS = 40
"""Room for the window a refusal quotes back to the model: enough to
recognise any attempt, too little for a long text to return into the
history a second time."""


def _child_recency(value: Any) -> tuple[str | None, str]:
    """The time window a research assignment names, or why it names none.

    ``(window, "")`` for one of the windows a research run knows, read
    whatever its case and surrounding blanks; ``(None, "")`` where the call
    names none (left out, empty or null); ``(None, problem)`` for anything
    else, the named value quoted on one line and visibly shortened.

    A tool checks here before it submits a child. The run request refuses
    an unknown window as well, but only at the submit and in words about a
    field the model never named, and in a batch the children of the earlier
    assignments are already submitted by then.
    """
    if value is None:
        return None, ""
    named = str(value).strip()
    if not named:
        return None, ""
    if named.lower() in RESEARCH_WINDOWS:
        return named.lower(), ""
    shown = shorten_visibly(named, _RECENCY_ECHO_CHARS, marker=LOG_CUT_MARKER)
    return None, f"unknown recency {shown!r}; the windows are {', '.join(RESEARCH_WINDOWS)}"


def child_label_mapping(
    raw_refs: list[dict[str, Any]],
    registered: dict[str, dict[str, Any]],
    reference_id: Callable[[dict[str, Any]], str],
) -> dict[str, str]:
    """Each child label the parent registered, to its parent label.

    Unchanged labels map to themselves: a label that is missing here has no
    source in the parent and is marked when the child's text is translated.
    """
    return {
        old: new
        for raw in raw_refs
        if (canon := registered.get(reference_id(raw))) is not None
        and (old := str(raw.get("label") or ""))
        and (new := str(canon.get("label") or ""))
    }


def translate_child_citations(
    answer: str, mapping: dict[str, str], *, marker: str
) -> str:
    """A child's text in its parent's evidence labels.

    Grouped brackets are written singly first; then one pass reads every
    citation, bare or as link text, exactly once, so a new label that equals
    another entry's old one cannot cascade. A label *mapping* does not carry
    has no reference in the parent: it becomes ``[marker: label]`` instead
    of silently meaning the parent's own label of the same name, and a
    bracket no reader can parse (a range of the child's labels) is marked
    the same way before any label is translated.
    """
    return citation_pattern(DELEGATED_FAMILIES).sub(
        lambda match: (
            f"[{mapping[match.group(1)]}]"
            if match.group(1) in mapping
            else f"[{marker}: {match.group(1)}]"
        ),
        mark_malformed_citations(answer, marker, DELEGATED_FAMILIES),
    )


def kernel_child_port(deps: KernelDeps) -> ChildRunPort | None:
    """The child-run port of the kernel segment *deps*.

    The host builds it from what a child inherits of this run: a child never
    sees more than its parent. It runs on the same provider stack, within the
    same pinned knowledge boundary and source policy, for the same identity,
    workspace and session, priced at the same tier, and a knowledge child
    answers in the language this run decided. ``None`` where the server
    wires no child runs.
    """
    if deps.child_ports is None or deps.run_service is None or deps.resolver is None:
        return None
    # The port reads the session, the stack, the workspace, the pinned
    # knowledge boundary and the rules of the call from the context the tools
    # hand it; the rest of what a child inherits the context does not carry
    # yet.
    return deps.child_ports(
        run_service=deps.run_service,
        resolver=deps.resolver,
        principal=deps.principal,
        visible_to=deps.visible_to,
        model_overrides=dict(deps.model_overrides),
        knowledge_scope_explicit=deps.knowledge_scope_explicit,
        knowledge_scope=deps.knowledge_scope,
        answer_language_code=deps.answer_language.code or "",
        time_zone=deps.time_zone,
        fence_attempt=deps.fence_attempt,
    )


SOURCE_USES = "source_uses"
"""Artifact key of a batch's tool message: the sources the batch counts as
used, each once (``"web"`` for a research assignment, ``"knowledge"`` for a
knowledge assignment), whatever became of their children: a delegated
subtask counts like the single tool that delegates it. A resumed run
rebuilds its counters from here, as the running one recorded them."""


def _child_documents(references: Any) -> list[tuple[str, str]]:
    """The project documents the references of a child's result name.

    Each as ``(document_id, collection_id)``; a reference of a knowledge
    run names no collection, and the transcript binds the run's own
    boundary anyway. Everything that is no reference of a document is
    left out.
    """
    return [
        (str(reference["document_id"]), str(reference.get("collection_id") or ""))
        for reference in references or []
        if isinstance(reference, Mapping) and reference.get("document_id")
    ]


def knowledge_child_refusal(deps: Any) -> str | None:
    """Why this run cannot start a knowledge child, or None where it can.

    An explicitly empty collection boundary leaves the child nothing to
    search; it would answer "nothing relevant" without a search, and the
    parent would read an absence nobody looked for. A server without the
    knowledge run mode cannot resolve the child at all: asked for it, the
    resolver raises and ends the parent run, so it is asked first.
    """
    collections = (
        deps.execution.pins.knowledge_collection_ids
        if deps.execution is not None
        else None
    )
    if collections is not None and not collections:
        return "Tool blocked: this run has no knowledge collection in reach."
    if deps.resolver is None or not deps.resolver.executes("knowledge"):
        return "Tool unavailable: project knowledge is not set up on this server."
    return None


async def _merge_child_evidence(
    deps: KernelDeps,
    answer: str, references: list[dict[str, Any]], *, gathered: bool
) -> tuple[str, str, str, list[str]]:
    """Register child refs and translate the child text's labels.

    A child label that collides with a parent-ledger owner is
    deterministically renumbered on merge. The child's text still
    cites the OLD labels — translate them IN THE TOOL (the model must
    never be trusted with the mapping: a verbatim-copied [W3] would
    silently resolve to the parent's DIFFERENT W3, and write_canvas
    only catches unknown labels, not wrong-source ones). Returns
    ``(translated_text, rename_note, source_lines, reference_ids)``.

    *gathered* says whose work the references are: a research this run
    delegated found them for it; an attached report the run reads only
    hands them over (``KernelDeps.gathered_reference_ids``).
    """
    from inqtrix.source_list import displayed_sources, same_source_version, source_list

    raw_child_refs = [dict(ref) for ref in references]
    trusted_refs = await deps.register_references(raw_child_refs, gathered=gathered)
    registered = {
        str(ref.get("reference_id") or ""): ref for ref in trusted_refs
    }
    mapping = child_label_mapping(raw_child_refs, registered, deps.reference_id)
    numbers = ""
    if not gathered:
        display_mapping = {
            label: mapping[label] for raw in raw_child_refs
            if (label := str(raw.get("label") or "")) in mapping
            and same_source_version(raw, registered[deps.reference_id(raw)])
        }
        numbers = displayed_sources(source_list(answer, raw_child_refs).groups, display_mapping)
    renames = {old: new for old, new in mapping.items() if old != new}
    answer = translate_child_citations(
        answer,
        mapping,
        marker=t(
            {"language": deps.answer_language.code},
            "kernel_citation_marker_unsupported",
        ),
    )
    rename_note = (
        "\n\nNote: the subtask's evidence was translated to the "
        "parent labels: "
        + ", ".join(f"[{old}] -> [{new}]" for old, new in renames.items())
        if renames
        else ""
    )
    source_lines = "\n".join(
        f"- {_source_name(ref)} "
        f"— {_ref_note(ref)}"
        for ref in trusted_refs
    )
    if numbers:
        rename_note += "\n\n" + numbers
    return answer, rename_note, source_lines, list(registered)


def _coverage_words(metrics: dict[str, Any], language: str | None) -> str:
    """Reader wording of a child's evidence-budget cut ('' when none), in *language*."""
    lost = int(metrics.get("omitted_evidence_record_count", 0) or 0)
    if lost <= 0:
        return ""
    searches = int(metrics.get("omitted_evidence_query_count", 0) or 0)
    return t(
        {"language": language or ""},
        "task_evidence_partial_coverage",
        cut=evidence_cut_words(lost, searches, language=language or "en"),
    )


async def _emit_child_result_line(
    deps: Any,
    child: dict[str, Any],
    *,
    partial: bool,
) -> None:
    """One narration line per finished child: its assignment's title, and
    whether it read all the evidence it found (*partial* where its budget
    cut it). The report is the child's prose and stays on the child's row;
    the line names the delegation call that started the child."""
    # The title is the assignment the model wrote; the emitter passes it
    # through this run's reader guard.
    title = shorten_visibly(child.get("question"), 90, marker="...")
    coverage = "partial" if partial else "complete"
    origin = str(child.get("origin_key") or "")
    await deps.narrate(
        narration_id=f"n-child-{child['run_id']}",
        kind="finding",
        template_key="kernel_child_finished",
        params={"title": title, "coverage": coverage},
        # A delegation's origin key is ``<invocation_id>:<index>``.
        related=(RelatedKey(kind="invocation", key=origin.split(":", 1)[0]),) if origin else (),
    )


async def _stopped_by_user(deps: KernelDeps, child: Mapping[str, Any]) -> bool:
    """Whether the user stopped this cancelled child, read from the cancel that ended it.

    A cancel keeps its reason on the run's terminal event, never on its row, and the
    log ends with that event. A stop of the whole run hands its children the same
    reasons, but ends this run with them: no model reads their reports.
    """
    last = int(child.get("last_event_sequence") or 0)
    tail = await deps.run_service.run_store.asubscribe(
        str(child["run_id"]), visible_to=deps.visible_to, stream=False, after=max(0, last - 1), limit=1
    )
    tail.close()
    return any(
        event.get("type") == RUN_CANCELLED_EVENT and (event.get("data") or {}).get("reason") in USER_CANCEL_REASONS
        for event in tail.replay
    )


def child_cited_references(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The references a child's stored result cites: only they are grounded evidence for its parent.

    A source the child examined but did not use (``cited: False``) stays in the child's report; older
    payloads without the flag count as cited.
    """
    return [
        dict(reference)
        for reference in result.get("references", []) or []
        if isinstance(reference, dict) and reference.get("cited", True)
    ]


async def _child_report(
    deps: KernelDeps,
    child: dict[str, Any],
    *,
    mode: str,
    condensed: bool,
    evidence_ids: list[str],
    materials: list[tuple[str, str]] | None = None,
) -> str:
    """Return one child's report without discarding provider evidence.

    Single-child delegation receives the complete report. Batch delegation
    receives the established bounded summary. In both cases references and
    the producing Websearch Ledger are merged into the parent run.

    A knowledge child hands over what its answer cites, and the notes
    of its search. *materials* collects the project documents the
    child's result names, cited or not, for the caller that binds them
    to its tool message: the text handed over was written from all of
    them.
    """
    store = deps.run_service.run_store
    child_id = str(child["run_id"])
    if child["status"] != "completed":
        outcome = ChildOutcome.from_row(child_id, child)
        log.warning(
            "Child run %s did not succeed (status=%s, reason=%s).",
            child_id,
            outcome.status,
            outcome.stop_reason,
        )
        # A child that failed or was cancelled keeps no result: both run
        # stores store one for a completed run only, and its parent is
        # woken once all of its children are terminal. The parent reads
        # the type of the failure, never its message: the message can
        # quote the model and stays on the child's own run.
        if outcome.status == ChildStatus.CANCELLED and await _stopped_by_user(deps, child):
            # The user's stop answers the subtask: its topic is researched
            # again only when the user asks for it.
            return (
                f"The user stopped the subtask ({mode}). No partial result is "
                "available. Do not research its topic again unless the user "
                "asks for it: answer with the gap and offer to research it."
            )
        ended = "was cancelled" if outcome.status == ChildStatus.CANCELLED else "failed"
        return (
            f"The subtask ({mode}) {ended}: {outcome.stop_reason}. No "
            "partial result is available. Take the gap into account in "
            "the answer."
        )
    stored_result = await store.aresult(child_id, visible_to=deps.visible_to)
    from inqtrix.agents.kernel.evidence_read import (
        aretained_search_ledger,
        research_evidence_note,
    )

    raw_ledger = await aretained_search_ledger(deps, child_id, stored_result)
    if isinstance(raw_ledger, dict):
        await deps.register_web_search_ledger(raw_ledger)

    text = str(stored_result.get("answer", ""))
    if condensed:
        if not text.strip():
            log.warning("Child run %s completed without an answer.", child_id)
            return (
                f"The subtask ({mode}) completed without an answer. Take "
                "the gap into account in the answer."
            )
        text = task_result_summary(text)
    references = child_cited_references(stored_result)
    if materials is not None:
        # Before any filter: a document the answer drew on without a
        # citation this code can read still stands behind the text.
        materials.extend(_child_documents(stored_result.get("references")))
    if mode == "knowledge":
        # A knowledge run stores every passage it used and marks them
        # all as cited. Evidence for this run is what its answer cites,
        # as for every child: the labels of the whole answer, also where
        # the bounded summary ends before the sentence that cites one.
        cited = set(cited_labels(str(stored_result.get("answer", ""))))
        references = [
            reference
            for reference in references
            if str(reference.get("label") or "") in cited
        ]
    if isinstance(raw_ledger, dict):
        from inqtrix.evidence import attach_web_search_lineage

        references = attach_web_search_lineage(
            references, raw_ledger
        )
    text, rename_note, source_lines, registered = await _merge_child_evidence(
        deps,
        text, references, gathered=True
    )
    evidence_ids.extend(registered)
    search_note = (
        _knowledge_search_note(stored_result) if mode == "knowledge" else ""
    )
    raw_metrics = stored_result.get("metrics")
    metrics = raw_metrics if isinstance(raw_metrics, dict) else {}
    coverage = _coverage_words(metrics, "en")
    # The parent's transcript gets ONE line per finished child, so a kernel
    # run with research children tells the reader that the assignment came
    # back, and whether its evidence was read in full.
    await _emit_child_result_line(deps, child, partial=bool(coverage))
    evidence_state = research_evidence_note(metrics)
    evidence_note = f"\n\n{evidence_state}" if evidence_state else ""
    # A budget cut in the child is partial coverage, never "no
    # sources": the model must name the gap instead of starting a
    # second child for sources the first one already had.
    coverage_note = (
        f"\n\nCoverage of the subtask: {coverage} (the child's "
        "evidence budget). Name this gap as an open point; do not read "
        "it as 'no sources found'."
        if coverage
        else ""
    )
    return await _offload_bulky_result(
        deps,
        f"Result of the subtask (run {child_id}):\n\n"
        + _untrusted_fence(text, "subtask")
        + rename_note
        + evidence_note
        + coverage_note
        + search_note
        + (f"\n\nSources:\n{source_lines}" if source_lines else ""),
        tool=mode,
        reference_lines=source_lines,
        status_lines="\n\n".join(
            note.strip()
            for note in (evidence_note, coverage_note, search_note)
            if note.strip()
        ),
    )


async def _admit_batch_assignment(
    deps: KernelDeps, mode: str
) -> tuple[str, dict[str, Any]] | str:
    """Per-assignment admission through the EXISTING chokepoints.

    Returns ``(child_mode, workflow_input)`` or a VISIBLE denial string
    that opens with the mark of its reason.
    Reuses the exact checks of the single tools: a research assignment
    passes the check of ``run_web_research``, a knowledge assignment
    that of the agent's own knowledge search. A knowledge assignment
    adds what only a child needs (:func:`knowledge_child_refusal`).
    """
    if mode == "knowledge":
        blocked = await _require_allowed(deps, "search_project_knowledge")
        if blocked:
            return blocked
        refusal = knowledge_child_refusal(deps)
        if refusal:
            return refusal
        profile = deps.execution.plans["knowledge"].profile
        return "knowledge", ({"knowledge_profile": profile} if profile else {})
    blocked = await _require_allowed(deps, "run_web_research")
    if blocked:
        return blocked
    profile = deps.web_research_profile
    if profile is None:
        raise RuntimeError("permitted web research has no profile")
    return "research", {"report_profile": profile}


def web_research_input(deps: KernelDeps, tool_call_id: str, args: Mapping[str, Any]) -> Mapping[str, object] | str:
    """The research child the host admits: a known window, the server's profile.

    A tier without multi-step web research takes the tool away, and its guard refuses the call
    before this preparation; an unknown window fails the call before any child starts.
    """
    question = str(args.get("question") or "")
    # The shared server policy owns the profile; the model cannot select
    # a slower or weaker child after admission.
    report_profile = deps.web_research_profile
    if report_profile is None:
        raise RuntimeError("permitted web research has no profile")
    window, problem = _child_recency(args.get("recency"))
    if problem:
        # A failure under the one contract of the tool texts: the row settles
        # as failed and the call is no use of the web.
        _fail_call(
            f"Tool error (subtask.recency_invalid): {problem}. Name one "
            "of them or leave recency out. No subtask was started."
        )
    return {
        "question": question,
        "workflow_input": {"report_profile": report_profile, **({"web_recency": window} if window else {})},
    }


async def web_research_text(deps: KernelDeps, output: Any) -> tuple[str, Mapping[str, object]]:
    """The child's full report for the model; the call counts one use of the web (a call without a child fails earlier)."""
    deps.record_source_tool_use("web")
    child = await deps.run_service.run_store.aget(output.child_run_id, visible_to=deps.visible_to)
    ids: list[str] = []
    text = await _child_report(deps, child, mode="research", condensed=False, evidence_ids=ids)
    return text, _evidence_ids(ids)


async def delegate_input(deps: KernelDeps, tool_call_id: str, args: Mapping[str, Any]) -> Mapping[str, object] | str:
    """The children a batch asks for, admitted as the single tools admit them; or why none starts.

    Every assignment is checked before the first child is submitted: a batch with one unusable
    assignment starts none of them, and every refusal of the batch is a failure under the one
    contract of the tool texts.
    """
    assignments = args.get("assignments")
    width = deps.preset.limits.children_parallel
    if not isinstance(assignments, list) or not (1 <= len(assignments) <= width):
        return (
            "Tool error (subtask.batch_invalid): 1 to "
            f"{width} assignments expected. No subtask "
            "was started."
        )
    admitted: list[dict[str, object]] = []
    for index, assignment in enumerate(assignments):
        objective = str((assignment or {}).get("objective") or "").strip()
        mode = batch_assignment_mode(assignment)
        if not objective or mode not in _BATCH_MODES:
            return (
                "Tool error (subtask.assignment_invalid): assignment "
                f"{index + 1}: objective and mode "
                f"({' | '.join(_BATCH_MODES)}) are mandatory. No subtask "
                "was started."
            )
        window, problem = _child_recency((assignment or {}).get("recency"))
        if (window or problem) and mode != "research":
            return (
                "Tool error (subtask.assignment_invalid): assignment "
                f"{index + 1}: recency applies to a research assignment "
                "only; a knowledge assignment takes none. "
                "Leave it out. No subtask was started."
            )
        if problem:
            return (
                "Tool error (subtask.assignment_invalid): assignment "
                f"{index + 1}: {problem}. Name one of them or leave "
                "recency out. No subtask was started."
            )
        outcome = await _admit_batch_assignment(deps, mode)
        if isinstance(outcome, str):
            # The denial keeps the one mark of its reason in front, so the
            # batch reads as the failed call it is. A refusal without a mark
            # of its own is a block.
            mark = next(
                (prefix for prefix in _ADMISSION_MARKS if outcome.startswith(prefix)),
                _ADMISSION_MARKS[-1],
            )
            return (
                f"{mark}assignment {index + 1}: "
                f"{outcome.removeprefix(mark)} No subtask was started."
            )
        child_mode, workflow_input = outcome
        if window:
            workflow_input = {**workflow_input, "web_recency": window}
        admitted.append(
            {"objective": objective, "workflow_id": child_mode, "workflow_input": workflow_input}
        )
    return {"assignments": admitted}


async def delegate_text(deps: KernelDeps, output: Any) -> tuple[str, Mapping[str, object]]:
    """The reports of a batch's children for the model, and what its message names.

    Each source the batch reaches counts once, never per child; the artifact
    names them, so a resumed run rebuilds the same counters from the stored
    message. The reports carry text written from project documents: the
    documents the children's results name bind the transcript of this run.
    """
    # A slot whose child did not start reached no source.
    modes = {slot.workflow_id for slot in output.slots if slot.child_run_id}
    sources = [
        source
        for source, child_mode in (("knowledge", "knowledge"), ("web", "research"))
        if child_mode in modes
    ]
    for source in sources:
        deps.record_source_tool_use(source)
    blocks: list[str] = []
    ids: list[str] = []
    materials: list[tuple[str, str]] = []
    for index, slot in enumerate(output.slots):
        if not slot.child_run_id:
            blocks.append(
                f"## Subtask {index + 1}\n{slot.not_started} "
                "Take the gap into account in the answer."
            )
            continue
        child = await deps.run_service.run_store.aget(slot.child_run_id, visible_to=deps.visible_to)
        blocks.append(
            f"## Subtask {index + 1}\n"
            + await _child_report(
                deps, child, mode=slot.workflow_id, condensed=True, materials=materials, evidence_ids=ids
            )
        )
    return "\n\n".join(blocks), {
        **_evidence_ids(ids),
        SOURCE_USES: sources,
        **(_knowledge_material(*materials) if materials else {}),
    }
