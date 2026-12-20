"""What the kernel's preparations and projections share.

The checks before a call (the run's allowed tools; a role run's handover of the source it
names), the records a result carries (the windows it read, the material it depends on),
the note of an evidence reference, the archive offload of a bulky result, and the one way
a preparation fails a call.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from typing import Any, NoReturn

from inqtrix.agents.context_archive import runtime_texts
from inqtrix.harness.contracts.sources import (
    MATERIAL_DEPENDENCIES,
    SOURCE_COVERAGE,
    SourceCoverageRecord,
    archived_result_pointer,
)
from inqtrix.agents.kernel.deps import KernelDeps
from inqtrix.harness.contracts.errors import ErrorCode, OperationError
from inqtrix.harness.contracts.untrusted_content import neutralize_fence_delimiters as _neutralize
from inqtrix.harness.contracts.errors import ToolCallFailed

log = logging.getLogger(__name__)


async def _require_allowed(deps: KernelDeps, tool_name: str) -> str | None:
    """The allowed_tools chokepoint; a block returns the VISIBLE text."""
    try:
        await deps.require_tool_allowed(tool_name)
    except PermissionError as exc:
        return OperationError(ErrorCode.POLICY_DENIED, str(exc)).model_text()
    return None


async def _require_call_allowed(deps: KernelDeps, tool_name: str) -> str | None:
    """What a generated tool's call meets before the call path, whose guards check the rest; a block is VISIBLE text."""
    try:
        await deps.require_call_allowed(tool_name)
    except PermissionError as exc:
        return OperationError(ErrorCode.POLICY_DENIED, str(exc)).model_text()
    return None


def _require_released(deps: KernelDeps, kind: str, source_id: str) -> str | None:
    """The handover chokepoint of a role run; a block returns the VISIBLE text.

    A role re-reads what its parent run reached. The check names the target,
    not just the tool: an allowed reader pointed at a foreign document is
    refused like a tool outside the profile. No-op for the conversational
    kernel.
    """
    try:
        deps.require_released(kind, source_id)
    except PermissionError as exc:
        return f"Tool blocked: {exc}"
    return None


def _fail_unless_released(deps: KernelDeps, kind: str, source_id: str) -> None:
    """Fail the call of a role run that names a source outside its handover, in the words of the block."""
    blocked = _require_released(deps, kind, source_id)
    if blocked:
        _fail_call(blocked)


def _fail_call(text: str) -> NoReturn:
    """Fail the call in *text*: the model reads it as the tool's answer."""
    raise ToolCallFailed(text)


def _window_coverage(
    kind: str, source_id: str, version: str, offset: int, end: int, total: int,
    *, continuation_open: bool = False,
) -> dict[str, Any]:
    """Coverage record of one transferred text window.

    Attached to the tool result as ``ToolMessage.artifact[SOURCE_COVERAGE]``
    so the kernel ledger, the sufficiency judge and the execution snapshot
    learn what was ACTUALLY read; the model text stays unchanged.
    """
    return SourceCoverageRecord(
        kind=kind, source_id=source_id, version=str(version or ""), total=int(total),
        read_ranges=[(int(offset), int(end))], continuation_open=continuation_open,
    ).model_dump()


def _coverage_artifact(*records: dict[str, Any]) -> dict[str, Any]:
    return {SOURCE_COVERAGE: [record for record in records if record]}


def _knowledge_material(*documents: tuple[str, str]) -> dict[str, Any]:
    """Material dependency of knowledge documents a result transferred.

    Several hits of one document name it once; the first collection wins.
    """
    rows: dict[str, dict[str, str]] = {}
    for document_id, collection_id in documents:
        if document_id and document_id not in rows:
            rows[document_id] = {"document_id": document_id, "collection_id": collection_id or ""}
    return {MATERIAL_DEPENDENCIES: {"knowledge_documents": list(rows.values())}}


def _material_window_note(output: Any, tool_name: str) -> str:
    window = output.window
    note = (
        f"Text representation: {output.representation}\n"
        f"Source version: {window.version}\nContent fingerprint: {window.content_hash}\n"
        f"Text range: [{window.offset}, {window.end}) of {window.total_chars} Unicode characters.\n"
        f"Complete text representation: {window.is_full_source}.\n"
    )
    note += _extraction_note(
        getattr(output, "extraction", None),
        getattr(output, "extraction_status", "none"),
    )
    if window.next_read is not None:
        note += f"Next read: {tool_name}({json.dumps(window.next_read, ensure_ascii=False)})\n"
    return note


