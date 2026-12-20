"""The kernel's phases, ticked off from the facts of its runs.

Its calls open the phase their tool's hint names: two calls of one turn with two hints make two active
phases. A phase ends once its last open call finished and another phase began; the answer turn runs
``write``. Every row writes the run's snapshot, which holds the phases. A resumed run takes the phases
from its stored snapshot and the calls still open from its checkpoint. In the trace, each call's tool span
carries the phase its tool names, and the span of ``write`` holds the model call that wrote the answer.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

pytest.importorskip("langchain")

from inqtrix.harness.contracts.events import PHASE_CHANGED_EVENT  # noqa: E402
from inqtrix.harness.contracts.workflows import PhaseChangedPayload  # noqa: E402
from inqtrix.providers.base import ChatTurn, ToolCallRequest  # noqa: E402
from tests._catalog import declared_catalog  # noqa: E402
from tests.agents.test_kernel_prompt_events import (  # noqa: E402
    ScriptedToolLLM,
    _text_turn,
    _web_turn,
    make_client,
    wait_status,
)


def _parallel_turn() -> ChatTurn:
    """One turn that searches the web and reads the evidence index beside it."""
    return ChatTurn(
        text="Ich suche und lese zugleich.",
        tool_calls=(
            ToolCallRequest(id="call_web", name="web_instant", arguments={"query": "Marktlage"}),
            ToolCallRequest(id="call_read", name="read_evidence", arguments={}),
        ),
        finish_reason="tool_calls",
        model="high-model",
        prompt_tokens=10,
        completion_tokens=5,
        raw=None,
    )


def _run(client: Any, autonomy: str) -> str:
    return client.post(
        "/v1/runs",
        json={"question": "Wie steht der Markt?", "mode": "agent_kernel", "autonomy": autonomy},
    ).json()["run_id"]


def _events(client: Any, run_id: str) -> list[dict[str, Any]]:
    return client.get(f"/v1/runs/{run_id}/events?format=json").json()["data"]


def _rows(events: list[dict[str, Any]]) -> list[PhaseChangedPayload]:
    return [PhaseChangedPayload.model_validate(event["data"]) for event in events if event["type"] == PHASE_CHANGED_EVENT]


def test_two_parallel_hints_make_two_active_phases_each_ended_by_its_own_facts() -> None:
    llm = ScriptedToolLLM([_parallel_turn(), _text_turn("Der Markt wächst.")])
    client = make_client(llm)
    with client:
        run_id = _run(client, "autonomous")
        wait_status(client, run_id, {"completed"})
        events = _events(client, run_id)
        stored = client.get(f"/v1/runs/{run_id}").json()["snapshot"]

    rows = _rows(events)
    assert [(row.phase_id, row.state) for row in rows] == [
        ("research", "active"),
        ("read_evidence", "active"),
        ("research", "done"),
        # The read finished too, yet its phase waits: no phase began after it.
        ("read_evidence", "done"),
        ("write", "active"),
        # A request without a Stufe leaves its review out.
        ("review", "skipped"),
        ("write", "done"),
    ]
    assert {event["schema_version"] for event in events if event["type"] == PHASE_CHANGED_EVENT} == {2}
    # While both calls run, the run's snapshot holds both phases active.
    assert [(entry["phase_id"], entry["state"]) for entry in rows[1].snapshot["phases"]] == [
        ("research", "active"),
        ("read_evidence", "active"),
    ]
    assert (rows[2].count, rows[2].total) == (1, 1)
    # The answer is written: the run's last row says so, its phases done or left out.
    assert rows[-1].snapshot["phase"] == "done"
    assert {entry["state"] for entry in rows[-1].snapshot["phases"]} == {"done", "skipped"}
    # A finished call's row writes the run's snapshot with the call counted.
    finished = [event["data"] for event in events if event["type"] == "inqtrix.agent.tool.finished"]
    research = [
        entry for data in finished for entry in data["snapshot"]["phases"] if entry["phase_id"] == "research"
    ]
    assert research and research[-1]["count"] == 1
    assert [entry["phase_id"] for entry in stored["phases"]] == ["research", "read_evidence", "write", "review"]


def test_a_resumed_run_waits_for_the_call_its_checkpoint_shows_open() -> None:
    """The gated search started before the run parked; the resumed segment counts it when it ends."""
    llm = ScriptedToolLLM([_web_turn(), _text_turn("Fertig.")])
    client = make_client(llm)
    with client:
        run_id = _run(client, "strict")
        wait_status(client, run_id, {"waiting_for_approval"})
        parked = [(row.phase_id, row.state, row.count, row.total) for row in _rows(_events(client, run_id))]
        approval = client.get(f"/v1/runs/{run_id}/approvals").json()["data"][0]
        client.post(f"/v1/runs/{run_id}/approvals/{approval['approval_id']}", json={"decision": "approve"})
        wait_status(client, run_id, {"completed"})
        rows = _rows(_events(client, run_id))

    assert parked == [("research", "active", 0, 1)]
    assert [(row.phase_id, row.state, row.count, row.total) for row in rows] == [
        ("research", "active", 0, 1),
        ("research", "done", 1, 1),
        ("write", "active", None, None),
        ("review", "skipped", None, None),
        ("write", "done", None, None),
    ]
    assert rows[1].started_at == rows[0].started_at


def _hinted_turn() -> ChatTurn:
    """One turn that searches the web, reads the evidence index and ticks its to-do list."""
    return ChatTurn(
        text="",
        tool_calls=(
            ToolCallRequest(id="call_web", name="web_instant", arguments={"query": "Marktlage"}),
            ToolCallRequest(id="call_read", name="read_evidence", arguments={}),
            ToolCallRequest(
                id="call_todo",
                name="write_todos",
                arguments={"todos": [{"content": "Quellen prüfen", "status": "in_progress"}]},
            ),
        ),
        finish_reason="tool_calls",
        model="high-model",
        prompt_tokens=10,
        completion_tokens=5,
        raw=None,
    )


def test_the_tool_span_of_each_call_carries_the_phase_its_tool_names(recording: Any) -> None:
    """``research`` and ``read_evidence`` have no span of their own: a call's tool span carries the phase its tool's
    hint names, in the attribute a phase block's span carries; a call whose tool names none carries no phase."""
    llm = ScriptedToolLLM([_hinted_turn(), _text_turn("Der Markt wächst.")])
    client = make_client(llm)
    with client:
        run_id = _run(client, "autonomous")
        wait_status(client, run_id, {"completed"})

    phases = {
        span.attributes["gen_ai.tool.call.id"]: span.attributes.get("inqtrix.phase")
        for span in recording.get_finished_spans()
        if (span.attributes or {}).get("gen_ai.operation.name") == "execute_tool"
    }
    assert phases == {"call_web": "research", "call_read": "read_evidence", "call_todo": None}


