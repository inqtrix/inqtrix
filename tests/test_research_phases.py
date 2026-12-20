"""A research run reports its graph's nodes as its phases.

Each node runs as one block of its phase: a row when it begins and when it ends, each with the run's
counts and its snapshot, the phases in it as they stand after the change. A further round enters ``plan``
again, which keeps its first start. A stop is no failure: the phase it stopped in ends ``stopped``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from inqtrix import nodes as nodes_module
from inqtrix.core.context import RunContext
from inqtrix.graph import build_graph, default_graph_config
from inqtrix.harness.contracts.errors import AgentCancelled
from inqtrix.harness.contracts.events import PHASE_CHANGED_EVENT
from inqtrix.harness.contracts.results import RunRequest
from inqtrix.harness.contracts.workflows import PhaseChangedPayload
from inqtrix.research import web_research
from inqtrix.settings import AgentSettings
from inqtrix.state import RESEARCH_PHASES, initial_state


def _context(events: list[tuple[str, dict[str, Any]]]) -> RunContext:
    """A native run's context: its events go to *events*."""
    return RunContext(
        providers=SimpleNamespace(),
        strategies=SimpleNamespace(),
        agent_settings=AgentSettings(),
        run_id="run_research",
        event_sink=lambda event, payload: events.append((event, payload)),
    )


def _rows(events: list[tuple[str, dict[str, Any]]]) -> list[PhaseChangedPayload]:
    return [PhaseChangedPayload.model_validate(payload) for event, payload in events if event == PHASE_CHANGED_EVENT]


def _run(
    monkeypatch: pytest.MonkeyPatch, events: list[tuple[str, dict[str, Any]]] | None = None, **nodes: Any
) -> list[tuple[str, dict[str, Any]]]:
    """The events of a research run whose nodes are *nodes*, every other node passing the state on; they land in
    *events* as they come, also where the run raises."""

    def passing(state: Any, **_: Any) -> Any:
        return state

    for name in ("classify", "plan", "search", "evaluate", "answer"):
        monkeypatch.setattr(nodes_module, name, nodes.get(name, passing))
    events = [] if events is None else events
    context = _context(events)
    graph = build_graph(default_graph_config(SimpleNamespace(), SimpleNamespace(), AgentSettings()))
    state = initial_state(
        "Wie hat sich der Markt entwickelt?",
        max_total_seconds=30,
        max_rounds=3,
        run_event_sink=context.event_sink,
        phases=context.phases(RESEARCH_PHASES),
    )
    try:
        graph.invoke(state)
    except AgentCancelled:
        pass
    return events


def _searching(state: Any, **_: Any) -> Any:
    query = f"Anfrage {len(state['queries']) + 1}"
    state["queries"] = [*state["queries"], query]
    state["query_records"] = [*state["query_records"], {"query": query}]
    return state


def _judging(state: Any, **_: Any) -> Any:
    state["round"] += 1
    state["done"] = state["round"] >= 2
    return state


def test_a_second_round_enters_plan_again_and_every_row_carries_the_runs_counts_and_snapshot(monkeypatch) -> None:
    events = _run(monkeypatch, search=_searching, evaluate=_judging)

    rows = _rows(events)
    assert [(row.phase_id, row.state) for row in rows] == [
        ("classify", "active"),
        ("classify", "done"),
        ("plan", "active"),
        ("plan", "done"),
        ("search", "active"),
        ("search", "done"),
        ("evaluate", "active"),
        ("evaluate", "done"),
        ("plan", "active"),
        ("plan", "done"),
        ("search", "active"),
        ("search", "done"),
        ("evaluate", "active"),
        ("evaluate", "done"),
        ("answer", "active"),
        ("answer", "done"),
    ]
    plan = [row for row in rows if row.phase_id == "plan"]
    assert plan[2].started_at == plan[0].started_at
    assert [(row.counts["rounds"], row.counts["queries"]) for row in rows if row.phase_id == "evaluate"] == [
        (0, 1),
        (1, 1),
        (1, 2),
        (2, 2),
    ]
    last = rows[-1].snapshot
    assert last is not None and last["current_node"] == "answer"
    assert [(entry["phase_id"], entry["state"]) for entry in last["phases"]] == [
        ("classify", "done"),
        ("plan", "done"),
        ("search", "done"),
        ("evaluate", "done"),
        ("answer", "done"),
    ]


def test_a_native_run_hands_its_graph_the_runs_phases_over_the_research_phases(monkeypatch) -> None:
    """The host builds the run's phase reporter where the run's events go somewhere; its rows go there."""
    events: list[tuple[str, dict[str, Any]]] = []
    seen: dict[str, Any] = {}
    monkeypatch.setattr(web_research, "run_web_graph", lambda question, **kwargs: seen.update(kwargs) or {})

    web_research._execute_graph(RunRequest(mode="research", question="Wie steht der Markt?"), _context(events))
    with seen["phases"].phase("plan"):
        pass

    assert [(payload["phase_id"], payload["state"]) for _event, payload in events] == [
        ("plan", "active"),
        ("plan", "done"),
    ]


def test_a_phase_row_the_sink_refuses_costs_the_row_and_never_the_run(caplog) -> None:
    """Like the graph's own events, a phase row is observability only: a sink that fails is logged, the block runs."""

    def refusing(event: str, payload: dict[str, Any]) -> None:
        raise RuntimeError("sink down")

    context = RunContext(
        providers=SimpleNamespace(),
        strategies=SimpleNamespace(),
        agent_settings=AgentSettings(),
        run_id="run_research",
        event_sink=refusing,
    )
    ran = []
    with caplog.at_level("WARNING", logger="inqtrix.core.context"):
        with context.phases(RESEARCH_PHASES).phase("plan"):
            ran.append("plan")

    assert ran == ["plan"]
    assert caplog.text.count("Phase row sink failed (error_code=RuntimeError)") == 2


def test_a_stop_inside_a_node_ends_its_phase_stopped_with_the_state_the_run_reached(monkeypatch) -> None:
    """A stop is no failure: the phase it stopped in ends ``stopped``, with the searches its round ran."""

    def stopped(state: Any, **_: Any) -> Any:
        _searching(state)
        raise AgentCancelled("Run stopped.")

    events = _run(monkeypatch, search=stopped)

    last = _rows(events)[-1]
    assert (last.phase_id, last.state, last.counts["queries"]) == ("search", "stopped", 1)
    assert last.snapshot is not None and last.snapshot["total_queries"] == 1
    assert "failed" not in [row.state for row in _rows(events)]


def test_the_graph_tells_its_nodes_by_their_phases_only(monkeypatch) -> None:
    """A node's beginning and end are its phase's rows: no event of the node's own goes beside them."""
    events = _run(monkeypatch, search=_searching, evaluate=_judging)

    assert {event for event, _payload in events} == {PHASE_CHANGED_EVENT}


def test_a_node_that_fails_ends_its_phase_failed_with_the_state_the_run_reached(monkeypatch) -> None:
    def broken(state: Any, **_: Any) -> Any:
        _searching(state)
        raise RuntimeError("search down")

    events: list[tuple[str, dict[str, Any]]] = []
    with pytest.raises(RuntimeError, match="search down"):
        _run(monkeypatch, events, search=broken)

    failed = _rows(events)[-1]
    assert (failed.phase_id, failed.state, failed.counts["queries"]) == ("search", "failed", 1)
    assert failed.snapshot is not None and failed.snapshot["total_queries"] == 1