def _extraction_note(facts: dict[str, Any] | None, status: str = "none") -> str:
    """What a file extraction did and did not capture, for any material reader.

    The text of a file-derived source is what one parser revision extracted.
    Pages without a text layer (scans, full-page images) are part of the
    source but not of this text, and the reader must not pass them over.
    A file-derived source without recorded facts is named as such: silence
    would read as "nothing is missing".
    """
    if not facts:
        if status == "not_recorded":
            return (
                "Extracted from a file; its extraction coverage was not recorded, "
                "so pages without a text layer may be missing from this text and "
                "cannot be named. Say so when completeness matters.\n"
            )
        return ""
    parser = f"{facts.get('parser_id')} {facts.get('parser_revision') or '(revision unknown)'}"
    note = f"Extracted from a file by {parser}; text only, images and scans are not read.\n"
    if "pages" not in facts:
        return note + "Extraction coverage: unknown (no page information recorded).\n"
    missing = list(facts.get("pages_without_text") or [])
    if not missing:
        return note + f"Extraction coverage: all {facts['pages']} pages produced text.\n"
    return note + (
        f"Extraction coverage: {len(missing)} of {facts['pages']} pages produced NO text "
        f"(pages {', '.join(str(page) for page in missing)}); their content is not part of "
        "this text. Say so instead of describing them.\n"
    )


async def _offload_bulky_result(
    deps: KernelDeps,
    text: str,
    *,
    tool: str,
    reference_lines: str = "",
    status_lines: str = "",
) -> str:
    """Preserve a large tool result; the model boundary owns any projection.

    The archival threshold never selects a prefix. The full result reaches
    model-input planning, including its reference and completeness fields.
    """
    limit = int(deps.context_offload_chars or 0)
    if limit <= 0 or len(text) <= limit:
        return text
    try:
        archive_ids = await deps.append_context_archive_chunked(
            f"Tool output {tool}", text
        )
    except Exception as exc:  # noqa: BLE001 — never lose the result itself
        log.warning(
            "Archive offload for %s failed (error_type=%s); output remains untruncated "
            "in context.",
            tool,
            type(exc).__name__,
        )
        return text
    log.info(
        "Tool output %s retained in the run archive (%d characters).",
        tool,
        len(text),
    )
    if not archive_ids:
        return text
    parts = [text]
    if reference_lines and reference_lines not in text:
        parts.append(f"Evidence (complete):\n{reference_lines}")
    if status_lines and status_lines not in text:
        parts.append(f"Status notes (complete):\n{status_lines}")
    parts.append(archived_result_pointer(runtime_texts(deps.tool_names, deps.trusted_tools).archive_pointer(archive_ids[0])))
    return "\n\n".join(parts)


def _source_name(ref: dict[str, Any]) -> str:
    """What a source list calls a reference: its title, or its identity.

    A web source falls back to its URL, which a reader can open. An
    INTERNAL document has no such identity, and falling back to its
    document id put the exact string the writer guard then has to keep out
    of the prose in front of the model. One rule for every source list the
    kernel renders, shared with the register lines of
    :func:`~inqtrix.agents.evidence.evidence_digest`.
    """
    from inqtrix.agents.evidence_context import (
        internal_reference_name, is_internal_reference,
    )

    # Neutralized here, once, for every caller: a source list stands on
    # the server's own lines, outside the fence it follows.
    if is_internal_reference(ref):
        return _neutralize(internal_reference_name(ref))
    return _neutralize(str(ref.get("title") or ref.get("url") or "").strip())


def _evidence_ids(registered: Iterable[str]) -> dict[str, list[str]]:
    """The registered references behind one result, in order, without titles or model text."""
    from inqtrix.harness.contracts.operations import TrustedArtifact

    ids = list(dict.fromkeys(rid for rid in registered if rid))
    return {TrustedArtifact.EVIDENCE_IDS.value: ids} if ids else {}


def _ref_note(ref: dict[str, Any], *, document_label: str = "") -> str:
    """Model-facing citation note: citable [K#/W#] label + attach id.

    The label is what the running text may cite (``[W3]``); the
    reference_id is what ``write_canvas`` attaches. Rendering BOTH in
    every evidence-producing tool output closes the gap in which the
    model would see only opaque ids and could not cite labels that
    ``write_canvas`` later validates against the ledger.

    ``document_label`` is the label an EXISTING document uses for this
    source. Labels belong to the output that cites them: a document written
    in another label space keeps its labels, so the note leads with the one
    its text uses and names the run's own index label only where it differs.
    """
    index_label = str(ref.get("label") or "")
    label = document_label or index_label
    rid = str(ref.get("reference_id") or "")
    if not label:
        return f"reference_id: {rid}"
    note = f"Evidence [{label}] — reference_id: {rid}"
    if document_label and index_label and index_label != document_label:
        note += f" (listed as [{index_label}] in this run's evidence index)"
    return note
