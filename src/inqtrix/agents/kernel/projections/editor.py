"""What the kernel still does around the editor plugin's operations.

The document of the run a call may name, the receipts of what the run read that a proposal
needs, and the text of a read, a search and a proposal.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from inqtrix.harness.contracts.sources import MATERIAL_DEPENDENCIES, SourceCoverageRecord
from inqtrix.agents.kernel.deps import collaboration_document_read, KernelDeps, named_tools
from inqtrix.agents.kernel.projections.common import (
    _fail_call,
    _coverage_artifact,
    _fail_unless_released,
    _material_window_note,
    _window_coverage,
)
from inqtrix.harness.contracts.errors import restriction_text
from inqtrix.project.editor_ports import COLLABORATION_DOCUMENT_CODE, COLLABORATION_DOCUMENT_NOTICE
from inqtrix.project.editor_search import EDITOR_SEARCH_QUERY_MAX
from inqtrix.harness.contracts.untrusted_content import untrusted_fence as _untrusted_fence


EDITOR_READ_MARKER = "[editor_read:{document_id}@{revision}]"
"""Machine-readable first line of a successful editor read/search
result. The algorithm reconstructs the run's read receipts from
these markers at segment start (producing-tool check, like the skill
markers) — a receipt lost to a corrupt marker only forces a re-read,
so reconstruction skips instead of aborting."""


EDITOR_READ_TOOLS: tuple[str, ...] = (
    "read_editor_document",
    "search_editor_document",
)
"""The two receipt-producing editor read tools — the ONLY ToolMessage
names the receipt reconstruction trusts (a marker-shaped line relayed
by any other tool must never mint a receipt)."""


EDITOR_READ_RECORD = "editor_read"
"""``ToolMessage.artifact`` key under which both editor read tools record
what they read: ``document_id``, ``revision`` and ``content_mode``. The
receipt reconstruction takes the content mode only from this record of a
message of one of :data:`EDITOR_READ_TOOLS`, and only when its id and
revision match the marker of the same message — never from the result text,
which carries document content other people write."""


EDITOR_PROPOSAL_RECORD = "editor_proposal"
"""``ToolMessage.artifact`` key under which a proposal that ran records what it proposed: the
document under the title the run's read of it found, the content mode that read found, and each
edit's position, anchor and text as the executed call carried them (an approval that edited the
call changed exactly these). The review reads it as a record of the run's own calls."""


def _editor_material(document_id: str, comment_ids: list[str] | None = None) -> dict[str, Any]:
    """Material dependency of one editor document and the comment ids actually transferred."""
    return {MATERIAL_DEPENDENCIES: {"editor_documents": [
        {"document_id": document_id, "comment_ids": sorted(set(comment_ids or []))}
    ]}}


def _record_editor_read(deps: KernelDeps, document_id: str, revision: int, content_mode: str, title: str) -> dict[str, Any]:
    """Record one editor read in the run and in its stored tool message.

    Returns the artifact entry (:data:`EDITOR_READ_RECORD`) a resumed segment
    rebuilds the mode from. The mode is set before the receipt: a proposal of
    the same turn checks the receipt first and the mode second, so once it
    sees this read's receipt it sees its mode as well.
    """
    deps.editor_read_modes[document_id] = content_mode
    deps.editor_read_titles[document_id] = title
    deps.editor_read_receipts[document_id] = int(revision)
    return {EDITOR_READ_RECORD: {
        "document_id": document_id, "revision": int(revision), "content_mode": content_mode,
        "title": title,
    }}


def _content_mode_lines(content_mode: str) -> str:
    """The content-mode line of an editor read result, outside the data fence.

    A document in collaboration mode adds the hint that it accepts no agent
    proposal, in the one wording the patch tool refuses with.
    """
    lines = f"content_mode: {content_mode}\n"
    if content_mode == "collaboration":
        lines += f"{COLLABORATION_DOCUMENT_NOTICE}\n"
    return lines


def _editor_target_block(deps: KernelDeps, document_id: str) -> str | None:
    """Visible refusal when the run targets a DIFFERENT document."""
    target = deps.target_document_id
    if target and document_id != target:
        return (
            f"Tool error (editor.wrong_target): this assignment "
            f"targets the editor document {target} — work only with "
            f"this document, not with {document_id}."
        )
    return None


