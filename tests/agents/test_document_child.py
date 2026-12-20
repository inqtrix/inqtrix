"""A document analysis runs once under its parent and returns verified passages privately."""

from __future__ import annotations

import asyncio
import threading

import pytest

from inqtrix.harness.contracts.budget import BudgetMeter
from inqtrix.providers.base import StructuredLLMResponse
from tests.contract._app import metered_llm
from tests.agents.test_document_analysis import DEADLINE, _body, _document, _service
from tests.agents.test_kernel_child_runs import ScriptedToolLLM, _text_turn, _tool_turn, make_client, wait_status


class _Reader(ScriptedToolLLM):
    windows = 0

    def supports_structured_output(self, *, model=None):
        return True

    async def acomplete_structured(self, prompt, **kwargs):
        if kwargs["schema_name"] == "DeepReviewVerdict":
            from tests.agents.test_kernel_review_gate import PASSING_VERDICT

            return StructuredLLMResponse(parsed=PASSING_VERDICT.model_dump(mode="json"))
        assert kwargs["schema_name"] == "WindowExtraction"
        self.windows += 1
        findings = [{"quote": DEADLINE, "claim": "Model-only claim.", "criteria": [1]}] if DEADLINE in prompt else []
        return StructuredLLMResponse(parsed={"findings": findings}, prompt_tokens=13, completion_tokens=5)


@pytest.mark.parametrize("partial", [False, True])
def test_an_analysis_resumes_the_parent_once_and_keeps_the_handoff_internal(monkeypatch, partial):
    service = _service()
    document = _document(service, _body(30000 if partial else 12000, {500: DEADLINE}))
    monkeypatch.setattr("inqtrix.server.container.build_knowledge_context", lambda *a, **kw: service._knowledge)
    if partial:
        from inqtrix.harness.budget import child_limits

        def limited(parent, batch_size):
            budget = child_limits(parent, batch_size)
            return budget.model_copy(update={"limits": {**budget.limits, BudgetMeter.MODEL_CALLS: 1}})

        monkeypatch.setattr("inqtrix.harness.budget.child_limits", limited)

    model = _Reader([
        _tool_turn("read_one", "analyze_document", {
            "document_ids": [document], "fields": ["Deadline"], "objective": "Check the deadline.",
        }),
        _text_turn("Die Frist ist belegt [K1]."),
    ])
    with make_client(monkeypatch, metered_llm(model)) as client:
        client.headers["x-inqtrix-workspace-id"] = "ws_kernel_contract"
        rejected = client.post("/v1/runs", json={"question": "Read", "mode": "document_analysis"})
        assert rejected.status_code == 400
        response = client.post("/v1/runs", json={
            "question": "Welche Frist gilt?", "mode": "agent_kernel", "autonomy": "autonomous",
            "source_policy": {"web": "disabled", "knowledge": "available"},
        })
        assert response.status_code == 202, response.text
        rid = response.json()["run_id"]
        parent = wait_status(client, rid, {"completed", "failed", "cancelled"})
        assert parent["status"] == "completed", parent
        [child] = client.get(f"/v1/runs/{rid}/children").json()["data"]
        assert child["mode"] == "document_analysis" and child["status"] == "completed"
        assert model.windows == 1
        assert child["snapshot"]["budget"]["meters"]["model_calls"]["committed"] == 1
        if partial:
            assert child["snapshot"]["stop_reason"] == "model_calls"
        result = client.get(f"/v1/runs/{child['run_id']}/result")
        assert result.status_code == 200 and "workflow_output" not in result.json()
        assert DEADLINE not in result.text and "Model-only claim." not in result.text
        [answer] = [row for row in model.chat_calls[-1]["messages"] if row["role"] == "tool"]
        assert DEADLINE in answer["content"] and "[K1]" in answer["content"]
        assert "Model-only claim." not in answer["content"]
        events = client.get(f"/v1/runs/{rid}/events?format=json").json()["data"]
        crossed = [e["data"] for e in events if e["type"] == "inqtrix.agent.child.progress"]
        assert any(row["child_run_id"] == child["run_id"] for row in crossed)
        if partial:
            assert "model_calls" in answer["content"] and "budget_exhausted" in answer["content"]
            assert any(row.get("snapshot", {}).get("stop_reason") == "model_calls" for row in crossed)


