"""The product stores the transcript of its run's thread before the thread goes.

The archive entry names what a later run must still hold to read it (source receipts, skills,
rules, materials, collections, evidence references): the product's knowledge, which the
runtime never needs. The messages go through the one serialization of the contracts.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from inqtrix.harness.contracts.errors import AgentContextArchiveError
from inqtrix.harness.contracts.model import public_message_dump
from inqtrix.harness.contracts.operations import TrustedArtifact
from inqtrix.harness.contracts.sources import (
    MATERIAL_DEPENDENCIES,
    SOURCE_RECEIPT,
    merge_materials,
    merge_source_receipts,
    text_hash,
)

log = logging.getLogger(__name__)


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
    # Only the producing tool's own message counts, as its manifest declares it.
    receipt_tools = deps.trusted_tools.get(TrustedArtifact.SOURCE_RECEIPT, frozenset())
    material_tools = deps.trusted_tools.get(TrustedArtifact.MATERIAL_DEPENDENCIES, frozenset())
    for message in encoded:
        artifact = message.get("artifact") if isinstance(message.get("artifact"), dict) else {}
        receipt = artifact.get(SOURCE_RECEIPT)
        if message.get("type") == "tool" and message.get("name") in receipt_tools and isinstance(receipt, dict):
            receipts.append(receipt)
        if message.get("type") == "tool" and message.get("name") in material_tools:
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
    checkpoint_id = str(getattr(state, "checkpoint_id", "") or "")
    body = json.dumps({
        "schema": 1,
        "coverage": "checkpoint_messages",
        "messages": encoded,
        "todos": values.get("todos") or [],
        "usage": deps.budget_report.latest.measured_usage if deps.budget_report else {},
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
