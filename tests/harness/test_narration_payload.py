"""The payload of a transcript line: a template with its parameters, or the model's prose, never both.

A runtime line (``finding``, ``change``, ``decision``) names a template of the catalog with exactly
the parameters it takes; a model line (``intent``, ``waiting``) carries its prose. Every template and
every code the server can send stands in the fixture the desk's parity test reads, so each has a text
in both languages of the desk.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from inqtrix.agents.limit_contract import AgentLimitGate
from inqtrix.harness.contracts.narration import (
    NARRATION_CODES,
    NARRATION_PARAM_MAX,
    NARRATION_TEMPLATES,
    NarrationPayload,
    RelatedKey,
)

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "narration_templates.json"


def _line(**fields: object) -> NarrationPayload:
    return NarrationPayload.model_validate({"narration_id": "n-1", "language": "de", **fields})


@pytest.mark.parametrize("kind", ["finding", "change", "decision"])
def test_a_runtime_line_with_prose_instead_of_a_template_is_refused(kind: str) -> None:
    """The server's prose never stands in a runtime line: it names its template, or it is not sent."""
    with pytest.raises(ValidationError, match="names a template"):
        _line(kind=kind, text="Prüfung läuft.")
    with pytest.raises(ValidationError, match="names a template"):
        _line(kind=kind, text="Prüfung läuft.", template_key="kernel_review_running")
    assert _line(kind=kind, template_key="kernel_review_running").text is None


@pytest.mark.parametrize("kind", ["intent", "waiting"])
def test_a_model_line_carries_its_prose_and_no_template(kind: str) -> None:
    assert _line(kind=kind, text="Ich lese die Quelle.").template_key is None
    with pytest.raises(ValidationError, match="model's text"):
        _line(kind=kind, template_key="kernel_review_running")
    with pytest.raises(ValidationError, match="model's text"):
        _line(kind=kind, text="   ")
    with pytest.raises(ValidationError):
        _line(kind=kind, text="x" * 401)


def test_a_template_takes_exactly_its_parameters_and_its_codes() -> None:
    """A parameter the template does not name has no place in the line, and one it names must come."""
    good = _line(kind="finding", template_key="kernel_child_finished", params={"title": "EU-Recht", "coverage": "partial"})
    assert good.params == {"title": "EU-Recht", "coverage": "partial"}
    for params in (
        {"title": "EU-Recht"},
        {"title": "EU-Recht", "coverage": "partial", "report": "Kopf des Berichts."},
        {"title": "EU-Recht", "coverage": "most"},
        {"title": "x" * (NARRATION_PARAM_MAX + 1), "coverage": "partial"},
        {"title": True, "coverage": "partial"},
    ):
        with pytest.raises(ValidationError):
            _line(kind="finding", template_key="kernel_child_finished", params=params)
    with pytest.raises(ValidationError, match="names a template"):
        _line(kind="change", template_key="kernel_review_prefix")
    with pytest.raises(ValidationError):
        _line(kind="finding", template_key="kernel_review_finished", related=[{"kind": "run", "key": "r"}])
    assert _line(
        kind="finding", template_key="kernel_review_finished", related=[{"kind": "entity", "key": "run_1:outcome"}]
    ).related == (RelatedKey(kind="entity", key="run_1:outcome"),)


def test_every_template_and_code_the_server_sends_is_in_the_desks_fixture() -> None:
    """The desk words what the fixture lists, in German and English (``narrationTemplates.parity.test.ts``)."""
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert {key: sorted(params) for key, params in NARRATION_TEMPLATES.items()} == fixture["templates"]
    assert {name: sorted(codes) for name, codes in NARRATION_CODES.items()} == fixture["codes"]


@pytest.mark.parametrize("kind", ["model_calls", "tool_calls"])
@pytest.mark.parametrize("proposed", [6, 3])
def test_a_limit_gate_names_its_template_with_the_numbers_of_its_question(kind: str, proposed: int) -> None:
    """The card asks with the gate's numbers; the line names the same numbers and the template of the same case."""
    gate = AgentLimitGate(kind=kind, used=4, current=3, proposed=proposed, ceiling=proposed)
    key, numbers = gate.narration()
    line = _line(kind="decision", template_key=key, params=numbers)
    assert line.template_key == f"agent_limit_{kind}_{'extendable' if proposed > 3 else 'fixed'}"
    assert line.params == {
        "current": 3,
        **({"used": 4} if kind == "tool_calls" else {}),
        **({"proposed": proposed, "ceiling": proposed} if proposed > 3 else {}),
    }
