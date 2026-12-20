"""Transcript lines: the one emitter and the log image of its payload.

Every line passes the emitter, which runs the model's prose and every
string parameter through the run's reader guard, and the sanitizer's
allowlist keeps every field of the payload and bounds its strings.
"""

from __future__ import annotations

from typing import Any

from inqtrix.agents.narration import emit_narration
from inqtrix.harness.contracts.events import NARRATION_EVENT
from inqtrix.harness.contracts.narration import NarrationPayload
from inqtrix.runtime_logging import sanitize_event_payload
from tests._process_loop import run_on_configured_loop


def _sent(line: NarrationPayload) -> list[tuple[str, dict[str, Any]]]:
    """What the emitter sends for *line*, with a guard that marks every text it saw."""
    sent: list[tuple[str, dict[str, Any]]] = []

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        sent.append((event_type, payload))

    run_on_configured_loop(
        emit_narration(emit, line, guard=lambda text: f"«{text}»", knows=lambda ref: True)
    )
    return sent


def test_every_string_parameter_passes_the_reader_guard_and_numbers_stay() -> None:
    """A child's title is the model's text: it reaches the reader only through the guard."""
    line = NarrationPayload(
        narration_id="n-child-run_c",
        kind="finding",
        template_key="kernel_child_finished",
        params={"title": "Lage bei src_1a2b", "coverage": "complete"},
        language="de",
    )
    revising = NarrationPayload(
        narration_id="kernel_deep_review",
        kind="change",
        template_key="kernel_review_findings_revising",
        params={"count": 2},
        language="en",
        final=False,
    )

    assert _sent(line) == [(NARRATION_EVENT, {
        "narration_id": "n-child-run_c",
        "kind": "finding",
        "text": None,
        "template_key": "kernel_child_finished",
        "params": {"title": "«Lage bei src_1a2b»", "coverage": "«complete»"},
        "language": "de",
        "phase_id": None,
        "related": [],
        "final": True,
    })]
    assert _sent(revising)[0][1]["params"] == {"count": 2}


def test_the_models_prose_passes_the_reader_guard() -> None:
    line = NarrationPayload(narration_id="n-intent", kind="intent", text="Ich lese src_1a2b.", language="de")

    assert _sent(line)[0][1]["text"] == "«Ich lese src_1a2b.»"


def test_the_log_image_keeps_every_field_of_a_line_and_drops_surprise_keys() -> None:
    """The strict schema keeps what the desk reads and drops what it does not know."""
    payload = {
        "narration_id": "ctx_1_abcd1234",
        "kind": "change",
        "text": None,
        "template_key": "kernel_context_compacted",
        "params": {"count": 4},
        "language": "de",
        "phase_id": None,
        "related": [{"kind": "entity", "key": "art_run_ctx_1"}],
        "final": True,
        "surprise_secret": "nope",
    }
    clean = sanitize_event_payload(NARRATION_EVENT, dict(payload))
    assert clean == {key: value for key, value in payload.items() if key != "surprise_secret"}


def test_the_log_image_bounds_prose_and_string_parameters_alike() -> None:
    clean = sanitize_event_payload(
        NARRATION_EVENT,
        {
            "narration_id": "n-bounded",
            "kind": "finding",
            "text": "Wort " * 200,
            "template_key": "kernel_child_finished",
            "params": {"title": "Titel " * 60, "coverage": "partial"},
        },
    )

    assert clean["text"].endswith(" ...")
    assert len(clean["text"]) <= 400
    assert clean["params"]["title"].endswith(" ...")
    assert len(clean["params"]["title"]) <= 120
    assert clean["params"]["coverage"] == "partial"
