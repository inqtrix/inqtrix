"""Text processing utilities."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Iterator

STOPWORDS: set[str] = {
    "der", "die", "das", "ein", "eine", "und", "oder", "ist", "sind", "hat",
    "haben", "wird", "wurde", "werden", "von", "mit", "fuer", "auf", "aus",
    "bei", "nach", "ueber", "vor", "zu", "als", "wie", "auch", "nicht",
    "sich", "des", "dem", "den", "es", "im", "in", "an", "um", "noch",
    "the", "a", "an", "and", "or", "is", "are", "was", "were", "has",
    "have", "had", "be", "been", "for", "from", "with", "on", "at", "by",
    "to", "of", "in", "it", "its", "this", "that", "which", "what", "how",
    "not", "but", "also", "about", "as", "can", "do", "does", "did",
}

NEGATION_TOKENS: set[str] = {
    "kein", "keine", "keinen", "keinem", "keiner", "nicht", "ohne",
    "no", "not", "never", "none", "without",
}

_UMLAUT_EXPAND_MAP = str.maketrans({
    "ä": "ae",
    "ö": "oe",
    "ü": "ue",
    "ß": "ss",
})


def estimate_tokens(text: str) -> int:
    """Rough token count of a text, about four characters per token.

    Document ingestion embeds chunks without a per-call usage object, so
    its embedding-token spend is approximated with this heuristic; a
    provider attempt reports its estimated input with it before the request
    (``AttemptInfo.estimated_input_tokens``). What an LLM call cost is
    booked from the provider's REAL usage, never from this estimate. Embeddings estimate
    because the ``EmbeddingProvider`` contract returns vectors only and
    discards any provider-side usage object, not because the numbers are
    unobtainable in principle. Quota and the usage ledger book this same
    estimate over the same texts, so both accountings agree by construction.
    Rounds up so non-empty text always costs at least one token.
    """
    return -(-len(text) // 4) if text else 0


def tokenize(text: str) -> list[str]:
    """Simple tokenization for heuristics."""
    return re.findall(r"[a-zA-Z0-9äöüÄÖÜß]+", (text or "").lower())


def norm_match_token(token: str) -> str:
    """Normalize token for matching (lowercase + umlaut expansion)."""
    return (token or "").lower().translate(_UMLAUT_EXPAND_MAP)


def is_none_value(text: str) -> bool:
    """Check if an LLM output field is 'Keine' / 'None' or a variant."""
    t = text.strip().lower()
    if t in ("keine", "none", "keine.", "none.", ""):
        return True
    for prefix in ("keine ", "keine\u2014", "keine\u00a0", "none ", "none\u2014"):
        if t.startswith(prefix):
            return True
    return False


def iter_word_chunks(text: str) -> Iterator[str]:
    """Yield text in word-sized chunks while preserving original spacing."""
    for match in re.finditer(r"\S+\s*|\s+", text or ""):
        yield match.group(0)


LOG_CUT_MARKER = " ..."
"""Closes a text :func:`~inqtrix.harness.contracts.shortening.shorten_visibly` cut that is no source passage: a
log excerpt, an audit preview, a diagnostic, a planner summary, or a title
or address in the evidence register, which carries no statement of its
own."""

QUESTION_CLIP_MARK = "…"
"""What a clipped run question in a list row ends in. Readers that must say
the cut is one (a prompt) strip exactly this, and only where the run
summary's ``question_clipped`` says the row was cut: a user may end a
question with the same mark."""

PASSAGE_CUT_MARKER = " [shortened here; the passage continues]"
"""Closes a source passage a model reads shortened (an evidence register
line, a discovery excerpt), so the reader never takes the cut passage for
the whole one."""

def numbered_lines(items: Sequence[str]) -> str:
    """*items* as ``1. a`` lines, numbered as the review numbers criteria
    (``''`` for none): the one spelling of a numbered list the document
    analysis and a review handover share."""
    return "\n".join(f"{index}. {item}" for index, item in enumerate(items, start=1))


def merge_ranges(ranges: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """Sorted union of half-open ranges; overlapping and adjacent ranges fuse."""
    merged: list[tuple[int, int]] = []
    for start, end in sorted((int(a), int(b)) for a, b in ranges):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def unread_ranges(read: Iterable[tuple[int, int]], total: int) -> list[tuple[int, int]]:
    """The complement of the merged *read* ranges within ``[0, total)``."""
    gaps: list[tuple[int, int]] = []
    cursor = 0
    for start, end in merge_ranges(read):
        if start > cursor:
            gaps.append((cursor, min(start, total)))
        cursor = max(cursor, end)
    if cursor < total:
        gaps.append((cursor, total))
    return [gap for gap in gaps if gap[1] > gap[0]]
