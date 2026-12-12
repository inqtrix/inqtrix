"""A run dates its prompts in its user's time zone, else in the operator's.

The date once followed the container clock (UTC): between midnight and one
in Berlin a run read yesterday's date.
"""

from __future__ import annotations

import datetime
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from inqtrix import graph
from inqtrix.harness.contracts.results import RunRequest
from inqtrix.nodes import classify
from inqtrix.providers.base import ProviderContext
from inqtrix.research import web_research
from inqtrix.services.request_parsing import time_zone_from_request
from inqtrix.settings import AgentSettings
from inqtrix.state import initial_state
from inqtrix.strategies import create_default_strategies
from inqtrix.urls import today

# Fourteen hours ahead of UTC and eleven behind: at every instant the two
# zones stand on different calendar days, so a date that ignores the zone
# cannot match both.
AHEAD, BEHIND = "Pacific/Kiritimati", "Pacific/Pago_Pago"


def _date_in(zone: str) -> str:
    return datetime.datetime.now(ZoneInfo(zone)).strftime("%d. %B %Y")


def test_the_date_follows_the_zone_it_is_asked_for() -> None:
    assert (today(AHEAD), today(BEHIND)) == (_date_in(AHEAD), _date_in(BEHIND))
    assert today(AHEAD) != today(BEHIND)


@pytest.mark.parametrize(
    ("body", "zone"),
    [
        ({"time_zone": "Europe/Berlin"}, "Europe/Berlin"),
        ({}, ""),
        ({"time_zone": "Mars/Olympus_Mons"}, ""),
        ({"time_zone": "../../etc/passwd"}, ""),
        ({"time_zone": 3}, ""),
    ],
    ids=["known", "absent", "unknown", "path", "not-a-name"],
)
def test_the_server_keeps_only_a_zone_it_knows(body: dict[str, Any], zone: str) -> None:
    """An unknown name falls back to the operator's zone instead of refusing the run."""
    assert time_zone_from_request(body) == zone


def test_the_operator_zone_must_be_a_zone() -> None:
    assert AgentSettings(INQTRIX_TIME_ZONE=BEHIND).time_zone == BEHIND
    assert AgentSettings().time_zone == ""
    with pytest.raises(ValidationError):
        AgentSettings(INQTRIX_TIME_ZONE="Mars/Olympus_Mons")


class _ClassifyLLM:
    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.models = SimpleNamespace(reasoning_model="reasoning-model")

    def complete(self, prompt: str, *args: Any, **kwargs: Any) -> str:
        self.prompts.append(prompt)
        return (
            "DECISION: SEARCH\nLANGUAGE: de\nSEARCH_LANGUAGE: de\nRECENCY: WEEK\n"
            'TYPE: GENERAL\nANSWER_CONTRACT: general\nSUB_QUESTIONS: ["Was gilt heute?"]'
        )

    def consume_nonfatal_notice(self) -> None:
        return None

    def is_available(self) -> bool:
        return True


class _NoSearch:
    def search(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("no search expected")

    def is_available(self) -> bool:
        return True


def test_the_research_state_holds_the_run_date_and_the_prompts_read_it() -> None:
    state = initial_state("Was gilt heute?", time_zone=AHEAD)
    assert state["today"] == _date_in(AHEAD)

    # A date no clock says: the prompt can only have it from the state.
    state["today"] = "01. January 2001"
    settings = AgentSettings()
    llm = _ClassifyLLM()
    classify(
        state,
        providers=ProviderContext(llm=llm, search=_NoSearch()),
        strategies=create_default_strategies(settings),
        settings=settings,
    )
    (prompt,) = llm.prompts
    assert "Today's date: 01. January 2001." in prompt
    assert "relative to today's date (01. January 2001)" in prompt


class _Stop(Exception):
    """Ends the research run right after its state was built."""


@pytest.mark.parametrize(
    ("sent", "dated_in"), [(AHEAD, AHEAD), ("", BEHIND)], ids=["users-zone", "operators-zone"]
)
def test_a_research_run_builds_its_state_in_its_zone(monkeypatch, sent: str, dated_in: str) -> None:
    """The request's zone reaches the state; without one the operator's zone does."""
    built: dict[str, Any] = {}

    def capture(*args: Any, **kwargs: Any) -> dict[str, Any]:
        built.update(kwargs)
        raise _Stop

    def stand_in_graph(question: str, **kwargs: Any) -> dict[str, Any]:
        return graph.run(question, **kwargs)

    monkeypatch.setattr(graph, "initial_state", capture)
    monkeypatch.setattr(graph, "get_agent", lambda *args: None)
    monkeypatch.setattr(web_research, "run_web_graph", stand_in_graph)
    settings = AgentSettings(INQTRIX_TIME_ZONE=BEHIND)
    context = SimpleNamespace(
        progress_queue=None,
        cancel_token=None,
        run_id=None,
        event_sink=None,
        token_budget=0,
        providers=ProviderContext(llm=_ClassifyLLM(), search=_NoSearch()),
        strategies=create_default_strategies(settings),
        agent_settings=settings,
    )
    with pytest.raises(_Stop):
        web_research._execute_graph(
            RunRequest(question="Was gilt heute?", mode="research", time_zone=sent), context
        )
    assert built["time_zone"] == dated_in
