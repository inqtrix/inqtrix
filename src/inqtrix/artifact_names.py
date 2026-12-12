"""Derived file names for canvas documents, and the id of a deliverable.

The name is DISPLAY AND ADDRESS, never a key: identity stays the
``artifact_id``, the name is ``slug(title) + ".md"`` made unique per
session with a ``-2`` suffix in created order. German umlauts and ß are
written out (ä -> ae, ö -> oe, ü -> ue, ß -> ss) before every other accent
is dropped, the one rule for short names on both sides: the frontend's
``artifactSlug`` and ``foldToAscii`` (``apps/research-desk/src/lib/asciiFold.ts``)
are pinned to this reference by the shared parity fixture
``tests/fixtures/artifact_name_parity.json`` — change one side only via the
fixture.

A deliverable's id comes from the tool call that creates it, so that the call,
run again on resume, finds the row it created (:func:`deliverable_artifact_id`).
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable

ARTIFACT_NAME_FALLBACK = "dokument"
_COMBINING_MARKS = re.compile("[\\u0300-\\u036f]")
_TRAILING_MD = re.compile(r"\s*\.md\s*$", re.IGNORECASE)
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_GERMAN = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ẞ": "SS"})

# Only real canvas documents carry file names; diagnostics kinds keep
# their plain registry rendering.
NAMED_ARTIFACT_KINDS = ("memo", "deliverable")


def artifact_slug(title: str) -> str:
    """Folded slug, operation-for-operation the frontend's order.

    normalize(NFC) -> umlauts and ß written out -> normalize(NFKD) ->
    toLowerCase -> strip combining marks ->
    non-alnum runs to ``-`` -> strip edge dashes -> THEN slice to 48
    (a slice landing on a dash keeps it, exactly like the TS side).
    """
    # A title that already carries the extension ("bericht.md") must not
    # become "bericht-md.md": strip ONE trailing ".md" before slugging.
    title = _TRAILING_MD.sub("", title)
    folded = unicodedata.normalize("NFC", title).translate(_GERMAN)
    normalized = unicodedata.normalize("NFKD", folded).lower()
    normalized = _COMBINING_MARKS.sub("", normalized)
    normalized = _NON_ALNUM.sub("-", normalized)
    normalized = normalized.strip("-")[:48]
    return normalized or ARTIFACT_NAME_FALLBACK


def assign_artifact_file_names(
    items: Iterable[tuple[str, str]],
) -> dict[str, str]:
    """Map ``artifact_id -> file name`` for documents in CREATED order.

    Collisions get ``-2``, ``-3``, ... BEFORE the extension
    (``bericht-2.md``, never ``bericht.md-2``); suffix order is the
    deterministic created order the caller supplies (oldest first —
    the session listing's contract). Renaming an OLDER document can
    therefore shift a younger namesake's suffix: accepted, because the
    name is display and the id stays stable.
    """
    taken: set[str] = set()
    names: dict[str, str] = {}
    for artifact_id, title in items:
        base = artifact_slug(title)
        candidate = base
        suffix = 2
        while candidate in taken:
            candidate = f"{base}-{suffix}"
            suffix += 1
        taken.add(candidate)
        names[artifact_id] = f"{candidate}.md"
    return names


def deliverable_artifact_id(run_id: str, tool_call_id: str) -> str:
    """The deterministic artifact id of one ``write_canvas`` create.

    A resume runs the creating tool call again; it lands on the same row instead of
    duplicating the deliverable. The id hashes the whole tool call id, because provider
    ids share long constant prefixes (``call_...``, ``toolu_01...``) and a prefix slice
    would collide across rounds.
    """
    digest = hashlib.sha1(tool_call_id.encode("utf-8")).hexdigest()[:8]
    return f"art_{run_id[-12:]}_del_{digest}"
