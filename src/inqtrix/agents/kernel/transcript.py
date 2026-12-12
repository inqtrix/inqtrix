"""Preserve actual checkpoint messages before execution-cache cleanup.

It also reads what a tool's message says: its text, whether it loaded a skill, and whether
the call failed.
"""

from __future__ import annotations

import json
import logging

from typing import Any

from inqtrix.harness.contracts.errors import SOURCE_TOOL_FAILURE_PREFIXES
from inqtrix.harness.contracts.markers import SKILL_LOADED_PREFIX
from inqtrix.harness.contracts.sources import text_hash
from inqtrix.agents.kernel.chat_bridge import PROVIDER_STATE_KWARG
from inqtrix.agents.kernel.deps import SOURCE_RECEIPT_TOOLS
from inqtrix.exceptions import AgentContextArchiveError

from inqtrix.agents.context_sources import (
    MATERIAL_DEPENDENCIES, SOURCE_RECEIPT, merge_materials, merge_source_receipts,
)

log = logging.getLogger(__name__)


def tool_message_text(message: Any) -> str:
    """The text of a tool result: a str content, or the text blocks of a list."""
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            block if isinstance(block, str)
            else str(block.get("text") or "")
            if isinstance(block, dict) and block.get("type") == "text"
            else ""
            for block in content
        )
    return str(content or "")


def loaded_skill_result(message: Any) -> bool:
    """Whether *message* is the result of a ``load_skill`` call that loaded a skill.

    Trust is anchored on the producing tool, never on the content alone: other
    tools relay provider-controlled text verbatim, so a marker-shaped result
    from them must never count. A refused ``load_skill`` call (unknown skill,
    one only the user may attach, one that needs approval gates) carries no
    marker and is no loaded skill either.
    """
    return (
        getattr(message, "type", "") == "tool"
        and getattr(message, "name", "") == "load_skill"
        and tool_message_text(message).startswith(SKILL_LOADED_PREFIX)
    )


def failed_tool_message(message: Any) -> bool:
    """Whether a tool result is a failure under the one contract.

    An error-status ToolMessage (a rejected or raising call) or a result
    whose text starts with one of
    :data:`~inqtrix.harness.contracts.errors.SOURCE_TOOL_FAILURE_PREFIXES`.
    Only the start counts: a successful result may quote such words.
    """
    if str(getattr(message, "status", "") or "") == "error":
        return True
    return tool_message_text(message).startswith(SOURCE_TOOL_FAILURE_PREFIXES)


def public_message_dump(message: Any) -> dict[str, Any]:
    """One message as JSON for a transcript or an archive, without the provider's state.

    The provider's state (Claude's thinking blocks) belongs to the next model call
    only; a transcript or an archive that kept it would hand it to readers and
    summaries.
    """
    data = message.model_dump(mode="json")
    kwargs = data.get("additional_kwargs")
    if isinstance(kwargs, dict) and PROVIDER_STATE_KWARG in kwargs:
        data["additional_kwargs"] = {
            key: value for key, value in kwargs.items() if key != PROVIDER_STATE_KWARG
        }
    return data

MATERIAL_TOOLS = frozenset({
    "read_project_document", "search_project_knowledge", "cite_document_passages",
    "read_editor_document", "search_editor_document", "propose_editor_patch",
    "delegate_batch", "analyze_document",
})
"""The only tools whose checkpointed artifacts may enter material
dependencies into a transcript descriptor (the receipt template: a relayed
text, e.g. a web answer quoting an id, never becomes a dependency). The
batch of subtasks is one of them: the reports of its children carry text of
the project documents behind the evidence they hand over. So is the document
analysis: its evidence is text of the documents it opened."""


