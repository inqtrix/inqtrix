"""The kernel's own operations: ``agent.delegate`` starts its children and waits for all of them at once;
``evidence.read`` reads what the runs a selection comes from retained.

The calls run through ``dispatch`` over the kernel's manifest, on a segment whose child-run port and
evidence store the test plays.
"""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

import pytest

from inqtrix.harness import PluginRegistry, builtins_manifest, dispatch
from inqtrix.harness.builtins import (
    EVIDENCE_STORE_UNAVAILABLE,
    INTERACTION_UNAVAILABLE,
    NOT_STARTED_BEFORE_THE_WAIT,
)
from inqtrix.harness.contracts.context import PolicySnapshot
from inqtrix.harness.contracts.errors import ErrorCode, OperationError
from inqtrix.harness.contracts.events import CLARIFICATION_REQUESTED_EVENT
from inqtrix.harness.contracts.evidence import RetainedEvidence
from inqtrix.harness.contracts.operations import InvocationStatus
from inqtrix.harness.contracts.workflows import (
    CHILD_RUNS_UNAVAILABLE,
    CHILDREN_INTERRUPT,
    ChildOutcome,
    ChildRequest,
    ChildStatus,
)
from inqtrix.harness.contracts.ports import CLARIFICATION_INTERRUPT, ClarificationRecord
from inqtrix.harness.testing import PROBE_EVENT
from tests.harness.dispatch_probe import ProbeEvents, invocation, segment

PARENT_RULES = PolicySnapshot(
    source_access={"web": "available", "knowledge": "available"},
    child_workflows=frozenset({"research", "knowledge"}),
)
"""The rules of a call whose workflow starts the children these tests ask for."""

QUEUE_FULL = "Subtask not scheduled: the run queue is currently full."


class _Port:
    """A child-run port that records every submission and every read, in order; one child per origin key."""

    def __init__(
        self, *, status: ChildStatus = ChildStatus.PENDING, full_at: int | None = None, full: bool = False
    ) -> None:
        self.status = status
        self.full_at = full_at
        self.full = full
        self.events: list[tuple[str, str]] = []
        self.children: dict[str, str] = {}

    async def submit_once(self, ctx: Any, request: ChildRequest) -> str:
        index = sum(1 for kind, _ in self.events if kind == "submit")
        self.events.append(("submit", request.origin_key))
        if self.full or index == self.full_at:
            raise OperationError(ErrorCode.RESOURCE_UNAVAILABLE, QUEUE_FULL)
        return self.children.setdefault(request.origin_key, f"run_child_{index}")

    async def find(self, ctx: Any, origin_key: str) -> str | None:
        return self.children.get(origin_key)

    async def outcome(self, ctx: Any, child_run_id: str) -> ChildOutcome:
        self.events.append(("outcome", child_run_id))
        return ChildOutcome(child_run_id=child_run_id, status=self.status)


def _registry() -> PluginRegistry:
    registry = PluginRegistry()
    registry.register_plugin(builtins_manifest())
    registry.freeze()
    return registry


def _delegate(count: int, port: _Port | None) -> Any:
    assignments = [
        {"objective": f"Frage {index}", "workflow_id": "research", "workflow_input": {"report_profile": "standard"}}
        for index in range(count)
    ]
    ctx = dataclasses.replace(segment(), children=port, policy=PARENT_RULES) if port is not None else segment()
    return asyncio.run(
        dispatch(_registry(), "agent.delegate", {"assignments": assignments}, invocation("agent.delegate"), ctx)
    )


def test_the_batch_submits_every_child_before_it_waits_once():
    """The children of one call run at the same time: waiting after the first submission would
    park on that child and start the next one only after it."""
    port = _Port()

    result = _delegate(3, port)

    assert (result.status, result.output, result.interrupt_payload) == (
        InvocationStatus.DEFERRED,
        None,
        {"kind": CHILDREN_INTERRUPT},
    )
    assert port.events == [
        ("submit", "call_1:0"),
        ("submit", "call_1:1"),
        ("submit", "call_1:2"),
        ("outcome", "run_child_0"),
        ("outcome", "run_child_1"),
        ("outcome", "run_child_2"),
    ]


def test_a_full_run_queue_fails_one_slot_and_the_other_children_are_awaited():
    port = _Port(status=ChildStatus.COMPLETED, full_at=1)

    result = _delegate(3, port)

    assert result.status is InvocationStatus.COMPLETED
    assert [(slot.child_run_id, slot.not_started) for slot in result.output.slots] == [
        ("run_child_0", ""),
        ("", QUEUE_FULL),
        ("run_child_2", ""),
    ]
    assert [event for event in port.events if event[0] == "outcome"] == [
        ("outcome", "run_child_0"),
        ("outcome", "run_child_2"),
    ]


