"""The records of a run's sources read in windows, shared by the stores, the kernel and the plugins.

A run keeps in its archive the tool results and transcript parts its context could not hold.
A reader reads one archived source in windows of Unicode code points and the run's catalogue
of them in pages; the stores fill these records and the kernel and the plugins read them. A
document of the knowledge base or the editor is read in the same windows, each pinned to the
version and fingerprint of the text it came from.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from inqtrix.harness.contracts.errors import OperationError

log = logging.getLogger(__name__)

ARCHIVE_READ_WINDOW_CHARS = 20_000
"""Maximum text transfer in one archive read; more text stays readable."""
ARCHIVE_CATALOGUE_PAGE_SIZE = 50
ARCHIVE_CATALOGUE_MAX_PAGE_SIZE = 100


def archive_prefix(run_id: str) -> str:
    """The id every archive part of *run_id* starts with; alone it names the run's catalogue."""
    return f"art_{run_id[-12:]}_ctx"


def is_run_archive(artifact_id: str, run_id: str) -> bool:
    """Whether *artifact_id* names the archive of *run_id*, its catalogue or a part: no canvas document."""
    prefix = archive_prefix(run_id)
    return artifact_id == prefix or artifact_id.startswith(prefix + "_")


@dataclass(frozen=True)
class ArchiveWindow:
    source_id: str
    title: str
    content_hash: str
    text: str
    offset: int
    end: int
    total_chars: int
    next_offset: int | None
    fidelity: str

    @property
    def is_full_source(self) -> bool:
        return self.offset == 0 and self.end == self.total_chars


@dataclass(frozen=True)
class ArchiveCatalogueEntry:
    source_id: str
    title: str
    revision: int
    total_chars: int
    parts: int
    content_hash: str | None
    fidelity: str
    created_at: float
    transcript: dict[str, Any] | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ArchiveCataloguePage:
    entries: tuple[ArchiveCatalogueEntry, ...]
    total_sources: int
    next_cursor: str | None
    snapshot_hash: str
    offset: int = 0
    """Index of the first entry of this page within the ordered catalogue."""


class ArchiveVersionConflict(ValueError):
    """A continuation does not name the currently readable source version."""


