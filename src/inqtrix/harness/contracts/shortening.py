"""A visible cut of a text that never splits a number.

Every shortener of a text a model or a reader reads cuts here: at a word, never inside a
number, with a marker that shows the cut. It lives in the contracts because the kernel's
own previews cut with it and the kernel reaches nothing below its contracts.
"""

from __future__ import annotations

import re

_NUMBER_JOINER = "[.,:/'’\\-–]"
"""Joins two digit runs into one number when it stands between them with no
space: a decimal or thousands point, comma or apostrophe, a date, time or
fraction separator, a hyphen or an en dash."""

_GROUP_SPACE = "[ \u00a0\u2009\u202f]"
"""The space inside a digit-grouped number: a plain, no-break, thin or
narrow no-break space. A tab or a line break separates table cells
instead."""

_MAX_NUMBER_GROUPS = 6
"""Most digit groups one number has: ``1 500 000 000 000,50`` has six. A
longer chain is a table row or a list."""

_DIGIT_GROUP = re.compile(r"\d+")
_JOINED_DIGITS = re.compile(rf"\d+(?:{_NUMBER_JOINER}\d+)*")
_SPACE_GROUPED = re.compile(
    rf"(?<!\d)(?<!\d{_NUMBER_JOINER})\d{{1,3}}(?:{_GROUP_SPACE}\d{{3}})+(?!\d)"
)


def number_spans(text: str) -> list[tuple[int, int]]:
    """``(start, end)`` of every number in *text*, in order.

    A number is what a reader takes as one value, so a cut inside it would
    leave a different value:

    - digit runs joined by a separator with no space between them
      (:data:`_NUMBER_JOINER`): ``1.500.000,50``, ``1'500``, ``26.09.2026``,
      ``2026-09-26``, ``12:30``, ``2023/24``, ``10–20``;
    - a lead group of one to three digits followed by groups of exactly
      three digits, each after one plain, no-break, thin or narrow no-break
      space: ``1 500 000``;
    - both at once: ``1 500 000,50``.

    What stays apart:

    - a group of other than three digits after a space: ``Artikel 5 2019``
      holds two numbers, and ``2023 100 000`` holds the year and
      ``100 000``;
    - a chain of more than :data:`_MAX_NUMBER_GROUPS` digit groups, however
      joined: a table row (``100 107 114 121 128 135 142``) or a list
      (``1,2,3,4,5,6,7``) holds one number per group, so every space in the
      row stays a word boundary;
    - digits across a tab or a line break (table cells).
    """
    candidates = [match.span() for match in _JOINED_DIGITS.finditer(text)]
    candidates += [match.span() for match in _SPACE_GROUPED.finditer(text)]
    candidates.sort()
    chains: list[list[int]] = []
    for start, end in candidates:
        if chains and start < chains[-1][1]:
            chains[-1][1] = max(chains[-1][1], end)
        else:
            chains.append([start, end])
    spans: list[tuple[int, int]] = []
    for start, end in chains:
        groups = [match.span() for match in _DIGIT_GROUP.finditer(text, start, end)]
        if len(groups) > _MAX_NUMBER_GROUPS:
            spans.extend(groups)
        else:
            spans.append((start, end))
    return spans


def _is_word_boundary(
    text: str, position: int, numbers: list[tuple[int, int]]
) -> bool:
    """Whether *text* may be cut at *position*: whitespace outside every
    number of *numbers* (:func:`number_spans` of *text*)."""
    return text[position].isspace() and not any(
        start < position < end for start, end in numbers
    )


def _out_of_number(position: int, numbers: list[tuple[int, int]]) -> int:
    """*position*, moved back to the start of the number it falls strictly
    inside."""
    for start, end in numbers:
        if start < position < end:
            return start
    return position


def shorten_visibly(text: object, limit: int, *, marker: str) -> str:
    """*text* on one line, at most *limit* characters, visibly shortened.

    Whitespace collapses to single spaces, so the text stays one line and a
    line break inside it cannot start a line of its own. A text within
    *limit* returns whole. A longer one is cut at the last word boundary
    that leaves room for *marker*, and *marker* follows; the result, the
    marker included, is never longer than *limit*.

    A cut never splits a number (:func:`number_spans`): a space inside a
    digit-grouped number (``1 500``) is no word boundary, and when a single
    overlong word leaves no boundary in the second half of the room, the cut
    falls inside that word but moves back to before any number it would
    split.

    Raises:
        ValueError: *limit* leaves no room for *marker*.
    """
    if limit <= len(marker):
        raise ValueError(
            f"limit {limit} leaves no room for the {len(marker)}-character cut marker"
        )
    normalized = " ".join(str(text or "").split())
    if len(normalized) <= limit:
        return normalized
    room = limit - len(marker)
    numbers = [span for span in number_spans(normalized) if span[0] < room]
    cut = next(
        (
            position
            for position in range(room, 0, -1)
            if _is_word_boundary(normalized, position, numbers)
        ),
        0,
    )
    if cut < room // 2:
        cut = max(cut, _out_of_number(room, numbers))
    kept = normalized[:cut].rstrip()
    return f"{kept}{marker}" if kept else marker.lstrip()
