"""Every shortener of a text a model or a reader reads cuts at a word, never inside a number.

A hard cut turned ``1 500 000`` into ``1 5``, and a reader takes the part for the number.
Each shortener keeps the start of the text and marks the cut; the part it keeps ends
outside every number (:func:`inqtrix.text.number_spans`).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from inqtrix.agents.narration import first_sentences
from inqtrix.evidence import _bounded_text
from inqtrix.text import number_spans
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
        (lambda text: first_sentences(text, 60), " ..."),
        (lambda text: _bounded_text(text, 60), "..."),
    ],
    ids=["narration", "evidence-line"],
)
def test_a_shortened_line_ends_outside_its_numbers(shorten, marker):
    text = _straddling(57)

    _kept_outside_numbers(text, shorten(text), marker)


def test_a_review_excerpt_ends_outside_its_numbers():
    pytest.importorskip("langchain")
    from inqtrix.agents.kernel.review_pass import _clip

    text = _straddling(57)

    _kept_outside_numbers(text, _clip(text, 60), "…")


def test_a_childs_title_ends_outside_its_numbers():
    pytest.importorskip("langchain")
    from inqtrix.agents.kernel.projections.children import _emit_child_result_line

    lines: list[str] = []

    async def emit(event: str, payload: dict) -> None:
        lines.append(payload["text"])

    question = _straddling(85)
    deps = SimpleNamespace(aemit=emit, guard_reader_text=lambda text: text)

    run_on_configured_loop(_emit_child_result_line(deps, {"run_id": "run_child", "question": question}, "Bericht."))

    title = lines[0].split(": ", 1)[0]
    _kept_outside_numbers(question, title, "...")
