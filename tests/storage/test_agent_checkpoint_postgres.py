"""Agent runs against the durable backend (gated suite).

Proves what the memory tier cannot: the PostgresSaver checkpoint roundtrip
across a park and its resume, driven through the real control service, and
the loud failure of a run whose checkpoint was wiped while it waited, after
which the same assignment starts cleanly as a new run.
"""

from __future__ import annotations

import asyncio
import os
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("langchain")

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from inqtrix import aio
from inqtrix.server.routes import create_router, register_routes
from inqtrix.settings import (
    AgentPlatformSettings,
    AgentSettings,
    ServerSettings,
    Settings,
    StorageSettings,
)
from inqtrix.storage.db import build_engine, build_session_factory
from inqtrix.storage.migrate import run_migrations
from tests.agents.test_kernel_read_tools_policy import (
    RecordingSearch,
    ScriptedToolLLM,
    _pending_tool_approval,
    _text_turn,
    _tool_turn,
)

TEST_DATABASE_URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")

pytestmark = pytest.mark.postgres

QUESTION = "Was ist neu beim EU AI Act?"


@pytest.fixture(scope="session", autouse=True)
def schema_migrated():
    if TEST_DATABASE_URL:
        run_migrations(TEST_DATABASE_URL)
    yield


async def _wipe(tables: list[str]) -> None:
    engine = build_engine(TEST_DATABASE_URL)
    try:
        factory = build_session_factory(engine)
        async with factory() as session:
            async with session.begin():
                for table in tables:
                    await session.execute(text(f'DELETE FROM "{table}"'))
    finally:
        await engine.dispose()


async def _checkpoint_rows(run_id: str) -> int:
    engine = build_engine(TEST_DATABASE_URL)
    try:
        factory = build_session_factory(engine)
        async with factory() as session:
            return (
                await session.execute(
                    text("SELECT count(*) FROM checkpoints WHERE thread_id = :tid"),
                    {"tid": run_id},
                )
            ).scalar_one()
    finally:
        await engine.dispose()


def _client(turns: list[Any]) -> TestClient:
    asyncio.run(_wipe(["run_events", "runs", "agent_sessions", "agent_session_groups"]))

    @asynccontextmanager
    async def on_a_process_loop(_app: FastAPI):
        loop = asyncio.get_running_loop()
        aio.configure_loop(
            loop, blocking_workers=8, provider_workers=8, legacy_segment_workers=16, watch=False
        )
        # As a serving process does: the saver binds this loop.
        await container.agent_checkpointer.aopen()
        try:
            yield
        finally:
            await container.run_store.aclose()
            await container.database_engine.dispose()
            # The checkpointer owns a pool on its own driver that no engine
            # disposal reaches; left open, it holds a session later tests see.
            await container.agent_checkpointer.aclose()
            aio.close_loop(loop)

    app = FastAPI(lifespan=on_a_process_loop)
    router = create_router()
    settings = Settings(
        agent=AgentSettings(),
        server=ServerSettings(),
        storage=StorageSettings(backend="postgres", database_url=TEST_DATABASE_URL),
    )
    settings.agent_platform = AgentPlatformSettings(INQTRIX_AGENT_KERNEL_ENABLED=True)
    llm = ScriptedToolLLM(turns)
    container = register_routes(
        router,
        providers=SimpleNamespace(llm=llm, search=RecordingSearch()),
        strategies=SimpleNamespace(),
        settings=settings,
        semaphore_factory=lambda: asyncio.Semaphore(2),
    )
    app.include_router(router)
    client = TestClient(app)
    client.container = container  # type: ignore[attr-defined]
    return client


def _wait(client: TestClient, run_id: str, statuses: set[str], timeout: float = 20.0) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        summary = client.get(f"/v1/runs/{run_id}").json()
        if summary["status"] in statuses:
            return summary
        time.sleep(0.05)
    pytest.fail(f"run {run_id} never reached {statuses}")


def _submit(client: TestClient, autonomy: str) -> str:
    response = client.post(
        "/v1/runs", json={"question": QUESTION, "mode": "agent_kernel", "autonomy": autonomy}
    )
    assert response.status_code == 202, response.text
    return response.json()["run_id"]


