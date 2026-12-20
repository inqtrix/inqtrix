"""Private session messages over the real session router and local store."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from inqtrix.agents.control_memory import MemoryAgentControlStore
from inqtrix.auth.principal import Principal, UserContext
from inqtrix.project.agent_sessions_memory import MemoryAgentSessionStore
from inqtrix.runs.memory_store import RunStore
from inqtrix.runs.records import RunRecord, RunStatus
from inqtrix.server.routers.agent_sessions import build_router
from inqtrix.services.agent_context import AgentContextResolver
from inqtrix.services.agent_sessions_service import AgentSessionsService
from inqtrix.settings import Settings

OWNER = uuid.uuid4()
SESSION = "as-test"
TARGET = "run-root"
PATH = f"/v1/agent-sessions/{SESSION}/inputs"


def client(service, owner=OWNER, *, knowledge=None):
    principal = Principal(user_id=owner, kind="oidc_session", role="member")
    settings = Settings()
    resolver = AgentContextResolver(
        providers=None, strategies=None, settings=settings,
        registry=SimpleNamespace(ids=lambda **_: ("agent_kernel",)),
    )
    app = FastAPI()
    app.include_router(build_router(SimpleNamespace(
        agent_sessions_service=service, asset_deletion_service=None, agent_control_service=None,
        auth_provider=None, principal_dependency=lambda: principal,
        user_context_dependency=lambda: UserContext(principal=principal),
        settings=settings, resolver=resolver, knowledge_service=knowledge,
    )))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def message(**fields):
    return {"text": "Add the second comparison.", "client_key": str(uuid.uuid4()),
            "delivery": "next_step", "target_run_id": TARGET, **fields}


@pytest_asyncio.fixture
async def memory():
    store = MemoryAgentSessionStore()
    runs = RunStore(max_concurrent=1, max_queue_size=2, completed_ttl_seconds=900, event_buffer_size=32)
    await store.claim_session(id=SESSION, title="Example", created_at=1, created_by_user_id=OWNER, workspace_id=None)
    root = RunRecord(
        run_id=TARGET, session_id=SESSION, kind="agent", mode="agent_kernel", status=RunStatus.WAITING_FOR_INPUT,
        question="Example", stack_name="default", workspace_id=None, created_at=1, work=None, workflow_contract=1,
        created_by_user_id=OWNER, execution_actor_user_id=OWNER, created_by_tenant_id="default",
    )
    runs._records[TARGET] = root
    control = MemoryAgentControlStore()
    service = AgentSessionsService(store=store, run_store=runs, control_store=control)
    knowledge = SimpleNamespace(knowledge=SimpleNamespace(store=SimpleNamespace()), resolve_ask_scope=AsyncMock(return_value=["one"]))
    async with client(service, knowledge=knowledge) as http:
        http.runs = runs
        http.control = control
        http.knowledge = knowledge
        yield http, root
    await runs.aclose()


@pytest.mark.asyncio
async def test_messages_stay_separate_from_answers_and_cancellation_replays_the_receipt(memory):
    http, root = memory
    original = message()
    response = await http.post(PATH, json=original)
    assert response.status_code == 200, response.text
    first = response.json()
    assert first["sequence"] == 1 and first["input_id"].startswith("inp_") and first["state"] == "pending"
    assert first["hold_reason"] is None and root.status == RunStatus.WAITING_FOR_INPUT
    assert (await http.post(PATH, json=original)).json() == first
    for changes in ({"text": "Different"}, {"target_run_id": "other"}, {"delivery": "next_turn"}):
        assert (await http.post(PATH, json=original | changes)).status_code == 409
    second = (await http.post(PATH, json=message())).json()
    assert second["sequence"] == 2 and second["input_id"] != first["input_id"]
    assert (await http.get(PATH, params={"after": 1})).json()["data"] == [second]
    for _ in range(2):
        cancelled = await http.post(f"{PATH}/{first['input_id']}/cancel")
        assert cancelled.json()["state"] == "cancelled"
    assert (await http.post(PATH, json=original)).json() == cancelled.json()
    assert len((await http.get(PATH)).json()["data"]) == 2


@pytest.mark.asyncio
async def test_limits_count_utf8_and_replay_before_capacity_and_release_only_on_withdrawal(memory):
    http, _ = memory
    assert (await http.post(PATH, json=message(text="ö" * 8193))).status_code == 400
    for _ in range(4):
        original = message(text="ö" * 8192)
        response = await http.post(PATH, json=original)
        assert response.status_code == 200
    assert (await http.post(PATH, json=original)).json() == response.json()
    assert (await http.post(PATH, json=message())).status_code == 409
    assert (await http.post(f"{PATH}/{response.json()['input_id']}/cancel")).status_code == 200
    for _ in range(13):
        assert (await http.post(PATH, json=message())).status_code == 200
    assert (await http.post(PATH, json=message())).status_code == 409
    page = (await http.get(PATH, params={"target_run_id": TARGET, "after": 14})).json()
    assert page["remaining"] == {"messages": 0, "bytes": 16384 - 13 * len(message()["text"])}
    assert len(page["data"]) == 3


@pytest.mark.asyncio
async def test_invalid_or_out_of_scope_requests_cannot_change_the_session(memory):
    http, root = memory
    for changes in ({"client_key": "bad"}, {"author_user_id": str(OWNER)}, {"text": " "},
                    {"text": "invalid\0text"}, {"options": {"autonomy": "autonomous"}},
                    {"target_run_id": ""}, {"delivery": "answer"}):
        assert (await http.post(PATH, json=message(**changes))).status_code == 400
    for kind in ("collection", "project"):
        denied = await http.post(PATH, json=message(source_refs=[{"kind": kind, "id": "foreign"}]))
        assert denied.status_code == 403
        assert denied.json()["error"]["message"] == "Collections and projects require a new run."
    assert (await http.post(PATH, json=message(target_run_id="other"))).status_code == 404
    root.kind = "agent_child"
    assert (await http.post(PATH, json=message())).status_code == 404
    assert (await http.get(PATH)).json()["data"] == []


@pytest.mark.asyncio
async def test_a_late_hint_or_unproven_followup_is_held_without_automatic_conversion(memory):
    http, root = memory
    root.status = RunStatus.COMPLETED
    for delivery in ("next_step", "next_turn"):
        response = await http.post(PATH, json=message(delivery=delivery))
        assert response.status_code == 200, response.text
        row = response.json()
        assert row["delivery"] == delivery and row["state"] == "pending"
        assert row["hold_reason"] and row["followup_run_id"] is None


def test_kernel_publishes_input_limits_and_denies_an_unavailable_followup_without_another_run():
    from tests.agents.test_kernel_walking_skeleton import (
        ScriptedToolLLM, _answer_turn, make_kernel_client, wait_status,
    )

    with make_kernel_client(
        ScriptedToolLLM([_answer_turn()]), platform_overrides={"INQTRIX_AGENT_ALLOW_AUTONOMOUS": False},
    ) as http:
        limits = http.get("/v1/capabilities").json()["agent"]["inputs"]
        assert limits["max_messages"] == 16 and limits["max_sources"] == 1
        assert (limits["max_message_bytes"], limits["max_total_bytes"]) == (16384, 65536)
        response = http.post("/v1/runs", json={
            "session_id": SESSION, "question": "Nenne einen Baum.", "mode": "agent_kernel",
        })
        assert response.status_code == 202, response.text
        target = response.json()["run_id"]
        wait_status(http, target, {"completed"})
        hint = http.post(PATH, json=message(target_run_id=target))
        assert hint.json()["hold_reason"] == "too_late"
        followup = message(target_run_id=target, delivery="next_turn")
        forbidden = http.post(PATH, json=followup | {"options": {"autonomy": "autonomous"}})
        assert forbidden.status_code == 403 and forbidden.json()["error"]["type"] == "autonomy_not_allowed"
        assert len(http.get(PATH).json()["data"]) == 1
        assert len(http.get("/v1/runs").json()["data"]) == 1


@pytest.mark.asyncio
async def test_replay_precedes_source_resolution_and_the_scope_cannot_widen(memory):
    http, root = memory
    knowledge = http.knowledge
    options = {"knowledge_filters": {"scope": "all", "collection_ids": ["one"]}}
    payload = message(delivery="next_turn", options=options)
    response = await http.post(PATH, json=payload)
    assert response.status_code == 200
    knowledge.knowledge.store.is_available = lambda: False
    assert (await http.post(PATH, json=payload)).json() == response.json()
    assert (await http.post(PATH, json=message(delivery="next_turn", options=options))).status_code == 503
    knowledge.resolve_ask_scope.assert_awaited_once()
    assert knowledge.resolve_ask_scope.call_args.args == (["one"],)


def test_an_unscoped_followup_does_not_invent_an_empty_collection_pin():
    from inqtrix.execution_authority import pinned_knowledge_collection_ids
    from inqtrix.server.routers.agent_sessions import AgentInputIn

    body = AgentInputIn.model_validate(message(delivery="next_turn", options={"knowledge_filters": {"scope": "all"}}))
    filters = body.options.model_dump(mode="json", exclude_none=True)["knowledge_filters"]
    assert filters == {"scope": "all"}
    assert pinned_knowledge_collection_ids(filters, scoped_principal=False) is None


@pytest.mark.asyncio
async def test_canvas_reference_requires_the_selected_revision_in_memory(memory):
    http, root = memory
    control = http.control
    for _ in range(2):
        await control.upsert_artifact(
            session_id=SESSION, run_id=TARGET, artifact_id="art-note", kind="deliverable", title="Example",
            status="ready", updated_by="agent", content_markdown="Example", payload={}, refs=[],
        )
    ref = {"kind": "canvas", "id": "art-note", "revision": 1}
    assert (await http.post(PATH, json=message(source_refs=[ref]))).status_code == 200
    other = ref | {"kind": "collection"}
    assert (await http.post(PATH, json=message(source_refs=[other]))).status_code == 403
    control._revisions["art-note"].pop(0)
    assert (await http.post(PATH, json=message(source_refs=[ref]))).status_code == 403
    assert (await http.post(PATH, json=message(source_refs=[ref | {"revision": 2**31}]))).status_code == 400


def test_only_a_full_conversation_answer_leaves_an_eligible_predecessor(monkeypatch):
    from tests.agents.test_kernel_walking_skeleton import (
        ScriptedToolLLM, _answer_turn, _two_read_calls_turn, make_kernel_client, wait_status,
    )

    llm = ScriptedToolLLM([_answer_turn(), _two_read_calls_turn()])
    from tests._catalog import set_tool_allowance
    set_tool_allowance(monkeypatch, 1)
    with make_kernel_client(llm) as http:
        body = {"session_id": SESSION, "question": "Auftrag.", "mode": "agent_kernel"}
        first = http.post("/v1/runs", json=body).json()["run_id"]
        wait_status(http, first, {"completed"})
        sessions = http.container.agent_sessions_service.store
        assert sessions._followup_after[SESSION] == first
        assert "full_answer" not in http.get(f"/v1/runs/{first}/result").json()
        # No wake here: exercise a manual start racing the pending reservation.
        monkeypatch.setattr(http.container.agent_sessions_service, "_start_followups", None)
        reserved = http.post(PATH, json=message(delivery="next_turn", target_run_id=first))
        assert reserved.status_code == 200 and reserved.json()["hold_reason"] is None
        rejected = http.post("/v1/runs", json=body)
        assert rejected.status_code == 409
        assert sessions._followup_after[SESSION] == first
        assert http.post(f"{PATH}/{reserved.json()['input_id']}/cancel").status_code == 200

        second = http.post("/v1/runs", json=body).json()["run_id"]
        wait_status(http, second, {"waiting_for_input"})
        assert SESSION not in sessions._followup_after
        late = http.post(PATH, json=message(delivery="next_turn", target_run_id=first))
        assert late.json()["hold_reason"] == "no_confirmed_predecessor"
        follow = http.post(PATH, json=message(delivery="next_turn", target_run_id=second))
        assert follow.json()["hold_reason"] is None
        row = http.get(f"/v1/runs/{second}/clarifications").json()["data"][0]
        accepted = http.post(
            f"/v1/runs/{second}/clarifications/{row['clarification_id']}", json={"option_id": "partial"},
        )
        assert accepted.status_code == 200
        wait_status(http, second, {"completed"})
        assert SESSION not in sessions._followup_after
        assert http.get(PATH).json()["data"][-1]["hold_reason"] == "no_confirmed_predecessor"
        assert len(llm.chat_calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", ["completed", "failed", "cancelled"])
async def test_manual_completion_without_a_kernel_answer_never_releases_the_next_order(memory, ended):
    http, root = memory
    for delivery in ("next_step", "next_turn"):
        assert (await http.post(PATH, json=message(delivery=delivery))).status_code == 200
    if ended == "completed":
        await http.runs.acomplete(root.run_id, {"answer": "Example"})
    elif ended == "failed":
        await http.runs.afail(root.run_id, "Example")
    else:
        await http.runs.amark_cancelled(root.run_id, reason="cancelled")
    rows = (await http.get(PATH)).json()["data"]
    assert [r["delivery"] for r in rows] == ["next_step", "next_turn"]
    assert all(r["hold_reason"] and r["state"] == "pending" for r in rows)
    assert all(r["followup_run_id"] is None for r in rows)


def _delivered(client, count):
    import time

    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        rows = client.get(PATH).json()["data"]
        if len(rows) == count and all(row["state"] == "consumed" or row["hold_reason"] for row in rows):
            return rows
        time.sleep(0.02)
    pytest.fail(f"Inputs not settled: {[(r['state'], r['hold_reason']) for r in rows]}")


def test_late_explicit_followup_is_the_next_assignment_once_even_after_http_replay(recording):
    from tests.agents.test_kernel_walking_skeleton import (
        ScriptedToolLLM, _answer_turn, make_kernel_client, run_events, wait_status,
    )

    llm = ScriptedToolLLM([_answer_turn(), _answer_turn()])
    with make_kernel_client(llm) as http:
        root = http.post("/v1/runs", json={
            "session_id": SESSION, "question": "Erster Auftrag.", "mode": "agent_kernel",
        }).json()["run_id"]
        wait_status(http, root, {"completed"})
        body = message(target_run_id=root, delivery="next_turn", text="Zweiter Auftrag.",
                       options={"autonomy": "strict", "agent_overrides": {
                           "tier": "schnell", "budget_checkpoint": {"meter": "model_calls", "value": 8},
                       }})
        accepted = http.post(PATH, json=body)
        assert accepted.status_code == 200 and accepted.json()["followup_run_id"]
        [receipt] = _delivered(http, 1)
        assert receipt["state"] == "consumed" and receipt["hold_reason"] is None
        second = receipt["followup_run_id"]
        assert second != root
        wait_status(http, second, {"completed"})
        assert http.post(PATH, json=body).json() == receipt
        assert len(http.get("/v1/runs").json()["data"]) == 2
        assert len(llm.chat_calls) == 2
        assert str(llm.chat_calls[-1]["messages"]).count("Zweiter Auftrag.") == 1
        events = [event for event in run_events(http, second) if event["type"] == "inqtrix.agent.input.consumed"]
        assert [event["data"]["message_id"] for event in events] == ["agent-input:" + receipt["input_id"]]
        stored = http.container.run_store._records[second]
        assert stored.request_payload["followup_choices"]["tier"] == "schnell"
        main = next(event["data"] for event in run_events(http, second)
                    if event["type"] == "inqtrix.node.model_resolution" and event["data"]["node"] == "agent_kernel")
        assert stored.request_payload["followup_choices"]["effort"] == main["effort"] == "low"
        assert stored.question == "Zweiter Auftrag."
        assert stored.agent_overrides["autonomy"] == "strict"
        from inqtrix.harness.contracts.budget import BudgetMeter
        accounts = http.container.run_store.budget_accounts
        assert accounts[root].limits.limits[BudgetMeter.MODEL_CALLS] == 30
        assert accounts[second].limits.extension_range(BudgetMeter.MODEL_CALLS) == (8, 12)
        assert stored.agent_overrides["tier"] == "schnell"
        [submit] = [s for s in recording.get_finished_spans() if s.name == "inqtrix.followup.submit"]
        assert submit.parent is None
        assert stored.trace_id == format(submit.context.trace_id, "032x")


def test_queued_orders_wait_for_the_question_then_each_previous_answer(recording):
    from inqtrix.observability import semconv
    from inqtrix.observability.otel import operation_span
    from tests.agents.test_kernel_walking_skeleton import (
        ScriptedToolLLM, _answer_turn, _ask_turn, make_kernel_client, wait_status,
    )

    llm = ScriptedToolLLM([_ask_turn(), _answer_turn(), _answer_turn(), _answer_turn()])
    with make_kernel_client(llm) as http:
        with operation_span("request"):
            root = http.post("/v1/runs", json={
                "session_id": SESSION, "question": "Erster Auftrag.", "mode": "agent_kernel",
            }).json()["run_id"]
        wait_status(http, root, {"waiting_for_input"})
        for value in ("Auftrag zwei.", "Auftrag drei."):
            receipt = http.post(PATH, json=message(target_run_id=root, delivery="next_turn", text=value)).json()
            assert receipt["state"] == "pending" and receipt["followup_run_id"] is None
        assert len(llm.chat_calls) == 1
        [row] = http.get(f"/v1/runs/{root}/clarifications").json()["data"]
        response = http.post(
            f"/v1/runs/{root}/clarifications/{row['clarification_id']}", json={"answer": "Kompakt."},
        )
        assert response.status_code == 200
        first, second = _delivered(http, 2)
        assert first["state"] == second["state"] == "consumed"
        assert first["followup_run_id"] != second["followup_run_id"]
        for item in (first, second):
            wait_status(http, item["followup_run_id"], {"completed"})
        assert len(llm.chat_calls) == 4
        assert "Auftrag zwei." in str(llm.chat_calls[2]["messages"])
        assert "Auftrag drei." not in str(llm.chat_calls[2]["messages"])
        assert "Auftrag drei." in str(llm.chat_calls[3]["messages"])

    # The resumed question and both automatic assignments are three
    # independent jobs even when submitted from the same task.
    spans = recording.get_finished_spans()
    runs = [s for s in spans if s.name == "inqtrix.run"]
    assert sum(s.attributes[semconv.INQTRIX_RUN_ID] == root for s in runs) == 2
    jobs = [root, first["followup_run_id"], second["followup_run_id"]]
    traces = [{s.context.trace_id for s in runs if s.attributes[semconv.INQTRIX_RUN_ID] == job}
              for job in jobs]
    assert all(len(ids) == 1 for ids in traces), traces
    assert len(set.union(*traces)) == 3
    submits = [s for s in spans if s.name == "inqtrix.followup.submit"]
    assert len(submits) == 2 and all(s.parent is None for s in submits)
    assert {s.context.trace_id for s in submits} == traces[1] | traces[2]


def test_research_child_and_resumed_followup_share_only_the_followup_trace(monkeypatch, recording):
    from inqtrix.observability.otel import operation_span
    from tests.agents.test_kernel_child_runs import (
        ScriptedToolLLM, _text_turn, _tool_turn, make_client, wait_status,
    )

    llm = ScriptedToolLLM([
        _text_turn("Erster Auftrag erledigt."),
        _tool_turn("call_research", "run_web_research", {"question": "Marktlage"}),
        _text_turn("Antwort mit Recherche."),
    ])
    with make_client(monkeypatch, llm) as http:
        with operation_span("request") as first:
            root = http.post("/v1/runs", json={
                "session_id": SESSION, "question": "Erster Auftrag.", "mode": "agent_kernel",
            }).json()["run_id"]
            wait_status(http, root, {"completed"})
            result = http.post(PATH, json=message(
                target_run_id=root, delivery="next_turn", text="Recherchiere die Marktlage.",
                options={"autonomy": "autonomous"},
            ))
        followup = result.json()["followup_run_id"]
        wait_status(http, followup, {"completed"})
        [child] = http.get(f"/v1/runs/{followup}/children").json()["data"]
        assert child["status"] == "completed"
        [submit] = [s for s in recording.get_finished_spans() if s.name == "inqtrix.followup.submit"]
        assert submit.context.trace_id != first.context.trace_id
        for job in (followup, child["run_id"]):
            assert http.container.run_store.trace_id(job) == format(submit.context.trace_id, "032x")


@pytest.mark.parametrize("change", ["autonomy", "tier", "model"])
def test_sweep_rechecks_choices_before_starting_a_saved_order(monkeypatch, change):
    from tests.agents.test_kernel_walking_skeleton import (
        ScriptedToolLLM, _answer_turn, make_kernel_client, wait_status,
    )

    llm = ScriptedToolLLM([_answer_turn()])
    with make_kernel_client(llm) as http:
        container = http.container
        rid = http.post("/v1/runs", json={
            "session_id": SESSION, "question": "Auftrag.", "mode": "agent_kernel",
        }).json()["run_id"]
        wait_status(http, rid, {"completed"})
        monkeypatch.setattr(container.agent_sessions_service, "_start_followups", None)
        body = message(target_run_id=rid, delivery="next_turn", options={"autonomy": "autonomous"})
        assert http.post(PATH, json=body).json()["hold_reason"] is None
        if change == "autonomy":
            monkeypatch.setattr(container.settings.agent_platform, "allow_autonomous", False)
        elif change == "tier":
            monkeypatch.setattr(container.resolver, "max_tier", "schnell")
        else:
            monkeypatch.setattr(container.settings.agent, "model", "different-model")
        from tests._process_loop import run_on_configured_loop
        run_on_configured_loop(container.run_service.start_followups())
        [saved] = http.get(PATH).json()["data"]
        assert saved["state"] == "pending" and saved["hold_reason"] == "settings_unavailable"
        assert len(llm.chat_calls) == 1
        assert len(http.get("/v1/runs").json()["data"]) == 1


@pytest.mark.asyncio
async def test_deleting_the_original_target_in_memory_detaches_the_pending_followup(memory):
    http, root = memory
    original = message(delivery="next_turn")
    assert (await http.post(PATH, json=original)).status_code == 200
    await http.runs.acomplete(root.run_id, {}, full_answer=True)
    await http.runs.adelete(root.run_id, requester_user_id=OWNER)
    row = (await http.post(PATH, json=original)).json()
    assert row["target_run_id"] is None and row["hold_reason"]
