"""What a run took from its sources: coverage, receipts, materials and the ids of conversation sources.

The records a reader reads a source in live with the context plugin's port
(:mod:`inqtrix.plugins.context.ports`) and the shared windows in
:mod:`inqtrix.harness.contracts.sources`.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Iterable, Mapping
from typing import Any


from inqtrix.text import merge_ranges, unread_ranges
from inqtrix.harness.contracts.sources import SourceCoverageRecord

log = logging.getLogger(__name__)

SOURCE_PAGE_SIZE = 50
SOURCE_MAX_MATCHES = 20
SOURCE_SCAN_CHARS = 100_000
SOURCE_UNSCANNED_LISTED = 12
"""Sources an incomplete search names as not reached yet, at most.

A limited result states where the remainder lives so the next call can
address it by ``source_id`` instead of paging blindly; ``unscanned_total``
carries the full count and an empty query lists every source."""
SOURCE_COVERAGE_DIGEST_MAX_SOURCES = 25
"""Sources listed in the judge digest at most; the ledger itself is unbounded."""


class SourceCoverageLedger:
    """Run-wide union of what every reader transferred, per source version.

    Derived state: fed from checkpointed tool artifacts at segment start and
    from the live update stream afterwards. A source has an OPEN continuation
    while its read ranges leave a remainder, while its latest search page
    offered a further page, or while further catalogue or comment pages
    remain — the sufficiency judge advises on exactly this state.
    """

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str, str], dict[str, Any]] = {}

    def absorb(self, record: SourceCoverageRecord) -> None:
        key = (record.kind, record.source_id, record.version)
        entry = self._entries.get(key)
        if entry is None:
            entry = {
                "kind": record.kind, "source_id": record.source_id, "version": record.version,
                "unit": record.unit, "total": int(record.total),
                "read": [], "scanned": [], "search_open": False, "pages_open": False,
            }
            self._entries[key] = entry
        entry["total"] = max(int(entry["total"]), int(record.total))
        entry["read"] = merge_ranges([*entry["read"], *record.read_ranges])
        entry["scanned"] = merge_ranges([*entry["scanned"], *record.scanned_ranges])
        if record.scanned_ranges:
            entry["search_open"] = bool(record.continuation_open)
        else:
            entry["pages_open"] = bool(record.continuation_open)

    def absorb_many(self, records: Iterable[SourceCoverageRecord]) -> None:
        for record in records:
            self.absorb(record)

    def __len__(self) -> int:
        return len(self._entries)

    def entries(self) -> list[dict[str, Any]]:
        """Canonical, JSON-ready projection in first-seen order."""
        projected: list[dict[str, Any]] = []
        for entry in self._entries.values():
            total = int(entry["total"])
            read = merge_ranges(entry["read"])
            complete = total == 0 or read == [(0, total)]
            gaps = unread_ranges(read, total) if read else []
            projected.append({
                "kind": entry["kind"],
                "source_id": entry["source_id"],
                "version": entry["version"],
                "unit": entry["unit"],
                "total": total,
                "read_units": sum(end - start for start, end in read),
                "read_ranges": [[start, end] for start, end in read],
                "scanned_ranges": [[start, end] for start, end in merge_ranges(entry["scanned"])],
                "unread_ranges": [[start, end] for start, end in gaps],
                "complete": complete,
                "continuation_open": bool(
                    (read and not complete) or entry["search_open"] or entry["pages_open"]
                ),
            })
        return projected

    def open_entries(
        self,
        *,
        also_read: Mapping[tuple[str, str, str], Iterable[tuple[int, int]]] | None = None,
    ) -> list[dict[str, Any]]:
        """The entries with an open continuation.

        *also_read* maps ``(kind, source_id, version)`` to ranges the run read
        another way (a document analysis on the server): they close a
        remainder here, and the entry's ``unread_ranges`` leave them out.
        They never count as read in :meth:`entries`, which states what the
        readers transferred to the model.
        """
        open_entries: list[dict[str, Any]] = []
        for entry in self.entries():
            extra = list((also_read or {}).get((entry["kind"], entry["source_id"], entry["version"])) or [])
            if extra and entry["unread_ranges"]:
                read = [*entry["read_ranges"], *extra]
                gaps = [[start, end] for start, end in unread_ranges(read, entry["total"])]
                internal = self._entries[(entry["kind"], entry["source_id"], entry["version"])]
                entry = {
                    **entry,
                    "unread_ranges": gaps,
                    "continuation_open": bool(gaps or internal["search_open"] or internal["pages_open"]),
                }
            if entry["continuation_open"]:
                open_entries.append(entry)
        return open_entries

    def digest(self, *, max_sources: int = SOURCE_COVERAGE_DIGEST_MAX_SOURCES) -> str:
        """Compact prompt lines for the sufficiency judge; empty when nothing was read."""
        lines: list[str] = []
        for entry in self.entries()[:max_sources]:
            version = entry["version"]
            shown_version = version if len(version) <= 16 else version[:16] + "…"
            ranges = ", ".join(f"[{start}, {end})" for start, end in entry["read_ranges"])
            if entry["complete"] and entry["read_ranges"]:
                state = f"read completely ({entry['total']} {entry['unit']})"
            elif entry["read_ranges"]:
                state = f"read {ranges} of {entry['total']} {entry['unit']}"
            else:
                state = f"not read ({entry['total']} {entry['unit']})"
            if entry["unread_ranges"]:
                state += "; unread " + ", ".join(f"[{start}, {end})" for start, end in entry["unread_ranges"])
            if entry["scanned_ranges"]:
                state += "; searched " + ", ".join(f"[{start}, {end})" for start, end in entry["scanned_ranges"])
            state += "; continuation open" if entry["continuation_open"] else "; no open continuation"
            lines.append(f"- {entry['kind']} {entry['source_id']} (version {shown_version}): {state}")
        remaining = len(self) - min(len(self), max_sources)
        if remaining:
            lines.append(f"- {remaining} further sources not listed")
        return "\n".join(lines)

    def remainder_summary(
        self,
        *,
        max_sources: int = 5,
        also_read: Mapping[tuple[str, str, str], Iterable[tuple[int, int]]] | None = None,
    ) -> str:
        """Names the open sources with their unread remainders, for the advisory nudge
        (*also_read* as in :meth:`open_entries`)."""
        parts: list[str] = []
        for entry in self.open_entries(also_read=also_read)[:max_sources]:
            gaps = ", ".join(f"[{start}, {end})" for start, end in entry["unread_ranges"]) or "a further page"
            parts.append(f"{entry['kind']} {entry['source_id']}: unread {gaps} of {entry['total']} {entry['unit']}")
        return "; ".join(parts)


def encode_source(kind: str, run_id: str, local_id: str, version: str) -> str:
    value = json.dumps([kind, run_id, local_id, version], ensure_ascii=False).encode()
    return "src_" + base64.urlsafe_b64encode(value).decode()


def decode_source(value: str) -> tuple[str, str, str, str]:
    try:
        if not value.startswith("src_") or len(value) > 4096:
            raise ValueError()
        decoded = json.loads(base64.urlsafe_b64decode(value[4:].encode("ascii")))
        if not isinstance(decoded, list) or len(decoded) != 4 or not all(isinstance(x, str) for x in decoded):
            raise ValueError()
        if decoded[0] not in {"question", "result", "artifact", "archive", "transcript", "clarification", "approval"}:
            raise ValueError()
        return tuple(decoded)
    except (ValueError, UnicodeError) as exc:
        raise ValueError("Invalid source reference.") from exc


def has_external_input(value: Any) -> bool:
    if isinstance(value, dict):
        if value.get("type") in {"file", "image", "input_file", "input_image"}:
            return True
        if any(key in value for key in ("file_id", "file_url", "image_url", "document_id")):
            return True
        return any(has_external_input(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(has_external_input(item) for item in value)
    return False