def test_park_resume_checkpoint_roundtrip_on_postgres():
    """Park at a gated search, resume from the stored checkpoint after the
    approval, and leave no thread behind once the run completed."""
    client = _client([
        _tool_turn("call_search", "web_instant", {"query": "EU AI Act Neuigkeiten"}),
        _text_turn("Antwort aus der Suche."),
    ])
    with client:
        run_id = _submit(client, "balanced")
        _wait(client, run_id, {"waiting_for_approval"})
        assert asyncio.run(_checkpoint_rows(run_id)) > 0

        approval = _pending_tool_approval(client, run_id)
        decided = client.post(
            f"/v1/runs/{run_id}/approvals/{approval['approval_id']}",
            json={"decision": "approve"},
        )
        assert decided.status_code == 200, decided.text
        _wait(client, run_id, {"completed"})

    assert asyncio.run(_checkpoint_rows(run_id)) == 0


def test_checkpoint_wipe_fails_loudly_and_stays_restartable():
    client = _client([
        _tool_turn("call_search", "web_instant", {"query": "EU AI Act Neuigkeiten"}),
        _text_turn("Antwort ohne Suche."),
    ])
    with client:
        run_id = _submit(client, "balanced")
        _wait(client, run_id, {"waiting_for_approval"})

        # An operator wipes the library-owned checkpoint tables while the run waits.
        asyncio.run(_wipe(["checkpoint_writes", "checkpoint_blobs", "checkpoints"]))

        approval = _pending_tool_approval(client, run_id)
        client.post(
            f"/v1/runs/{run_id}/approvals/{approval['approval_id']}",
            json={"decision": "approve"},
        )
        summary = _wait(client, run_id, {"failed"})
        assert "checkpoint for this agent run was lost" in summary["error"]["message"]

        fresh = _submit(client, "autonomous")
        _wait(client, fresh, {"completed"})


def test_an_approval_cannot_resume_a_thread_with_unordered_checkpoint_ids(monkeypatch):
    from langgraph.checkpoint.base import id as clock

    client = _client([
        _tool_turn("call_search", "web_instant", {"query": "EU AI Act"}),
        _text_turn("Never reached."),
    ])
    with client:
        run_id = _submit(client, "balanced")
        _wait(client, run_id, {"waiting_for_approval"})
        rows = asyncio.run(_checkpoint_rows(run_id))
        assert rows > 0
        approval = _pending_tool_approval(client, run_id)
        calls = len(client.container.providers.llm.chat_calls)
        monkeypatch.setattr(clock, "uuid6", lambda: SimpleNamespace(time=0))
        response = client.post(
            f"/v1/runs/{run_id}/approvals/{approval['approval_id']}", json={"decision": "approve"},
        )
        assert response.status_code == 200
        summary = _wait(client, run_id, {"failed", "completed"})
        assert summary["status"] == "failed"
        assert summary["error"]["type"] == "checkpoint_order_unsafe"
        assert not client.container.providers.search.queries
        assert len(client.container.providers.llm.chat_calls) == calls
    assert asyncio.run(_checkpoint_rows(run_id)) == rows


def test_a_pending_hint_survives_approval_and_reaches_the_first_resumed_model_call():
    import uuid

    client = _client([
        _tool_turn("call_search", "web_instant", {"query": "EU AI Act"}),
        _text_turn("Antwort."),
    ])
    sid = f"as_{uuid.uuid4().hex}"
    path = f"/v1/agent-sessions/{sid}/inputs"
    with client:
        response = client.post("/v1/runs", json={
            "session_id": sid, "question": QUESTION, "mode": "agent_kernel", "autonomy": "balanced",
        })
        rid = response.json()["run_id"]
        _wait(client, rid, {"waiting_for_approval"})
        approval = _pending_tool_approval(client, rid)
        text = "Bitte die Fristen getrennt ausweisen."
        accepted = client.post(path, json={
            "target_run_id": rid, "delivery": "next_step", "text": text, "client_key": str(uuid.uuid4()),
        })
        assert accepted.json()["state"] == "pending"
        assert not client.container.providers.search.queries
        assert _pending_tool_approval(client, rid)["approval_id"] == approval["approval_id"]
        decided = client.post(f"/v1/runs/{rid}/approvals/{approval['approval_id']}", json={"decision": "approve"})
        assert decided.status_code == 200
        final = _wait(client, rid, {"completed", "failed"})
        assert final["status"] == "completed", final
        assert client.get(path).json()["data"][0]["state"] == "consumed"
        calls = client.container.providers.llm.chat_calls
        assert len(calls) == 2 and text not in str(calls[0])
        assert sum(str(m["content"]).count(text) for m in calls[1]["messages"]) == 1
        roles = [m["role"] for m in calls[1]["messages"]]
        assert roles[-1] == "user" and "tool" in roles[:-1]