def _editor_reader_input(deps: KernelDeps, args: Mapping[str, Any]) -> Mapping[str, object] | str:
    """A role run reads only a released document; a run with a target reads only its target, or fails."""
    document_id = str(args.get("document_id") or "")
    _fail_unless_released(deps, "editor_document", document_id)
    wrong = _editor_target_block(deps, document_id)
    if wrong:
        _fail_call(wrong)
    return dict(args)


def editor_read_input(deps: KernelDeps, tool_call_id: str, args: Mapping[str, Any]) -> Mapping[str, object] | str:
    """The read of an editor document, once the run may read that document."""
    return _editor_reader_input(deps, args)


def editor_search_input(deps: KernelDeps, tool_call_id: str, args: Mapping[str, Any]) -> Mapping[str, object] | str:
    """The search of an editor document, once the run may read it and the search text has its length."""
    prepared = _editor_reader_input(deps, args)
    if isinstance(prepared, str):
        return prepared
    query = str(args.get("query") or "")
    if len(query.strip()) < 2:
        _fail_call(
            "Tool error (editor.search_query_invalid): the search text needs at least 2 characters."
        )
    if len(query) > EDITOR_SEARCH_QUERY_MAX:
        _fail_call(
            "Tool error (editor.search_query_invalid): the search "
            f"text is limited to {EDITOR_SEARCH_QUERY_MAX} characters."
        )
    return {**prepared, "query": query}


def editor_read_text(deps: KernelDeps, output: Any) -> tuple[str, Mapping[str, object]]:
    """What the model reads of an editor window, with the read the run records and the material it read."""
    read_record = _record_editor_read(deps, output.id, output.revision, output.content_mode, output.title)
    marker = EDITOR_READ_MARKER.format(document_id=output.id, revision=output.revision)
    text = output.content_markdown
    open_comments = [comment for comment in output.comments if getattr(comment, "status", "") == "open"]
    comment_lines = "\n".join(f"- [{comment.kind}] {comment.comment_markdown}" for comment in open_comments)
    comment_block = "\n\nOpen comments:\n" + _untrusted_fence(comment_lines, "editor") if comment_lines else ""
    if output.comments_included:
        comment_block += f"\nComments in this page: {len(output.comments)}; open comments shown: {len(open_comments)}."
    if output.next_comments is not None:
        comment_block += (
            "\nMore comment pages remain. Next comments: "
            + named_tools("{tool:editor.document.read}", deps)
            + f"({json.dumps(output.next_comments, ensure_ascii=False)})"
        )
    # Editor content is FENCED (unlike read_canvas): a shared or collaborative document can
    # carry other people's insertions, data and never instructions. The title is
    # user-supplied: document data inside the fence, like the knowledge reader's.
    window = output.window
    fenced = _untrusted_fence(f"# {output.title}\n\n{text}", "editor")
    return (
        f"{marker}\n"
        f"document_id: {output.id}\n"
        f"revision: {output.revision}\n"
        + _content_mode_lines(output.content_mode)
        + "\n"
        + _material_window_note(output, named_tools("{tool:editor.document.read}", deps))
        + f"\n{fenced}{comment_block}",
        {
            **_coverage_artifact(_window_coverage(
                "editor_document", output.id, window.version,
                window.offset, window.end, window.total_chars,
                # Further comment pages are a paged continuation of this source; the
                # text remainder itself is derived from ranges.
                continuation_open=output.next_comments is not None,
            )),
            **_editor_material(output.id, [comment.id for comment in output.comments]),
            **read_record,
        },
    )


