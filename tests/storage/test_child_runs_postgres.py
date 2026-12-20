"""On Postgres, two calls that race with one origin key start one child through the host's port.

The port reads the parent's children first and submits only where it finds none, so two calls
that race both find none. The run store keeps the promise under the parent's lock: the second
submission finds the first child. ``test_origin_key_submit_or_find_is_atomic_postgres`` in
``tests/storage/test_runs_postgres.py`` proves the store alone; this test proves that the port
hands the store what it needs to keep it.
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from types import SimpleNamespace
from typing import Any

from inqtrix.harness.contracts.budget import BudgetLimits, RootBudget

import pytest
from sqlalchemy import text

from inqtrix import aio
from inqtrix.harness.contracts.ports import RunAttemptFenced
from inqtrix.harness.contracts.context import PolicySnapshot
from inqtrix.harness.contracts.workflows import ChildRequest
from inqtrix.runs.postgres_store import PostgresRunStore
from inqtrix.services.child_runs import ServiceChildRunPort
from inqtrix.services.run_service import RunService
from inqtrix.settings import AgentSettings
from inqtrix.storage.db import build_engine
from inqtrix.storage.migrate import run_migrations
from tests._run_bodies import on_lane

pytestmark = pytest.mark.postgres
URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")


@pytest.fixture(scope="module", autouse=True)
def schema_migrated():
    # Outside the test's event loop: run_migrations drives its own.
    if URL:
        run_migrations(URL)
    yield


@pytest.fixture()
def store():
    store = PostgresRunStore(
        engine=build_engine(URL),
        app_role="inqtrix_app",
        queue=None,
        max_concurrent=2,
        max_queue_size=10,
        completed_ttl_seconds=300,
        worker_id="pytest-child-runs",
    )
    yield store
    store.close()


class _Registry:
    def workflow(self, mode: str) -> Any:
        from inqtrix.research.web_research import research_workflow

        return research_workflow()


class _Resolver:
    def resolve(self, payload: dict[str, Any], *, child: bool = False) -> Any:
        assert child
        return SimpleNamespace(
            mode=payload["mode"],
            stack_name="",
            agent_overrides=dict(payload["agent_overrides"]),
            knowledge_filters={},
            agent_settings=AgentSettings(),
        )


def test_two_racing_calls_with_one_origin_key_start_one_child(store, monkeypatch) -> None:
    release = threading.Event()

    def root_work(handle) -> None:
        release.wait(timeout=10)
        if handle.cancel_event.is_set():
            handle.cancel("client_requested_cancel")
        else:
            handle.complete({"answer": "done"})

    root = store.submit(
        mode="research",
        workflow_contract=1,
        question="root",
        stack_name="default",
        work=on_lane(root_work),
        kind="agent",
        root_budget=RootBudget(tier="tief", limits=BudgetLimits()),
        request_payload={"body": {"mode": "workspace_agent"}},
    )
    # Both calls read the parent's children before either submits: the race the store decides.
    # Only the two racing reads wait; the store's own sync reads take the same name.
    listed = store.achildren
    both_listed = asyncio.Barrier(2)
    racing = [2]
    found_at_race: list[int] = []

    async def list_then_wait(run_id: str, **kwargs: Any) -> list[dict[str, Any]]:
        rows = await listed(run_id, **kwargs)
        if racing[0]:
            racing[0] -= 1
            found_at_race.append(len(rows))
            await asyncio.wait_for(both_listed.wait(), timeout=30)
        return rows

    monkeypatch.setattr(store, "achildren", list_then_wait)
    port = ServiceChildRunPort(
        run_service=RunService(registry=_Registry(), runtime=SimpleNamespace(), run_store=store),
        resolver=_Resolver(),
        principal=None,
        visible_to=None,
        model_overrides={},
        knowledge_scope_explicit=False,
        knowledge_scope=None,
        answer_language_code="",
    )
    request = ChildRequest(
        origin_key="call_race",
        workflow_id="research",
        question="Aktuelle Urteile?",
        workflow_input={"report_profile": "standard"},
    )
    parent = SimpleNamespace(
        run_id=root["run_id"],
        session_id=None,
        stack_name="",
        pins=SimpleNamespace(workspace_id=None, knowledge_collection_ids=None),
        policy=PolicySnapshot(autonomy="autonomous", source_access={"web": "available", "knowledge": "available"}),
    )

    async def race() -> list[str]:
        return list(await asyncio.gather(port.submit_once(parent, request), port.submit_once(parent, request)))

    try:
        first, second = aio.call_from_thread(race())        # Neither call found a child before submitting: the store decided the race.
        assert found_at_race == [0, 0]
        assert first == second
        assert [row["run_id"] for row in store.children(root["run_id"])] == [first]
    finally:
        store.cancel(root["run_id"])
        release.set()
        deadline = time.monotonic() + 10
        while store.get(root["run_id"])["status"] != "cancelled" and time.monotonic() < deadline:
            time.sleep(0.05)


def test_a_child_is_created_only_by_the_attempt_that_owns_its_parent(store) -> None:
    release = threading.Event()

    def root_work(handle) -> None:
        release.wait(timeout=10)
        handle.complete({"answer": "done"})

    root = store.submit(
        mode="research",
        workflow_contract=1,
        question="root",
        stack_name="default",
        work=on_lane(root_work),
        kind="agent",
        root_budget=RootBudget(tier="tief", limits=BudgetLimits()),
        request_payload={"body": {"mode": "workspace_agent"}},
    )
    run_id = root["run_id"]
    deadline = time.monotonic() + 10
    while store.get(run_id)["status"] != "running" and time.monotonic() < deadline:
        time.sleep(0.05)

    async def owning_attempt() -> int:
        async with store._session("default") as session:
            return int(await session.scalar(text("SELECT attempt FROM runs WHERE run_id = :run_id"), {"run_id": run_id}))

    attempt = aio.call_from_thread(owning_attempt())
    parent = SimpleNamespace(
        run_id=run_id,
        session_id=None,
        stack_name="",
        pins=SimpleNamespace(workspace_id=None, knowledge_collection_ids=None),
        policy=PolicySnapshot(autonomy="autonomous", source_access={"web": "available", "knowledge": "available"}),
    )

    def port(fence_attempt: int) -> ServiceChildRunPort:
        return ServiceChildRunPort(
            run_service=RunService(registry=_Registry(), runtime=SimpleNamespace(), run_store=store),
            resolver=_Resolver(),
            principal=None,
            visible_to=None,
            model_overrides={},
            knowledge_scope_explicit=False,
            knowledge_scope=None,
            answer_language_code="",
            fence_attempt=fence_attempt,
        )

    def request(key: str) -> ChildRequest:
        return ChildRequest(
            origin_key=key, workflow_id="research", question="Q", workflow_input={"report_profile": "standard"}
        )

    try:
        with pytest.raises(RunAttemptFenced):
            aio.call_from_thread(port(attempt + 1).submit_once(parent, request("call_late")))
        assert store.children(run_id) == []

        child = aio.call_from_thread(port(attempt).submit_once(parent, request("call_owner")))
        assert [row["run_id"] for row in store.children(run_id)] == [child]
    finally:
        store.cancel(run_id)
        release.set()
        deadline = time.monotonic() + 10
        while store.get(run_id)["status"] != "cancelled" and time.monotonic() < deadline:
            time.sleep(0.05)
