"""Every shortener of a text a model or a reader reads cuts at a word, never inside a number.

A hard cut turned ``1 500 000`` into ``1 5``, and a reader takes the part for the number.
Each shortener keeps the start of the text and marks the cut; the part it keeps ends
outside every number (:func:`inqtrix.harness.contracts.shortening.number_spans`).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from inqtrix.evidence import _bounded_text
from inqtrix.harness.contracts.shortening import number_spans
from tests._process_loop import run_on_configured_loop

NUMBER = "1 500 000"


def _straddling(start: int) -> str:
    """A text whose number begins at *start*, after one long word, and runs past every cut below."""
    return "a" * (start - 1) + f" {NUMBER} Euro, und danach folgt noch mehr Text."


def _kept_outside_numbers(original: str, shortened: str, marker: str) -> None:
    normalized = " ".join(original.split())
    assert shortened.endswith(marker), shortened
    kept = shortened[: -len(marker)].rstrip()
    assert normalized.startswith(kept), shortened
    assert not any(start < len(kept) < end for start, end in number_spans(normalized)), shortened


@pytest.mark.parametrize(
    ("shorten", "marker"),
    [
        (lambda text: _bounded_text(text, 60), "..."),
    ],
    ids=["evidence-line"],
)
def test_a_shortened_line_ends_outside_its_numbers(shorten, marker):
    text = _straddling(57)

    _kept_outside_numbers(text, shorten(text), marker)


def test_a_childs_title_ends_outside_its_numbers():
    pytest.importorskip("langchain")
    from inqtrix.agents.kernel.projections.children import _emit_child_result_line

    lines: list[dict] = []

    async def narrate(**line: object) -> None:
        lines.append(line)

    question = _straddling(85)
    deps = SimpleNamespace(narrate=narrate)

    run_on_configured_loop(_emit_child_result_line(deps, {"run_id": "run_child", "question": question}, partial=False))

    _kept_outside_numbers(question, lines[0]["params"]["title"], "...")


def test_a_row_preview_ends_outside_its_numbers():
    from inqtrix.harness.preview import PROSE_PREVIEW_LIMIT, intent_preview

    text = _straddling(PROSE_PREVIEW_LIMIT - 3)

    _kept_outside_numbers(text, intent_preview({"question": text}), "…")
