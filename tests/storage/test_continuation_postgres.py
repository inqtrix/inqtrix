"""A run that dies between starting a child and parking continues on its redelivery (gated suite).

What the memory tier cannot show: a worker that dies after the run's batch submitted a child and before the run
parked leaves the run to the next delivery of its stream entry. That delivery runs the batch again on the stored
checkpoint, finds the child the first pass started (one child per origin key), parks while the child runs, and
completes once the child woke it. The batch counts its source once.

The worker is the real ``WorkerLoop`` on the real Postgres run store with its checkpointer; only the stream is a
stand-in, which hands out what the store dispatched and lets the test deliver an entry again, as a reclaim does after
a dead worker.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("langchain")

import httpx
from fastapi import FastAPI
from sqlalchemy import update

import inqtrix.runs.valkey_queue as valkey_queue
from inqtrix import aio
from inqtrix.harness.children import BoundChildren
from inqtrix.harness.contracts.results import RunResult
from inqtrix.knowledge.algorithm import knowledge_workflow
from tests._workflows import awaited_runner
from inqtrix.runs.valkey_queue import QueuedJob
from inqtrix.server.routes import create_router, register_routes
from inqtrix.settings import (
    AgentPlatformSettings,
    AgentSettings,
    QueueSettings,
    ServerSettings,
    Settings,
    StorageSettings,
)
from inqtrix.storage.migrate import run_migrations
from inqtrix.storage.runs_orm import runs
from inqtrix.worker.loop import WorkerLoop, job_lease_seconds
from tests.agents.test_kernel_child_runs import ScriptedToolLLM, _text_turn, _tool_turn

TEST_DATABASE_URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")

pytestmark = pytest.mark.postgres

BATCH_CALL = "call_batch"
TERMINAL = {"completed", "failed", "cancelled"}


@pytest.fixture(scope="session", autouse=True)
def schema_migrated():
    if TEST_DATABASE_URL:
        run_migrations(TEST_DATABASE_URL)
    yield


class _WorkerDied(BaseException):
    """The worker's process ends here: no handler of the run sees it, as none sees a killed process."""


class _Stream:
    """The dispatch stream as the store and the worker use it: it keeps what was dispatched, in order."""

    def __init__(self, **_: Any) -> None:
        self.dispatched: list[str] = []
        self.acked: list[str] = []

    async def enqueue(self, *, run_id: str, tenant_id: str, lane) -> None:
        self.dispatched.append(run_id)

    async def ack(self, message_id: str) -> None:
        self.acked.append(message_id)

    async def dead_letter(self, job: Any, *, reason: str) -> None:
        raise AssertionError(f"no entry of this scenario is dead-lettered ({reason})")

    async def heartbeat(self, message_ids: Any) -> None:
        return None

    async def aclose(self) -> None:
        return None


class _Knowledge:
    """A stand-in for the knowledge run mode: it answers each child with one cited passage."""

    def run(self, request: Any, *, runtime: Any, context: Any) -> RunResult:
        answer = f"Zu „{request.question}“: Punkt eins [K1]."
        reference = {
            "label": "K1", "url": "doc://doc_a#0", "title": "Richtlinie", "document_id": "doc_a", "chunk_index": 0,
            "excerpt": "Punkt eins.", "source_text": "Punkt eins.",
        }
        return RunResult(answer=answer, raw={
            "answer": answer,
            "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            "result_state": {
                "answer": answer, "round": 1, "report_references": [reference],
                "all_citations": [reference["url"]], "knowledge_retrieval": {"degradations": []},
            },
        })


def _container(monkeypatch: pytest.MonkeyPatch, stream: _Stream, reader=None) -> tuple[FastAPI, Any]:
    """The API's container on the Postgres store, dispatching to *stream* instead of Valkey."""
    monkeypatch.setattr(valkey_queue, "ValkeyRunQueue", lambda **_: stream)
    llm = reader or ScriptedToolLLM([
        _tool_turn(BATCH_CALL, "delegate_batch", {
            "assignments": [{"objective": "Welche Pflichten nennt die Richtlinie?", "mode": "knowledge"}],
        }),
        _text_turn("Antwort auf Basis des Unterauftrags."),
    ])
    settings = Settings(
        agent=AgentSettings(),
        server=ServerSettings(),
        storage=StorageSettings(backend="postgres", database_url=TEST_DATABASE_URL),
        queue=QueueSettings(backend="valkey", valkey_url="redis://127.0.0.1:1/0"),
    )
    settings.agent_platform = AgentPlatformSettings(INQTRIX_AGENT_KERNEL_ENABLED=True)
    app = FastAPI()
    router = create_router()
    container = register_routes(
        router,
        providers=SimpleNamespace(llm=llm, search=None),
        strategies=SimpleNamespace(),
        settings=settings,
        semaphore_factory=lambda: asyncio.Semaphore(4),
    )
    container.registry._items["knowledge"] = knowledge_workflow(awaited_runner(_Knowledge()))
    # The workers here claim through the API's store, which holds no lease: it holds the one a worker process gives
    # its own store.
    monkeypatch.setattr(container.run_store, "_lease_seconds", job_lease_seconds(heartbeat_seconds=15, claim_idle_seconds=90))
    app.include_router(router)
    return app, container


async def _lease_ran_out(container: Any, run_id: str) -> None:
    """A dead worker renews nothing: when the stream hands its entry on, its lease has run out."""
    async with container.database_engine.begin() as connection:
        await connection.execute(update(runs).where(runs.c.run_id == run_id).values(lease_until=0.0))