def test_a_batch_whose_every_assignment_the_full_run_queue_refuses_fails():
    """Nothing started, so nothing ran: like a refused research call, the batch fails in the queue's
    words, after it asked the queue once for each assignment."""
    port = _Port(full=True)

    with pytest.raises(OperationError) as refused:
        _delegate(2, port)

    assert (refused.value.code, refused.value.message) == (ErrorCode.RESOURCE_UNAVAILABLE, QUEUE_FULL)
    assert port.events == [("submit", "call_1:0"), ("submit", "call_1:1")]


def test_a_batch_that_runs_again_after_its_park_starts_no_child_its_first_pass_did_not():
    """A slot the queue refused stays refused once the call is resumed: submitted then, its child would
    still run, the call would wait a second time, and the reports of the finished children were lost."""
    port = _Port(full_at=1)
    assert _delegate(3, port).status is InvocationStatus.DEFERRED

    port.status, port.full_at = ChildStatus.COMPLETED, None  # The children finished; the queue has room again.
    result = _delegate(3, port)

    assert result.status is InvocationStatus.COMPLETED
    assert [(slot.child_run_id, slot.not_started) for slot in result.output.slots] == [
        ("run_child_0", ""),
        ("", NOT_STARTED_BEFORE_THE_WAIT),
        ("run_child_2", ""),
    ]
    assert [key for kind, key in port.events if kind == "submit"] == ["call_1:0", "call_1:1", "call_1:2"]


def test_without_a_child_run_port_the_batch_fails_and_starts_nothing():
    """A server without child runs cannot delegate: the call fails instead of finishing with an empty batch."""
    with pytest.raises(OperationError) as refused:
        _delegate(2, None)

    assert (refused.value.code, refused.value.message) == (ErrorCode.RESOURCE_UNAVAILABLE, CHILD_RUNS_UNAVAILABLE)


class _EvidenceStore:
    """An evidence store that records the runs each read names and answers from what it holds."""

    def __init__(self, ledgers: dict[str, Any], unavailable: tuple[str, ...] = ()) -> None:
        self.ledgers = ledgers
        self.unavailable = unavailable
        self.reads: list[tuple[str, ...]] = []

    async def read_view(self, ctx: Any, *, run_ids: Any) -> RetainedEvidence:
        self.reads.append(tuple(run_ids))
        return RetainedEvidence(
            ledgers={run_id: self.ledgers[run_id] for run_id in run_ids if run_id in self.ledgers},
            unavailable=self.unavailable,
        )


def _read(payload: dict[str, Any], store: _EvidenceStore | None) -> Any:
    ctx = dataclasses.replace(segment(), evidence=store) if store is not None else segment()
    return asyncio.run(dispatch(_registry(), "evidence.read", payload, invocation("evidence.read"), ctx))


def test_a_read_of_the_runs_own_evidence_asks_no_store():
    """The run holds its own evidence: a selection without other origins completes where no store is wired."""
    result = _read({"query_id": "query_a"}, None)

    assert result.status is InvocationStatus.COMPLETED
    assert (result.output.query_id, result.output.ledgers, result.output.unavailable) == ("query_a", {}, [])


def test_a_read_from_other_runs_without_a_store_fails_visibly():
    with pytest.raises(OperationError) as refused:
        _read({"reference_id": "ref_a", "origin_run_ids": ["run_origin"]}, None)

    assert (refused.value.code, refused.value.message) == (ErrorCode.RESOURCE_UNAVAILABLE, EVIDENCE_STORE_UNAVAILABLE)


def test_the_store_reads_the_named_origins_and_the_output_carries_what_they_retained():
    ledger = {"searches": {"query_b": {"query": "Conditions", "status": "completed"}}}
    store = _EvidenceStore({"run_origin": ledger}, unavailable=("run_gone",))

    result = _read(
        {"reference_id": "ref_a", "offset": 3, "content_hash": "abc", "origin_run_ids": ["run_origin", "run_gone"]},
        store,
    )

    assert store.reads == [("run_origin", "run_gone")]
    output = result.output
    assert (output.reference_id, output.query_id, output.offset, output.content_hash) == ("ref_a", "", 3, "abc")
    assert (output.ledgers, output.unavailable) == ({"run_origin": ledger}, ["run_gone"])
    assert result.model_text == "Retained evidence of 1 other run(s) read; 1 no longer readable."