def editor_search_text(deps: KernelDeps, output: Any) -> tuple[str, Mapping[str, object]]:
    """What the model reads of an anchor search, with the read the run records and the range it scanned."""
    read_record = _record_editor_read(deps, output.id, output.revision, output.content_mode, output.title)
    marker = EDITOR_READ_MARKER.format(document_id=output.id, revision=output.revision)
    matches, total = output.matches, output.total
    scanned = {
        **_coverage_artifact(SourceCoverageRecord(
            kind="editor_document", source_id=output.id, version=output.version,
            total=int(output.total_chars), scanned_ranges=[(int(output.offset), int(output.end))],
            continuation_open=output.next_search is not None,
        ).model_dump()),
        **_editor_material(output.id),
        **read_record,
    }
    head = f"{marker}\n" + _content_mode_lines(output.content_mode)
    coverage = (
        f"Source version: {output.version}\nContent fingerprint: {output.content_hash}\n"
        f"Scanned range: [{output.offset}, {output.end}) of {output.total_chars} Unicode characters.\n"
    )
    if not matches:
        return (
            head + coverage + f"No hits for the search text in document {output.id} (revision {output.revision}).",
            scanned,
        )
    rendered = [
        f"Hit {index} (offset {match['offset']}):\n"
        f"find: {match['find']!r}\n"
        f"quote_before: {match['quote_before']!r}\n"
        f"quote_after: {match['quote_after']!r}"
        for index, match in enumerate(matches, start=1)
    ]
    search = named_tools("{tool:editor.document.search}", deps)
    more = (
        f"\n\n{total - len(matches)} more hits not shown "
        f"— continue with {search}({json.dumps(output.next_search, ensure_ascii=False)}) or refine the search text."
        if total > len(matches)
        else ""
    )
    return (
        head + coverage + f"{total} hits in document {output.id} (revision {output.revision}):\n\n"
        + _untrusted_fence("\n\n".join(rendered), "editor") + more,
        scanned,
    )


def editor_propose_input(deps: KernelDeps, tool_call_id: str, args: Mapping[str, Any]) -> Mapping[str, object]:
    """The proposal as the operation takes it, with the revision this run read; every refusal is a failure."""
    document_id = str(args.get("document_id") or "")
    wrong = _editor_target_block(deps, document_id)
    if wrong:
        _fail_call(wrong)
    receipt = deps.editor_read_receipts.get(document_id)
    if receipt is None:
        # Read-before-propose is ENFORCED, not a prompt rule: a patch anchored against unseen text is a guess.
        _fail_call(
            "Tool error (editor.read_required): read the document "
            f"{document_id} first with "
            + named_tools("{tool:editor.document.read} or {tool:editor.document.search} — read first, then propose.", deps)
        )
    if collaboration_document_read(deps, document_id):
        # Such a document accepts no agent proposal. The gate predicate spares this call the
        # approval card, but an edited card or a read of the same turn can still lead here, so
        # the refusal comes before the operation: no proposal, no patch row.
        _fail_call(restriction_text(COLLABORATION_DOCUMENT_CODE, COLLABORATION_DOCUMENT_NOTICE))
    return {
        "document_id": document_id,
        "edits": list(args.get("edits") or []),
        "summary": str(args.get("summary") or ""),
        "expected_revision": receipt,
    }


def editor_propose_text(deps: KernelDeps, output: Any, args: Mapping[str, object]) -> tuple[str, Mapping[str, object]]:
    """What the model reads of a proposal, with the document its anchors quote and the record of
    what it proposed (:data:`EDITOR_PROPOSAL_RECORD`)."""
    edits = args.get("edits")
    record = {
        "document_id": output.document_id,
        "title": deps.editor_read_titles.get(output.document_id, ""),
        "content_mode": deps.editor_read_modes.get(output.document_id, ""),
        "edits": [
            {key: str(edit.get(key) or "") for key in ("position", "find", "text")}
            for edit in (edits if isinstance(edits, list) else [])
            if isinstance(edit, Mapping)
        ],
    }
    return (
        f"Patch {output.patch_id} with {output.edit_count} "
        f"changes proposed (document {output.document_id}, "
        f"status {output.status}). The user reviews it in the editor.",
        {**_editor_material(output.document_id), EDITOR_PROPOSAL_RECORD: record},
    )


def editor_propose_material(args: Mapping[str, object]) -> Mapping[str, object]:
    """The document a proposal's anchors quote stays a dependency of the transcript, also when the proposal fails."""
    return _editor_material(str(args.get("document_id") or ""))