def test_two_calls_in_a_turn_wait_for_a_single_approved_analysis(monkeypatch):
    from dataclasses import replace
    from tests.agents.test_kernel_read_tools_policy import _pending_tool_approval

    service = _service()
    documents = [_document(service, _body(1200), title=title) for title in ("Eins", "Zwei")]
    monkeypatch.setattr("inqtrix.server.container.build_knowledge_context", lambda *a, **kw: service._knowledge)

    def call(key, ids):
        return _tool_turn(key, "analyze_document", {
            "document_ids": ids, "fields": ["Deadline"], "objective": "Check the deadline.",
        })

    first, second = [call(f"separate_{i}", [doc]) for i, doc in enumerate(documents)]
    reader = _Reader([
        replace(first, tool_calls=first.tool_calls + second.tool_calls),
        call("together", documents),
        _text_turn("Die Frist ist offen."),
    ])
    with make_client(monkeypatch, metered_llm(reader)) as client:
        response = client.post("/v1/runs", json={
            "question": "Welche Frist gilt?", "mode": "agent_kernel", "autonomy": "strict",
        })
        assert response.status_code == 202
        rid = response.json()["run_id"]
        wait_status(client, rid, {"waiting_for_approval"})
        assert client.get(f"/v1/runs/{rid}/children").json()["data"] == []
        assert reader.windows == 0
        approval = _pending_tool_approval(client, rid)
        [action] = approval["payload"]["actions"]
        assert action["args"]["document_ids"] == documents
        decided = client.post(f"/v1/runs/{rid}/approvals/{approval['approval_id']}", json={"decision": "approve"})
        assert decided.is_success
        wait_status(client, rid, {"completed"})
        [child] = client.get(f"/v1/runs/{rid}/children").json()["data"]
        assert child["origin_key"] == "together" and reader.windows == 2


def test_stopping_the_reader_does_not_stop_its_parent(monkeypatch):
    service = _service()
    document = _document(service, _body(1000))
    monkeypatch.setattr("inqtrix.server.container.build_knowledge_context", lambda *a, **kw: service._knowledge)
    from contextlib import contextmanager
    from inqtrix.harness.progress import ProgressPublisher

    exited = threading.Event()
    bind = ProgressPublisher.bind

    @contextmanager
    def observe(self, scope, scope_id, **kwargs):
        try:
            with bind(self, scope, scope_id, **kwargs) as reporter:
                yield reporter
        finally:
            if kwargs.get("operation_id") == "documents.analyze" and scope == "phase":
                exited.set()

    monkeypatch.setattr(ProgressPublisher, "bind", observe)
    reading = threading.Event()

    class Waiting(_Reader):
        async def acomplete_structured(self, prompt, **kwargs):
            reading.set()
            await asyncio.Future()

    model = Waiting([
        _tool_turn("stop_read", "analyze_document", {
            "document_ids": [document], "fields": ["Deadline"], "objective": "Check the deadline.",
        }),
        _text_turn("Die Frist ist offen."),
    ])
    with make_client(monkeypatch, metered_llm(model)) as client:
        response = client.post("/v1/runs", json={
            "question": "Welche Frist gilt?", "mode": "agent_kernel", "autonomy": "autonomous",
        })
        assert response.status_code == 202
        rid = response.json()["run_id"]
        assert reading.wait(5)
        [child] = client.get(f"/v1/runs/{rid}/children").json()["data"]
        cid = child["run_id"]
        assert client.post(f"/v1/runs/{cid}/cancel").is_success
        wait_status(client, cid, {"cancelled"})
        assert exited.is_set()
        wait_status(client, rid, {"completed"})
        [tool] = [row for row in model.chat_calls[-1]["messages"] if row["role"] == "tool"]
        assert "cancelled" in tool["content"] and "unless the user" in tool["content"]
        assert len(client.get(f"/v1/runs/{rid}/children").json()["data"]) == 1


def test_a_removed_document_never_reaches_the_resumed_parent(monkeypatch):
    from inqtrix.services.child_runs import ServiceChildRunPort

    service = _service()
    document = _document(service, _body(1200, {500: DEADLINE}))
    monkeypatch.setattr("inqtrix.server.container.build_knowledge_context", lambda *a, **kw: service._knowledge)
    original = ServiceChildRunPort.outcome

    async def remove_after_completion(port, ctx, child_run_id):
        outcome = await original(port, ctx, child_run_id)
        if outcome.workflow_output is not None:
            await service.delete_document(document)
        return outcome

    monkeypatch.setattr(ServiceChildRunPort, "outcome", remove_after_completion)
    model = _Reader([_tool_turn("removed", "analyze_document", {
        "document_ids": [document], "fields": ["Deadline"], "objective": "Check the deadline.",
    })])
    with make_client(monkeypatch, metered_llm(model)) as client:
        response = client.post("/v1/runs", json={
            "question": "Welche Frist gilt?", "mode": "agent_kernel", "autonomy": "autonomous",
        })
        assert response.status_code == 202
        rid = response.json()["run_id"]
        parent = wait_status(client, rid, {"failed", "cancelled", "completed"})
        assert parent["status"] == "failed"
        assert parent["error"]["type"] == "authorization_revoked"
        assert len(model.chat_calls) == model.windows == 1
