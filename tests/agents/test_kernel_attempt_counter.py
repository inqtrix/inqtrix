"""The attempt counter: a resumed segment counts the attempt markers its run left.

``dispatch`` leaves a marker right before the handler of an operation that is not idempotent. A
segment that starts again reads the markers of its run; a call that already left one runs as its
next attempt, and ``dispatch`` refuses it instead of making the effect a second time.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from inqtrix.harness.contracts.sources import MATERIAL_DEPENDENCIES
from inqtrix.harness.contracts.events import TOOL_ATTEMPT_EVENT
from inqtrix.runs.memory_store import RunStore
from inqtrix.runs.records import RunStatus
from inqtrix.services.execution_context import attempt_counts
from tests._catalog import answering, bound_kernel_tools
from tests.agents.test_kernel_editor_collaboration import _EDITS, _editor_doubles, _tool_deps
from tests._run_bodies import on_lane

pytest.importorskip("langchain")


def test_each_call_counts_its_own_markers() -> None:
    markers = [
        {"invocation_id": "call_a", "operation_id": "editor.patch.propose", "args_sha256": "1"},
        {"invocation_id": "call_a", "operation_id": "editor.patch.propose", "args_sha256": "1"},
        {"invocation_id": "call_b", "operation_id": "editor.patch.propose", "args_sha256": "1"},
    ]

    assert attempt_counts(markers) == {
        ("call_a", "editor.patch.propose", "1"): 2,
        ("call_b", "editor.patch.propose", "1"): 1,
    }


def test_the_memory_store_keeps_the_markers_beyond_its_replay_ring() -> None:
    store = RunStore(max_concurrent=1, max_queue_size=2, completed_ttl_seconds=30, event_buffer_size=5)
    marker = {"invocation_id": "call_a", "operation_id": "editor.patch.propose", "args_sha256": "1", "attempt": 1}

    def work(handle):
        handle.emit(TOOL_ATTEMPT_EVENT, marker)
        for index in range(20):  # evicts the marker from the ring
            handle.emit("phase", {"status": f"step-{index}"})
        handle.emit_answer("done")

    run_id = store.submit(mode="research", workflow_contract=1, question="ring", stack_name="default", work=on_lane(work))["run_id"]
    deadline = time.time() + 10
    while store._records[run_id].status is not RunStatus.COMPLETED and time.time() < deadline:
        time.sleep(0.05)

    assert all(event["type"] != TOOL_ATTEMPT_EVENT for event in store._records[run_id].events)
    assert asyncio.run(store.aattempt_markers(run_id)) == [marker]


@pytest.fixture
def proposals():
    calls: list[dict[str, Any]] = []
    deps = _tool_deps(answering(_editor_doubles(calls)))
    yield calls, deps


def _invoke(deps, name: str, arguments: dict[str, Any], call_id: str) -> Any:
    tool = next(tool for tool in bound_kernel_tools(deps) if tool.name == name)
    return tool.invoke({"type": "tool_call", "name": name, "args": arguments, "id": call_id})


def test_a_proposal_that_left_its_marker_runs_no_second_time_after_a_restart(proposals) -> None:
    """The first attempt runs once with attempt 1; after a restart the same call is refused as outcome unknown."""
    calls, deps = proposals
    _invoke(deps, "read_editor_document", {"document_id": "ed_md"}, "call_read")
    arguments = {"document_id": "ed_md", "edits": _EDITS}

    first = _invoke(deps, "propose_editor_patch", arguments, "call_propose")
    after_first = len(calls)
    markers = list(deps.execution.events.attempts)
    # The segment that starts after a crash counts what its run left.
    deps.tool_attempts = attempt_counts(markers)
    again = _invoke(deps, "propose_editor_patch", arguments, "call_propose")
    after_again = len(calls)
    other = _invoke(deps, "propose_editor_patch", arguments, "call_other")

    assert (first.status, after_first) == ("success", 1)
    assert [(marker["invocation_id"], marker["attempt"]) for marker in markers] == [("call_propose", 1)]
    assert (again.status, after_again) == ("error", 1)
    assert again.content.startswith("Tool error (outcome_unknown):")
    assert again.artifact[MATERIAL_DEPENDENCIES]["editor_documents"][0]["document_id"] == "ed_md"
    assert (other.status, len(calls)) == ("success", 2)


def test_a_marker_left_by_a_crash_refuses_the_approved_proposal_after_the_restart(monkeypatch) -> None:
    """The acceptance of the counter on the server: the proposal waits for its approval (strict mode), a crash
    left its marker, and the segment that resumes after the approval refuses the call instead of proposing again."""
    from inqtrix.harness.dispatch import args_sha256
    from tests.agents.test_kernel_editor_collaboration import (
        _actions, _decide, _install_doubles, _pending, _propose, _reply, _settle, _submit, _turn,
    )
    from tests.agents.test_kernel_read_tools_policy import RecordingSearch, ScriptedToolLLM, _text_turn, _tool_turn, make_client

    proposal = _propose("call_propose", "ed_md")
    llm = ScriptedToolLLM([
        _tool_turn("call_read", "read_editor_document", {"document_id": "ed_md"}),
        _turn(proposal),
        _text_turn("Die Änderung steht in der Antwort."),
    ])
    proposals = _install_doubles(monkeypatch)
    client = make_client(llm, RecordingSearch())
    with client:
        run_id = _submit(client, autonomy="strict")
        read_card = _pending(client, run_id)
        assert _actions(read_card) == ["read_editor_document"]
        _decide(client, run_id, read_card, {"decision": "approve"})
        card = _pending(client, run_id)
        assert _actions(card) == ["propose_editor_patch"]
        client.container.run_store.emit(run_id, TOOL_ATTEMPT_EVENT, {
            "invocation_id": "call_propose", "operation_id": "editor.patch.propose", "spec_version": 1,
            "args_sha256": args_sha256(dict(proposal.arguments)), "origin": "model", "attempt": 1,
        })
        _decide(client, run_id, card, {"decision": "approve"})
        summary = _settle(client, run_id)

    assert summary["status"] == "completed", summary
    assert proposals == []
    assert _reply(llm, "call_propose").startswith("Tool error (outcome_unknown):")