def transcript_descriptor(deps, encoded, body, representation, checkpoint_id=""):
    """The dependencies a later run must still hold to read this transcript.

    Rules bind like skills: the transcript holds the full text of every
    rule the run worked under (its own frozen parts) and of every rule a
    transcript it read was bound to, so each is named by revision.
    ``rule_revisions`` is written only when a rule is named — a run
    without rules keeps the descriptor it always had.
    """
    pins = deps.execution.pins if deps.execution is not None else None
    collections = set((pins.knowledge_collection_ids if pins is not None else None) or ())
    skills = {record.id: record.revision for record in deps.skills}
    rules = {
        str(part["template_id"]): int(part["revision"]) for part in deps.report_rules
    }
    origins = set()
    owner_origins = set()
    receipts = [deps.source_receipt()]
    # Only raw file/image inputs stay behind the conservative lock until
    # their intake path is bound. Documents a run actually read are
    # named below as materials and re-authorized on every later access.
    restricted = deps.context_has_external_inputs
    materials = []
    for message in encoded:
        artifact = message.get("artifact") if isinstance(message.get("artifact"), dict) else {}
        receipt = artifact.get(SOURCE_RECEIPT)
        if message.get("type") == "tool" and message.get("name") in SOURCE_RECEIPT_TOOLS and isinstance(receipt, dict):
            receipts.append(receipt)
        if message.get("type") == "tool" and message.get("name") in MATERIAL_TOOLS:
            materials.append(artifact.get(MATERIAL_DEPENDENCIES))
    combined = merge_source_receipts(receipts)
    collections.update(combined["collection_ids"])
    origins.update(combined["origin_run_ids"])
    owner_origins.update(combined["owner_origin_run_ids"])
    skills.update(combined["skill_revisions"])
    rules.update(combined.get("rule_revisions") or {})
    restricted |= combined["restricted_inputs"]
    merged_materials = merge_materials([*materials, combined["materials"]])
    # A knowledge window or hit binds its collection like an explicit release.
    collections.update(row["collection_id"] for row in merged_materials["knowledge_documents"] if row["collection_id"])
    for reference in deps.evidence_refs.values():
        origins.update(reference.get("source_run_ids") or ())
        if reference.get("source_run_id"):
            origins.add(reference["source_run_id"])
    origins.discard(deps.run_id)
    owner_origins.discard(deps.run_id)
    return {
        "schema": 1, "checkpoint_id": checkpoint_id or text_hash(body),
        "format": representation, "collection_ids": sorted(collections),
        "skill_revisions": skills, **({"rule_revisions": rules} if rules else {}),
        "origin_run_ids": sorted(origins),
        "restricted_inputs": restricted, "owner_origin_run_ids": sorted(owner_origins),
        "materials": merged_materials,
    }


def _archive_entry(deps, state) -> dict[str, Any] | None:
    """The archive entry of *state*'s checkpoint messages; ``None`` where it holds none."""
    values = dict(getattr(state, "values", {}) or {})
    messages = values.get("messages") or []
    if not messages:
        return None
    encoded = [
        public_message_dump(message) if hasattr(message, "model_dump")
        else dict(message) if isinstance(message, dict)
        else (_ for _ in ()).throw(TypeError("Unsupported checkpoint message."))
        for message in messages
    ]
    checkpoint_id = str(((getattr(state, "config", None) or {}).get("configurable") or {}).get("checkpoint_id") or "")
    body = json.dumps({
        "schema": 1,
        "coverage": "checkpoint_messages",
        "messages": encoded,
        "todos": values.get("todos") or [],
        "usage": values.get("kernel_usage") or {},
    }, ensure_ascii=False, sort_keys=True)
    return {
        "run_id": deps.run_id, "title": "Kernel execution transcript", "text": body,
        "transcript": transcript_descriptor(deps, encoded, body, "checkpoint_json", checkpoint_id),
    }


def _archived(deps, records) -> str:
    """The archived transcript's id; the segment's thread may go once it is set."""
    if not records:
        raise AgentContextArchiveError("Transcript archive returned no readable source.")
    deps.transcript_archive_id = records[0].artifact_id
    return deps.transcript_archive_id


async def archive_checkpoint(deps, state, *, required: bool = True) -> str:
    """Store a private, immutable snapshot; failed publication never permits deletion.

    *state* is the checkpoint snapshot, or a coroutine function that reads it, so a
    failed read counts as a failed archive.

    Raises:
        AgentContextArchiveError: The transcript could not be stored while *required*;
            its checkpoint stays.
    """
    try:
        entry = _archive_entry(deps, await state() if callable(state) else state)
        if entry is None:
            return ""
        return _archived(deps, await deps.control.put_context_archive(**entry))
    except Exception as exc:
        if required:
            raise AgentContextArchiveError(
                "The execution transcript could not be preserved; its checkpoint was retained."
            ) from exc
        log.warning(
            "The execution transcript could not be archived; its checkpoint was retained (error_type=%s).",
            type(exc).__name__,
        )
        return ""