class _Rounds:
    """An interaction port that keeps its rounds and records each call, in order."""

    def __init__(self) -> None:
        self.rounds: dict[str, ClarificationRecord] = {}
        self.calls: list[str] = []

    async def ensure_clarification(self, clarification: ClarificationRecord) -> ClarificationRecord:
        self.calls.append("ensure")
        return self.rounds.setdefault(clarification.clarification_id, clarification)

    async def question_rounds(self):
        self.calls.append("rounds")
        return tuple(self.rounds.values())


ROUND = {
    "clarification_id": "clr_round",
    "question": "Welche Region?",
    "options": [{"id": "o1", "label": "EU"}],
    "questions": [
        {"id": "q1", "prompt": "Welche Region?", "options": [{"id": "o1", "label": "EU", "description": ""}],
         "multi_select": False},
    ],
    "default_assumption": "EU",
}


def _ask(port: _Rounds | None, events: ProbeEvents) -> Any:
    ctx = dataclasses.replace(segment(events=events), interaction=port) if port is not None else segment(events=events)
    return asyncio.run(dispatch(_registry(), "interaction.ask_user", ROUND, invocation("interaction.ask_user"), ctx))


def test_a_question_asks_its_round_once_and_waits_until_it_is_answered():
    """The call runs again each time the run wakes: it finds its round, asks nothing twice and
    completes only once the round is answered."""
    port, events = _Rounds(), ProbeEvents()

    first = _ask(port, events)
    again = _ask(port, events)
    port.rounds["clr_round"] = dataclasses.replace(port.rounds["clr_round"], status="answered", answer="Nur EU")
    answered = _ask(port, events)

    assert (first.status, first.output, first.interrupt_payload) == (
        InvocationStatus.DEFERRED,
        None,
        {"kind": CLARIFICATION_INTERRUPT, "id": "clr_round"},
    )
    assert again.status is InvocationStatus.DEFERRED
    assert port.calls == ["rounds", "ensure", "rounds", "rounds"]
    assert port.rounds["clr_round"].run_id == "run_1"
    assert events.emitted == [(
        CLARIFICATION_REQUESTED_EVENT,
        {"clarification_id": "clr_round", "question": "Welche Region?", "options": [{"id": "o1", "label": "EU"}],
         "question_count": 1},
    )]
    assert answered.status is InvocationStatus.COMPLETED
    output = answered.output
    assert (output.clarification_id, output.status, output.answer, output.default_assumption) == (
        "clr_round", "answered", "Nur EU", "EU",
    )
    assert output.questions == ROUND["questions"]


def test_the_events_before_a_question_are_written_before_its_round():
    events = ProbeEvents()
    events.emit(PROBE_EVENT, {"probe": 1})

    class _Watching(_Rounds):
        async def ensure_clarification(self, clarification):
            self.flushed_at_ensure = events.flushed
            return await super().ensure_clarification(clarification)

    port = _Watching()
    _ask(port, events)

    assert port.flushed_at_ensure == 1


def test_a_question_without_an_interaction_port_fails_visibly():
    with pytest.raises(OperationError) as refused:
        _ask(None, ProbeEvents())

    assert (refused.value.code, refused.value.message) == (ErrorCode.RESOURCE_UNAVAILABLE, INTERACTION_UNAVAILABLE)
    # The category words the prefix once: the model reads it a single time.
    assert refused.value.model_text() == (
        "Tool unavailable: Questions to the user are not set up on this server. Name the gap."
    )


def test_a_research_call_the_full_run_queue_refuses_fails_and_starts_nothing():
    """A refusal of the queue is a failed call, not a finished one: the count, the event and the span
    read the status, and the model reads the queue's own words."""
    port = _Port(full_at=0)
    ctx = dataclasses.replace(segment(), children=port, policy=PARENT_RULES)

    with pytest.raises(OperationError) as refused:
        asyncio.run(
            dispatch(
                _registry(),
                "web.research",
                {"question": "Wie hoch ist der Leitzins?", "workflow_input": {"report_profile": "compact"}},
                invocation("web.research"),
                ctx,
            )
        )

    assert (refused.value.code, refused.value.message) == (ErrorCode.RESOURCE_UNAVAILABLE, QUEUE_FULL)
    assert [kind for kind, _ in port.events] == ["submit"]


def test_without_a_child_run_port_a_research_call_fails():
    """Without child runs no research starts: the call fails, so the count, the event and the span read it."""
    with pytest.raises(OperationError) as refused:
        asyncio.run(
            dispatch(
                _registry(),
                "web.research",
                {"question": "Wie hoch ist der Leitzins?", "workflow_input": {"report_profile": "compact"}},
                invocation("web.research"),
                segment(),
            )
        )

    assert (refused.value.code, refused.value.message) == (ErrorCode.RESOURCE_UNAVAILABLE, CHILD_RUNS_UNAVAILABLE)
