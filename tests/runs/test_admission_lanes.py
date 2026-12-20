"""A parked conversation can resume without crowding out other people."""

import asyncio
import threading
import uuid

import pytest

from inqtrix.auth.principal import Principal, UserContext
from inqtrix.runs.memory_store import RunStore
from inqtrix.runs.records import RunPerUserLimit
from inqtrix.settings import ServerSettings


def check_resume_at_capacity(store, actor, other):
    waiting, resumed, finished = threading.Event(), threading.Event(), threading.Event()
    release = threading.Event()
    calls = []
    owner = UserContext(principal=Principal(user_id=actor, kind="oidc_session"))

    async def conversation(handle):
        calls.append(handle.run_id)
        if len(calls) == 1:
            await handle.wait("waiting_for_input")
            waiting.set()
            return
        await handle.complete({"answer": "done"})
        resumed.set()

    async def busy(handle):
        while not release.is_set():
            await asyncio.sleep(0.01)
        await handle.complete({"answer": "done"})

    async def independent(handle):
        await handle.complete({"answer": "done"})
        finished.set()

    def submit(author, work):
        return store.submit(
            mode="research", workflow_contract=1, question="question", stack_name="default",
            kind="agent", work=work, created_by_user_id=author, created_by_tenant_id="default",
            request_payload={"question": "question"},
        )["run_id"]

    try:
        parked = submit(actor, conversation)
        assert waiting.wait(3)
        roots = [submit(actor, busy) for _ in range(8)]
        assert all(store.get(rid, visible_to=owner)["status"] == "running" for rid in roots)
        store.resume_run(parked, actor_user_id=actor)
        submit(other, independent)
        assert finished.wait(3)
        queued = store.get(parked, visible_to=owner)
        assert not resumed.is_set() and queued["status"] == "queued"
        assert queued["timing"]["queued_since"] > queued["started_at"]
        with pytest.raises(RunPerUserLimit):
            submit(actor, busy)
        release.set()
        assert resumed.wait(5)
        assert calls == [parked, parked]
    finally:
        release.set()


def test_a_stored_answer_waits_without_holding_a_worker_slot():
    store = RunStore(max_concurrent=10, max_queue_size=20, max_concurrent_per_user=8, completed_ttl_seconds=30, event_buffer_size=50)
    check_resume_at_capacity(store, uuid.uuid4(), uuid.uuid4())


def test_the_default_allows_eight_independent_roots():
    assert ServerSettings().run_max_concurrent_per_user == 8


def test_local_priority_and_configurable_weights_apply_before_dispatch():
    from inqtrix.harness.contracts.budget import BudgetLimits, RootBudget

    settings = ServerSettings(RUN_MAX_CONCURRENT=1, RUN_QUEUE_MAX_SIZE=20, RUN_LANE_WEIGHTS=[1, 2, 1])
    store = RunStore.from_settings(settings)
    started, release, completed = threading.Event(), threading.Event(), threading.Event()
    order = []

    async def hold(handle):
        started.set()
        while not release.is_set():
            await asyncio.sleep(0.01)
        await handle.complete({"answer": "done"})

    def submit(tier, work):
        return store.submit(
            mode="research", workflow_contract=1, question="question", stack_name="default", work=work,
            root_budget=RootBudget(tier=tier, limits=BudgetLimits()),
        )["run_id"]

    def task(name):
        async def run(handle):
            order.append(name)
            await handle.complete({"answer": "done"})
            if len(order) == 5:
                completed.set()
        return run

    try:
        submit("tief", hold)
        assert started.wait(2)
        for tier in ("tief", "gruendlich", "schnell", "schnell", "gruendlich"):
            submit(tier, task(tier))
    finally:
        release.set()
    assert completed.wait(5)
    assert order == ["schnell", "gruendlich", "gruendlich", "tief", "schnell"]
