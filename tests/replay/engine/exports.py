"""The export of a run as bytes without what differs by design, and its frozen golden per mode."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

GOLDEN = Path(__file__).parent / "golden"
"""One frozen export per mode; ``INQTRIX_UPDATE_GOLDEN=1`` writes them anew after a deliberate change."""

_WALL_CLOCK = re.compile(r"(_seconds|_ms|_at|elapsed)$")
_DRAWN_IDENTIFIER = re.compile(r"\b([a-z]{2,5})_[0-9a-f]{12,}\b")


def _masked(text: str) -> str:
    return _DRAWN_IDENTIFIER.sub(r"\1_<id>", text)


def masked_bytes(value: Any) -> str:
    """The export without what differs by design: wall clock and drawn identifiers.

    Keys are masked before they are sorted, because a key that is a drawn identifier
    would otherwise order the entries differently each time.
    """
    if isinstance(value, dict):
        entries = sorted(
            f"{json.dumps(_masked(key))}:{masked_bytes(item)}"
            for key, item in value.items()
            if not _WALL_CLOCK.search(key)
        )
        return "{" + ",".join(entries) + "}"
    if isinstance(value, list):
        return "[" + ",".join(masked_bytes(item) for item in value) + "]"
    if isinstance(value, str):
        return json.dumps(_masked(value), ensure_ascii=False)
    return json.dumps(value)


def assert_matches_golden(mode: str, export: dict[str, Any]) -> None:
    """The export of *mode* is, byte for byte, its frozen golden."""
    path = GOLDEN / f"{mode}.json"
    actual = masked_bytes(export) + "\n"
    if os.environ.get("INQTRIX_UPDATE_GOLDEN") == "1":
        path.parent.mkdir(exist_ok=True)
        path.write_text(actual, encoding="utf-8")
    assert actual == path.read_text(encoding="utf-8"), f"the {mode} export left its golden {path.name}"
