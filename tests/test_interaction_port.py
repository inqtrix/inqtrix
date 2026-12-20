"""The clarification rounds of one run over the control store: stored once, for the port's own run."""

from __future__ import annotations

import asyncio
import dataclasses

import pytest

from inqtrix.agents.control_memory import MemoryAgentControlStore
from inqtrix.harness.contracts.ports import ClarificationNotFound, ClarificationRecord
from inqtrix.services.interaction_port import ServiceInteractionPort

ASKED = ClarificationRecord(
    clarification_id="clr_region",
    run_id="run_other",
    question="Welche Region?",
    questions=({"id": "q1", "prompt": "Welche Region?", "options": [], "multi_select": False},),
    default_assumption="EU",
)


def test_the_port_stores_a_round_once_and_for_its_own_run():
    store = MemoryAgentControlStore()
    port = ServiceInteractionPort(control=store, run_id="run_own")

    first = asyncio.run(port.ensure_clarification(ASKED))
    second = asyncio.run(port.ensure_clarification(dataclasses.replace(ASKED, question="Eine andere Frage?")))

    assert (first.run_id, first.status, first.question) == ("run_own", "pending", "Welche Region?")
    assert second.question == "Welche Region?"
    assert [row.clarification_id for row in asyncio.run(store.list_clarifications("run_own"))] == ["clr_region"]
    assert asyncio.run(store.list_clarifications("run_other")) == []
    assert asyncio.run(port.get("clr_region")) == first


def test_a_round_the_run_never_asked_is_not_found():
    port = ServiceInteractionPort(control=MemoryAgentControlStore(), run_id="run_own")

    with pytest.raises(ClarificationNotFound):
        asyncio.run(port.get("clr_unknown"))


class _RecordingControl:
    """The control store as the port calls it: every call it makes, and the round it hands back."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    async def get_clarification(self, run_id: str, clarification_id: str) -> ClarificationRecord:
        self.calls.append(("get", clarification_id))
        raise ClarificationNotFound(clarification_id)

    async def create_clarification(
        self, clarification: ClarificationRecord, *, expected_run_attempt: int | None = None
    ) -> ClarificationRecord:
        self.calls.append(("create", expected_run_attempt))
        return clarification


@pytest.mark.parametrize("attempt", [3, None])
def test_the_port_asks_the_store_once_and_hands_it_the_attempt_of_the_segment(attempt: int | None) -> None:
    """The store decides whether the round exists and whether the segment still owns the run."""
    control = _RecordingControl()
    port = ServiceInteractionPort(control=control, run_id="run_own", fence_attempt=attempt)

    asyncio.run(port.ensure_clarification(ASKED))

    assert control.calls == [("create", attempt)]


def test_a_round_that_exists_is_returned_unchanged_and_never_overwritten() -> None:
    """The memory store keeps the first round of an id: a later one does not replace it."""
    store = MemoryAgentControlStore()
    first = asyncio.run(store.create_clarification(dataclasses.replace(ASKED, run_id="run_own")))

    again = asyncio.run(
        store.create_clarification(dataclasses.replace(ASKED, run_id="run_own", question="Eine andere Frage?"))
    )

    assert again == first
    assert asyncio.run(store.get_clarification("run_own", "clr_region")).question == "Welche Region?"


def test_a_round_id_of_another_run_is_an_error_and_leaves_that_round_alone() -> None:
    store = MemoryAgentControlStore()
    kept = asyncio.run(store.create_clarification(dataclasses.replace(ASKED, run_id="run_first")))

    with pytest.raises(ClarificationNotFound):
        asyncio.run(store.create_clarification(dataclasses.replace(ASKED, run_id="run_second")))

    assert asyncio.run(store.get_clarification("run_first", "clr_region")) == kept
    assert asyncio.run(store.list_clarifications("run_second")) == []


def test_a_budget_decision_is_not_a_question_round():
    from inqtrix.agents.limit_contract import AgentLimitGate, create_or_get_limit_gate

    store = MemoryAgentControlStore()
    port = ServiceInteractionPort(control=store, run_id="run_0123456789ab")
    first = asyncio.run(port.ensure_clarification(ASKED))
    gate = AgentLimitGate(kind="model_calls", current=30, used=30, proposed=60, ceiling=60)
    asyncio.run(create_or_get_limit_gate(store, run_id=port.run_id, gate=gate, language="de"))
    assert len(asyncio.run(store.list_clarifications(port.run_id))) == 2
    assert asyncio.run(port.question_rounds()) == (first,)