def text_hash(text: str) -> str:
    """The fingerprint of *text*: the content hash a continuation pins."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def window_bounds(
    total: int, offset: int, max_chars: int, expected_hash: str, actual_hash: str
) -> tuple[int, int]:
    """The ``[start, end)`` of one window of a text of *total* code points.

    Raises:
        ValueError: The offset lies outside the text, or the size is out of range.
        ArchiveVersionConflict: The pinned fingerprint differs from the text's.
    """
    if type(offset) is not int or not 0 <= offset <= total:
        raise ValueError("Archive offset is outside the source.")
    if type(max_chars) is not int or not 1 <= max_chars <= ARCHIVE_READ_WINDOW_CHARS:
        raise ValueError(
            f"Archive read size must be between 1 and {ARCHIVE_READ_WINDOW_CHARS} characters."
        )
    if expected_hash and expected_hash != actual_hash:
        raise ArchiveVersionConflict(
            "Archive content fingerprint differs; read the source again."
        )
    return offset, min(total, offset + max_chars)


class TextWindowInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    offset: StrictInt = Field(default=0, ge=0)
    content_hash: str = ""
    max_chars: StrictInt = Field(default=ARCHIVE_READ_WINDOW_CHARS, ge=1, le=ARCHIVE_READ_WINDOW_CHARS)


class MaterialReadInput(TextWindowInput):
    """A direct resource reader pins both representation and content."""
    version: str = ""


class MaterialWindow(BaseModel):
    version: str
    content_hash: str
    offset: int
    end: int
    total_chars: int
    is_full_source: bool
    next_read: dict[str, Any] | None


class MaterialReadOutput(BaseModel):
    representation: str = "text"
    window: MaterialWindow


def material_version(text: str, version_prefix: str) -> tuple[str, str]:
    """``(version, content_hash)`` of one text representation — the ONE spelling.

    Every reader pins its continuation to this pair, and every later check
    against a pinned read (a quote's citation, a resumed window) recomputes
    it here instead of rebuilding the format.
    """
    digest = text_hash(text)
    return f"{version_prefix}:{digest}", digest


def material_window(text: str, version_prefix: str, payload: MaterialReadInput) -> tuple[str, MaterialWindow]:
    """Slice the existing text; identifiers alone never assert content integrity."""
    version, digest = material_version(text, version_prefix)
    if payload.offset and (not payload.version or not payload.content_hash):
        raise ValueError("A continuation requires the source version and content fingerprint.")
    if payload.version and payload.version != version:
        raise ArchiveVersionConflict("Document changed; restart the read against its current version.")
    start, end = window_bounds(len(text), payload.offset, payload.max_chars, payload.content_hash, digest)
    return text[start:end], MaterialWindow(
        version=version, content_hash=digest, offset=start, end=end, total_chars=len(text),
        is_full_source=start == 0 and end == len(text),
        next_read={**payload.model_dump(), "offset": end, "version": version, "content_hash": digest}
        if end < len(text) else None,
    )


def read_material_window(text: str, version_prefix: str, payload: MaterialReadInput) -> tuple[str, MaterialWindow]:
    """:func:`material_window` for an operation: a changed version and an invalid read end the call as its errors."""
    try:
        return material_window(text, version_prefix, payload)
    except ArchiveVersionConflict as exc:
        raise OperationError.domain("context.version_changed", str(exc), http_status=409) from exc
    except ValueError as exc:
        raise OperationError.domain("context.invalid_read", str(exc)) from exc


SOURCE_RECEIPT = "context_source_authorization"


MATERIAL_DEPENDENCIES = "material_dependencies"
"""``ToolMessage.artifact`` key under which a producing reader names the
knowledge documents (windows and search hits) and editor documents (with the
comment ids it actually transferred) a run took into its transcript.

These material dependencies travel with the private transcript descriptor
(``materials``) and are re-authorized against the reader's CURRENT rights and
the current deletion state whenever a later run of the same conversation
opens that transcript. A guessed id, a search hit alone or a text inside a
document never creates a dependency; only the producing tool does."""


def merge_materials(items) -> dict[str, list[dict[str, Any]]]:
    """Union material dependencies: documents by id, comment ids as a set."""
    knowledge: dict[str, dict[str, Any]] = {}
    editor: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        for row in item.get("knowledge_documents") or ():
            if not isinstance(row, dict):
                continue
            document_id = str(row.get("document_id") or "")
            if not document_id:
                continue
            collection_id = str(row.get("collection_id") or "")
            entry = knowledge.setdefault(document_id, {"document_id": document_id, "collection_id": collection_id})
            if collection_id and not entry["collection_id"]:
                entry["collection_id"] = collection_id
        for row in item.get("editor_documents") or ():
            if not isinstance(row, dict):
                continue
            document_id = str(row.get("document_id") or "")
            if not document_id:
                continue
            entry = editor.setdefault(document_id, {"document_id": document_id, "comment_ids": set()})
            entry["comment_ids"].update(str(comment_id) for comment_id in (row.get("comment_ids") or ()) if comment_id)
    return {
        "knowledge_documents": [knowledge[key] for key in sorted(knowledge)],
        "editor_documents": [
            {"document_id": key, "comment_ids": sorted(editor[key]["comment_ids"])} for key in sorted(editor)
        ],
    }


def merge_source_receipts(receipts) -> dict[str, Any]:
    """Union trusted dependency receipts, retaining owner-only provenance.

    ``rule_revisions`` binds prompt-library rules by revision exactly like
    ``skill_revisions`` binds skills; it is present only when a receipt
    named a rule, so receipts of runs without rules keep their shape.
    """
    fields = ("collection_ids", "origin_run_ids", "owner_origin_run_ids")
    sets = {name: set() for name in fields}
    skills = {}
    rules = {}
    restricted = False
    materials = []
    for receipt in receipts:
        for name in fields:
            sets[name].update(receipt.get(name) or ())
        for skill_id, revision in (receipt.get("skill_revisions") or {}).items():
            if skill_id in skills and skills[skill_id] != revision:
                raise ValueError("Source dependencies contain conflicting skill versions.")
            skills[skill_id] = revision
        for template_id, revision in (receipt.get("rule_revisions") or {}).items():
            if template_id in rules and rules[template_id] != revision:
                raise ValueError("Source dependencies contain conflicting rule versions.")
            rules[template_id] = revision
        restricted |= bool(receipt.get("restricted_inputs"))
        materials.append(receipt.get("materials"))
    return {**{name: sorted(values) for name, values in sets.items()},
            "skill_revisions": skills, **({"rule_revisions": rules} if rules else {}),
            "restricted_inputs": restricted, "materials": merge_materials(materials)}


SOURCE_COVERAGE = "source_coverage"
"""``ToolMessage.artifact`` key under which every windowed reader attaches
its coverage records (a list of :class:`SourceCoverageRecord` dumps).

The artifact is checkpointed with the message, like the source receipt,
so the run-wide ledger is derived from the transcript on every segment
start and cannot be forged through user or tool text."""


class SourceCoverageRecord(BaseModel):
    """What one reader result actually transferred or scanned of one source version.

    ``read_ranges`` are text windows (or catalogue entry ranges when
    ``unit`` is ``entries``); ``scanned_ranges`` are searched spans.
    ``continuation_open`` names a PAGED continuation the result offered —
    a further search page, catalogue page or comment page. An unread text
    remainder is never flagged here; the ledger derives it from the ranges,
    so windows read in any order still close the source.
    """

    model_config = ConfigDict(extra="forbid")

    kind: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    version: str = ""
    unit: Literal["chars", "entries"] = "chars"
    total: StrictInt = Field(ge=0)
    read_ranges: list[list[int]] = Field(default_factory=list)
    scanned_ranges: list[list[int]] = Field(default_factory=list)
    continuation_open: bool = False

    @field_validator("read_ranges", "scanned_ranges")
    @classmethod
    def ordered_pairs(cls, value: list[list[int]]) -> list[list[int]]:
        # Pairs stay plain lists: the record round-trips through the
        # checkpoint serializer and the JSON snapshot unchanged.
        for pair in value:
            if len(pair) != 2 or pair[0] < 0 or pair[1] < pair[0]:
                raise ValueError("A coverage range is a pair with 0 <= start <= end.")
        return [[int(start), int(end)] for start, end in value]


def coverage_records_from_artifact(artifact: Any) -> list[SourceCoverageRecord]:
    """Validated records of one tool artifact; a malformed record is skipped loudly."""
    if not isinstance(artifact, dict):
        return []
    raw = artifact.get(SOURCE_COVERAGE)
    if not isinstance(raw, list):
        return []
    records: list[SourceCoverageRecord] = []
    for item in raw:
        try:
            records.append(SourceCoverageRecord.model_validate(item))
        except ValueError:
            log.warning("A source coverage record in a tool artifact is malformed and is ignored.")
    return records


_ARCHIVED_RESULT_HEAD = "The complete tool result is above. Retained original: "


_ARCHIVE_POINTER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\(artifact_id='([^']*)'\)\.")
"""A pointer line's call, whatever the catalog named the reading tool."""


def archived_result_pointer(pointer: str) -> str:
    """The last line of a tool result the run archive keeps in full: *pointer*, the way back.

    The tool writes it after the result, outside every fence, so a quoted
    source cannot supply it; :func:`archived_result_id` reads it back.
    """
    return f"{_ARCHIVED_RESULT_HEAD}{pointer}."


def archived_result_id(text: str, prefix: str) -> str | None:
    """The archive part a tool result names in its own last line, if it is in *prefix*."""
    line = text.rstrip().rpartition("\n")[2]
    if not line.startswith(_ARCHIVED_RESULT_HEAD):
        return None
    match = _ARCHIVE_POINTER.fullmatch(line[len(_ARCHIVED_RESULT_HEAD):])
    if match is None or not match.group(1).startswith(f"{prefix}_"):
        return None
    return match.group(1)
