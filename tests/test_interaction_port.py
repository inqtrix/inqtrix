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
