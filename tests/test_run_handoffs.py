"""Committed run hand-offs: exactly once under parallel draining, at once from the dispatcher's own claim.

Run cancellation uses one canonical root-to-leaf lock order, so no lock
inversion needs a deadlock retry; this module pins the concurrent dispatch
contract. Without a queue, a claim of the dispatcher can end a child and wake
its parent; the same dispatch starts the parent.
"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from queue import SimpleQueue
from typing import Any

import pytest

from inqtrix.runs.durable_store import _LocalJob
from inqtrix.runs.postgres_store import ClaimedRun, PostgresRunStore
from inqtrix.storage.db import build_engine

_HANG_SECONDS = 5.0


def _make_store() -> PostgresRunStore:
    """Build the attributes used by the committed hand-off drain."""
    store = object.__new__(PostgresRunStore)
    store._lock = threading.RLock()
    store._local = {}
    store._swept_waiting = SimpleQueue()
    store._parents_to_wake = SimpleQueue()
    store._cascades = SimpleQueue()
    return store


@pytest.mark.asyncio
async def test_a_rolled_back_cascade_never_reaches_local_work() -> None:
    from sqlalchemy.ext.asyncio import AsyncSession

    store = _make_store()
    cancelled = ("parent", "cancelled", ("child",))
    async with AsyncSession() as session:
        await session.begin()
        store._register_post_commit_handoffs(session, cascades=[cancelled])
        await session.rollback()
    assert store._cascades.empty()

    async with AsyncSession() as session, session.begin():
        store._register_post_commit_handoffs(session, cascades=[cancelled])
        assert store._cascades.empty()
    assert store._cascades.get_nowait() == cancelled
    assert store._cascades.empty()


def test_parallel_parent_wake_drains_each_committed_handoff_once() -> None:
    """Concurrent terminal callers cannot consume the same wake twice."""
    store = _make_store()
    calls: list[str] = []
    calls_lock = threading.Lock()

    class DispatchQueue:
        async def enqueue(self, *, run_id: str, tenant_id: str, lane) -> None:
            assert tenant_id == "default"
            with calls_lock:
                calls.append(run_id)

    store._dispatch_queue = DispatchQueue()
    expected = [f"parent-{index}" for index in range(200)]
    for run_id in expected:
        store._parents_to_wake.put(run_id)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _index: asyncio.run(store._dispatch_woken_parents()), range(8)))

    assert sorted(calls) == sorted(expected)


@pytest.mark.asyncio
async def test_a_parent_woken_by_its_childs_claim_starts_in_the_same_dispatch(monkeypatch) -> None:
    """Without a queue the dispatcher's own claim can end a child (a pending cancel, lost authority) and wake its
    parent: the parent starts in that dispatch, not with the process's next write or sweep."""
    store = PostgresRunStore(
        engine=build_engine("postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none", null_pool=True),
        app_role="",
        queue=None,
        recover_orphans=False,
        max_concurrent=1,
        max_queue_size=1,
        completed_ttl_seconds=60,
        worker_id="test",
    )
    claims: list[str] = []
    started: list[str] = []

    async def claim(run_id: str, tenant_id: str, **_options: Any) -> ClaimedRun | None:
        claims.append(run_id)
        if run_id == "child":
            # As the claim records it once it ended the parent's last open child.
            store._parents_to_wake.put("parent")
            return None
        return ClaimedRun(run_id=run_id, tenant_id=tenant_id, attempt=2, request_payload={})

    async def body(handle: Any) -> None:
        started.append(handle.run_id)

    async def completed(run_id: str) -> None:
        del run_id

    monkeypatch.setattr(store, "_claim_db", claim)
    monkeypatch.setattr(store, "_auto_complete_db", completed)
    store._local["parent"] = _LocalJob(work=body, parked=True)
    store._local["child"] = _LocalJob(work=body)
    store._pending.append("child")
    try:
        # Bounded: a dispatcher that waits on itself fails here instead of hanging the suite.
        await asyncio.wait_for(store._kick_dispatch(), _HANG_SECONDS)
    finally:
        await store.aclose()

    assert claims == ["child", "parent"]
    assert started == ["parent"]
