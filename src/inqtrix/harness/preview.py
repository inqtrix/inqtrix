"""The words a row shows for a call: the intent its arguments carry, cut visibly.

An operation's own preview (``Presentation.preview``) names what only it knows, a
reference's title or a window's position; every other call shows the first argument
that carries its intent. The cut is visible, never silent.
"""

from __future__ import annotations

from collections.abc import Mapping

PROSE_PREVIEW_LIMIT = 400
"""Character cap of a preview that is prose. Prose is what a reader sees in the
transcript, and 200 cut delegation assignments mid-sentence, so it gets more room.
Nothing bulky reaches this lane: only the intent arguments below do."""

INTENT_ARGS = ("query", "question", "assignment", "objective", "instruction", "title")
"""Argument names that carry a call's intent, in the order a preview prefers them.
The row shows this value while the call runs, so every tool with a prose argument
must be named here: ``run_web_research`` asks a ``question``, ``write_canvas`` names a
``title``; a call without any of them has no preview."""


def clip(text: str, limit: int) -> str:
    """*text* bounded to *limit* characters, with a visible cut marker."""
    return text if len(text) <= limit else text[:limit] + "…"


def intent_preview(args: Mapping[str, object]) -> str:
    """One readable line saying what a call was asked to do.

    The preview has to survive the length cap as prose: serialising first and
    clipping afterwards produced a truncated JSON dump, unreadable for the reader
    and unparseable for the surface. So the intent argument is chosen before the
    cut, and the clip lands on a sentence. A call without such an argument (an
    id-only read) has no preview: an identifier is no words for the reader.
    """
    for name in INTENT_ARGS:
        value = args.get(name)
        if isinstance(value, str) and value.strip():
            return clip(value.strip(), PROSE_PREVIEW_LIMIT)
    return ""