@pytest.mark.parametrize("reason", ["preparation", "read", "stop"])
def test_a_failed_or_stopped_resume_keeps_the_checkpoint_while_a_hint_is_unsettled(monkeypatch, reason):
    import uuid

    from inqtrix.harness.contracts.errors import AgentCancelled
    from inqtrix.harness.runtime.segment import KernelSegmentRunner

    client = _client([
        _tool_turn("call_search", "web_instant", {"query": "EU AI Act"}),
        _text_turn("Never reached."),
    ])
    sid = f"as_{uuid.uuid4().hex}"
    path = f"/v1/agent-sessions/{sid}/inputs"
    with client:
        response = client.post("/v1/runs", json={
            "session_id": sid, "question": QUESTION, "mode": "agent_kernel", "autonomy": "balanced",
        })
        rid = response.json()["run_id"]
        _wait(client, rid, {"waiting_for_approval"})
        approval = _pending_tool_approval(client, rid)
        rows = asyncio.run(_checkpoint_rows(rid))
        assert rows > 0
        accepted = client.post(path, json={
            "target_run_id": rid, "delivery": "next_step", "text": "Add dates.", "client_key": str(uuid.uuid4()),
        })
        assert accepted.json()["state"] == "pending"

        async def interrupted(self, request):
            inbox = request.context.inbox
            await inbox.restore()
            hint, = await inbox.claim_next_step()
            if reason == "read":
                raise OSError("fixed checkpoint unavailable")
            await inbox.reconcile(frozenset(), frozenset({hint.message_id}))
            raise AgentCancelled("Stopped before checkpoint confirmation.")

        if reason == "preparation":
            from inqtrix.agents.kernel.algorithm import KernelAgentAlgorithm

            async def fail_before_restore(self, deps, context):
                raise OSError("preparation unavailable")

            monkeypatch.setattr(KernelAgentAlgorithm, "_resolve_memory", fail_before_restore)
        else:
            monkeypatch.setattr(KernelSegmentRunner, "__call__", interrupted)
        response = client.post(f"/v1/runs/{rid}/approvals/{approval['approval_id']}", json={"decision": "approve"})
        assert response.status_code == 200
        final = _wait(client, rid, {"failed", "cancelled"})
        assert final["status"] == ("cancelled" if reason == "stop" else "failed")
        expected = "pending" if reason == "preparation" else "claimed"
        assert client.get(path).json()["data"][0]["state"] == expected
    assert asyncio.run(_checkpoint_rows(rid)) == rows


def test_followup_bound_in_postgres_survives_approval_without_duplicate_delivery():
    import uuid

    http = _client([
        _text_turn("Erster Auftrag erledigt."),
        _tool_turn("call_search", "web_instant", {"query": "EU AI Act"}),
        _text_turn("Recherche erledigt."),
    ])
    sid = f"as_{uuid.uuid4().hex}"
    path = f"/v1/agent-sessions/{sid}/inputs"
    with http:
        first = http.post("/v1/runs", json={
            "session_id": sid, "question": QUESTION, "mode": "agent_kernel",
        }).json()["run_id"]
        _wait(http, first, {"completed"})
        body = {"target_run_id": first, "delivery": "next_turn", "client_key": str(uuid.uuid4()),
                "text": "Welche Fristen gelten jetzt?", "options": {"autonomy": "balanced"}}
        result = http.post(path, json=body)
        assert result.status_code == 200 and result.json()["followup_run_id"], result.text
        rid = result.json()["followup_run_id"]
        _wait(http, rid, {"waiting_for_approval"})
        [receipt] = http.get(path).json()["data"]
        assert receipt["state"] == "consumed"
        assert http.post(path, json=body).json() == receipt
        approval = _pending_tool_approval(http, rid)
        approved = http.post(f"/v1/runs/{rid}/approvals/{approval['approval_id']}", json={"decision": "approve"})
        assert approved.status_code == 200
        assert _wait(http, rid, {"completed", "failed"})["status"] == "completed"
        assert http.post(path, json=body).json() == receipt
        assert len(http.get("/v1/runs").json()["data"]) == 2
        calls = http.container.providers.llm.chat_calls
        assert len(calls) == 3
        assert [str(call["messages"]).count(body["text"]) for call in calls] == [0, 1, 1]