def _worker(container: Any, stream: _Stream) -> WorkerLoop:
    """One worker process: a fresh loop over the shared store, as a restarted worker has."""
    return WorkerLoop(
        store=container.run_store,
        queue=stream,
        resolver=container.resolver,
        registry=container.registry,
        runtime=container.runtime,
        concurrency=2,
        max_attempts=3,
        heartbeat_seconds=15,
        claim_idle_seconds=90,
        dependency_authorizer=container.run_service.dependency_authorizer,
        answer_publisher=container.run_service.answer_publisher,
    )


async def _deliver(worker: WorkerLoop, run_id: str, number: int, *, takeover: bool = False) -> Any:
    """Deliver one stream entry of *run_id* and wait for its segment; returns what ended it."""
    job = QueuedJob(message_id=f"{number}-0", run_id=run_id, tenant_id="default", delivery_count=2 if takeover else 1)
    await worker._start(job, takeover=takeover)
    active = worker._active.get(run_id)
    if active is None or active.segment is None:
        return None
    (ended,) = await asyncio.gather(active.segment, return_exceptions=True)
    return ended


@pytest.mark.parametrize(("analysis", "removed"), [(False, False), (True, False), (True, True)])
def test_a_run_that_died_after_starting_its_child_continues_on_the_redelivery(monkeypatch, analysis, removed) -> None:
    stream = _Stream()
    reader = None
    if analysis:
        from tests.agents.test_document_child import _Reader
        from tests.agents.test_document_analysis import DEADLINE, _body, _document, _service
        from tests.contract._app import metered_llm

        service = _service()
        document_id = _document(service, _body(12000, {500: DEADLINE}))
        monkeypatch.setattr("inqtrix.server.container.build_knowledge_context", lambda *a, **kw: service._knowledge)
        reader = _Reader([
            _tool_turn("read_one", "analyze_document", {
                "document_ids": [document_id], "objective": "Check the deadline.", "fields": ["Deadline"],
            }),
            _text_turn("Die Frist ist belegt [K1]."),
        ])
    app, container = _container(monkeypatch, stream, metered_llm(reader) if analysis else None)
    submitted = BoundChildren.submit

    async def submit_then_die(self: BoundChildren, request: Any) -> str:
        child_run_id = await submitted(self, request)
        # After the child exists and before the run parks: the stretch a dead worker leaves behind.
        raise _WorkerDied(child_run_id)

    async def scenario() -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        aio.configure_loop(loop, blocking_workers=8, provider_workers=8, legacy_segment_workers=16, watch=False)
        # As a serving process does: the saver binds this loop.
        await container.agent_checkpointer.aopen()
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://inqtrix.test") as api:
                accepted = await api.post("/v1/runs", json={
                    "question": "Was verlangt die Richtlinie?", "mode": "agent_kernel", "autonomy": "autonomous",
                    "agent_overrides": {"tier": "gruendlich"},
                })
                assert accepted.status_code == 202, accepted.text
                parent = accepted.json()["run_id"]

                with pytest.MonkeyPatch.context() as dying:
                    dying.setattr(BoundChildren, "submit", submit_then_die)
                    died = await _deliver(_worker(container, stream), parent, 1)
                assert isinstance(died, _WorkerDied), died

                # The stream hands the unacknowledged entry to the next worker once the dead worker's lease ran out;
                # it takes the run over.
                await _lease_ran_out(container, parent)
                worker = _worker(container, stream)
                await _deliver(worker, parent, 1, takeover=True)
                parked = (await api.get(f"/v1/runs/{parent}")).json()["status"]

                # Every other dispatch goes out in order: the child, then its parent's wake.
                number, delivered = 2, 1
                while (await api.get(f"/v1/runs/{parent}")).json()["status"] not in TERMINAL:
                    pending = [run_id for run_id in stream.dispatched[delivered:]]
                    assert pending, "the run waits for a dispatch nobody sent"
                    if removed and parent in pending:
                        await service.delete_document(document_id)
                    for run_id in pending:
                        await _deliver(worker, run_id, number)
                        number += 1
                    delivered += len(pending)
                return {
                    "parked": parked,
                    "summary": (await api.get(f"/v1/runs/{parent}")).json(),
                    "children": (await api.get(f"/v1/runs/{parent}/children")).json()["data"],
                }
        finally:
            await container.run_store.aclose()
            await container.database_engine.dispose()
            await container.agent_checkpointer.aclose()
            aio.close_loop(loop)

    outcome = asyncio.run(scenario())

    assert outcome["parked"] == "waiting_for_children"
    if removed:
        assert outcome["summary"]["status"] == "failed"
        assert outcome["summary"]["error"]["type"] == "authorization_revoked"
        assert len(reader.chat_calls) == reader.windows == 1
        assert [child["status"] for child in outcome["children"]] == ["completed"]
        return
    assert outcome["summary"]["status"] == "completed", outcome["summary"].get("error")
    # One child per origin key: the redelivery found the child the dead pass started.
    assert [child["origin_key"] for child in outcome["children"] if not child.get("work_profile")] == [
        "read_one" if analysis else f"{BATCH_CALL}:0"
    ]
    if analysis:
        [child] = outcome["children"]
        assert child["status"] == "completed" and reader.windows == 1
        [reply] = [row for row in reader.chat_calls[-1]["messages"] if row["role"] == "tool"]
        assert DEADLINE in reply["content"] and "[K1]" in reply["content"]
    # The batch reached the knowledge base once, however often it ran.
    assert outcome["summary"]["snapshot"]["execution"]["tool_use_counts"]["knowledge"] == 1
