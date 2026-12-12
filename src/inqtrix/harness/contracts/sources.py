"""The records of a run's sources read in windows, shared by the stores, the kernel and the plugins.

A run keeps in its archive the tool results and transcript parts its context could not hold.
A reader reads one archived source in windows of Unicode code points and the run's catalogue
of them in pages; the stores fill these records and the kernel and the plugins read them. A
document of the knowledge base or the editor is read in the same windows, each pinned to the
version and fingerprint of the text it came from.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from inqtrix.harness.contracts.errors import OperationError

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
