"""A knowledge run reports the phases its workflow declares, at the steps its models route.

Each phase is one row per change of its state. A gate round that judges the evidence too thin searches
again, so ``retrieve`` is entered again; a question without history needs no ``contextualize``.
"""

from __future__ import annotations

from typing import Any

from inqtrix.harness.contracts.events import PHASE_CHANGED_EVENT
from inqtrix.harness.contracts.workflows import PhaseChangedPayload
from inqtrix.knowledge.algorithm import knowledge_workflow
from tests.test_knowledge_gate import ScriptedLLM, make_algorithm, run_question


def _phase_rows(events: list[tuple[str, dict[str, Any]]]) -> list[PhaseChangedPayload]:
    return [PhaseChangedPayload.model_validate(payload) for event, payload in events if event == PHASE_CHANGED_EVENT]


def test_a_gate_round_enters_retrieve_again_and_every_phase_is_declared() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    llm = ScriptedLLM(
        [
            {"sufficient": False, "rewritten_query": "Haftungsbegrenzung Auftragswert"},
            {"sufficient": True, "rewritten_query": None},
        ]
    )
    algorithm, _store, context, runtime = make_algorithm(llm, grow=True, events=events)

    run_question(algorithm, runtime, context)

    rows = _phase_rows(events)
    assert [(row.phase_id, row.state) for row in rows] == [
        ("retrieve", "active"),
        ("retrieve", "done"),
        ("gate", "active"),
        ("gate", "done"),
        ("retrieve", "active"),
        ("retrieve", "done"),
        ("gate", "active"),
        ("gate", "done"),
        ("answer", "active"),
        ("answer", "done"),
    ]
    retrieve = [row for row in rows if row.phase_id == "retrieve"]
    assert retrieve[2].started_at == retrieve[0].started_at
    assert {row.phase_id for row in rows} <= {phase.phase_id for phase in knowledge_workflow(algorithm).phases}


def test_a_follow_up_question_contextualizes_first() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    # The follow-up's rewrite answers first (its reply unreadable: the question stays), then the gate.
    llm = ScriptedLLM(["keine Umformulierung", {"sufficient": True, "rewritten_query": None}])
    algorithm, _store, context, runtime = make_algorithm(llm, events=events)

    from inqtrix.harness.contracts.results import RunRequest

    algorithm.run_sync(
        RunRequest(mode="knowledge", question="Und die Haftung?", history="User: Wie lange gilt der Vertrag?"),
        runtime=runtime,
        context=context,
    )

    assert [(row.phase_id, row.state) for row in _phase_rows(events)][:2] == [
        ("contextualize", "active"),
        ("contextualize", "done"),
    ]