class _TimedLLM(ScriptedToolLLM):
    """The scripted model, noting when each of its turns ran, in the clock of the spans (Unix nanoseconds)."""

    def __init__(self, turns: list[ChatTurn]) -> None:
        super().__init__(turns)
        self.turns_ran: list[tuple[int, int]] = []

    def chat(self, messages: Any, *, tools: Any = None, **kwargs: Any) -> ChatTurn:
        started = time.time_ns()
        turn = super().chat(messages, tools=tools, **kwargs)
        self.turns_ran.append((started, time.time_ns()))
        return turn


def test_the_span_of_write_holds_the_model_call_that_wrote_the_answer_and_the_work_after_it(recording: Any) -> None:
    """A turn is the answer turn only once it ended: the span of ``write`` starts where that turn began, after the
    turn before it ended, and ends after the answer's checks."""
    llm = _TimedLLM([_web_turn(), _text_turn("Der Markt wächst.")])
    client = make_client(llm)
    with client:
        run_id = _run(client, "autonomous")
        wait_status(client, run_id, {"completed"})

    (write,) = [span for span in recording.get_finished_spans() if span.name == "phase.write"]
    searched, answered = llm.turns_ran
    assert searched[1] <= write.start_time <= answered[0]
    assert answered[1] <= write.end_time


def test_each_kernel_tool_names_the_phase_it_serves() -> None:
    """Searches serve ``research``, reads of evidence and documents ``read_evidence``; asking, writing and
    loading a skill serve none."""
    from inqtrix.harness import tool_presentations

    hints = {tool: presentation.phase_hint for tool, presentation in tool_presentations(declared_catalog()).items()}

    assert hints == {
        "web_instant": "research",
        "run_web_research": "research",
        "search_project_knowledge": "research",
        "delegate_batch": "research",
        "search_context": "research",
        "search_editor_document": "research",
        "read_evidence": "read_evidence",
        "read_research_report": "read_evidence",
        "read_context": "read_evidence",
        "read_project_document": "read_evidence",
        "cite_document_passages": "read_evidence",
        "analyze_document": "read_evidence",
        "read_editor_document": "read_evidence",
        "read_canvas": None,
        "write_canvas": None,
        "propose_editor_patch": None,
        "ask_user": None,
        "load_skill": None,
    }
