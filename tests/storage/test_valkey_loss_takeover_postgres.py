"""A job whose holder died after the broker lost everything is taken over through its lease (gated suite).

The broker keeps nothing on disk: after a restart it is empty, and with its streams and groups the entries are gone
through which the stream's reclaim hands a dead holder's jobs on. The lease in the job's row still runs out; a living
worker's reconcile resends the job, and a fresh delivery takes it over, once. A real Postgres and a real Valkey;
times are shortened: the lease lives a second, the grace half of one.
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from typing import Any

import pytest

# The worker builds its queue, and with it the client package, before its loop
# runs. This test builds its queues on a running loop, so the package comes in
# with this module, as the worker has it by the time its loop starts.
import valkey.asyncio  # noqa: F401
from sqlalchemy import delete, select

from inqtrix.runs.postgres_store import PostgresRunStore
from inqtrix.runs.valkey_queue import ValkeyRunQueue
from inqtrix.storage.db import build_engine, build_session_factory
from inqtrix.storage.migrate import run_migrations
from inqtrix.storage.runs_orm import runs
from inqtrix.worker import loop as worker_loop
from inqtrix.worker.loop import BaseWorkerLoop, job_lease_seconds
from tests._run_bodies import on_lane

TEST_DATABASE_URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")

pytestmark = pytest.mark.postgres

TENANT = "default"
CONTRACTS = {"research": 1}
HEARTBEAT = 0.2
CLAIM_IDLE = 1.2
LEASE = job_lease_seconds(heartbeat_seconds=HEARTBEAT, claim_idle_seconds=CLAIM_IDLE)
GRACE = 0.5


@pytest.fixture(scope="module", autouse=True)
def takeover_schema_migrated():
    if TEST_DATABASE_URL:
        run_migrations(TEST_DATABASE_URL)
    yield


def _queue(stream: str, consumer: str) -> ValkeyRunQueue:
    return ValkeyRunQueue(url=os.environ["INQTRIX_TEST_VALKEY_URL"], consumer=consumer, stream=stream)


class _Dispatch:
    """A dispatch nobody reads: the test sends the stream's messages itself."""

    async def enqueue(self, **_: Any) -> None:
        return None


def _run_store(worker_id: str) -> PostgresRunStore:
    return PostgresRunStore(
        engine=build_engine(TEST_DATABASE_URL),
        app_role="inqtrix_app",
        queue=None,
        dispatch_queue=_Dispatch(),
        recover_orphans=False,
        max_concurrent=1000,
        max_queue_size=1000,
        completed_ttl_seconds=10**9,
        incognito_ttl_seconds=10**9,
        worker_id=worker_id,
        lease_seconds=LEASE,
    )


async def _admin(statement: Any) -> Any:
    """Run one statement past the stores, as the admin, in a transaction of its own."""
    engine = build_engine(TEST_DATABASE_URL)
    try:
        async with build_session_factory(engine)() as session:
            async with session.begin():
                result = await session.execute(statement)
                return result.all() if result.returns_rows else None
    finally:
        await engine.dispose()


async def _rows(run_ids: set[str]) -> dict[str, tuple[str, str, int, float | None]]:
    found = await _admin(
        select(runs.c.run_id, runs.c.status, runs.c.claimed_by, runs.c.attempt, runs.c.lease_until).where(
            runs.c.run_id.in_(sorted(run_ids))
        )
    )
    return {row.run_id: (row.status, row.claimed_by, row.attempt, row.lease_until) for row in found}


class _OwnRows:
    """The run store, with both feeds of the reconcile narrowed to this test's runs: the database holds others too."""

    def __init__(self, store: PostgresRunStore, own: set[str]) -> None:
        self._store = store
        self._own = own

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)

    async def aqueued_dispatches(self, *, older_than_seconds: float) -> list[tuple[str, str]]:
        found = await self._store.aqueued_dispatches(older_than_seconds=older_than_seconds)
        return [entry for entry in found if entry[0] in self._own]

    async def astale_running(self, *, grace_seconds: float) -> list[tuple[str, str, int]]:
        found = await self._store.astale_running(grace_seconds=grace_seconds)
        return [entry for entry in found if entry[0] in self._own]


class _HoldingLoop(BaseWorkerLoop):
    """A run worker whose segments hold their run until the loop stops; it notes each claim that took a run."""

    _renews_leases = True

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.taken: list[tuple[str, int]] = []

    def _entity_id(self, job: Any) -> str:
        return job.run_id

    async def _aclaim(self, entity_id: str, tenant_id: str, *, allow_takeover: bool) -> Any:
        claimed = await self._store.aclaim_for_execution(
            entity_id, tenant_id, allow_takeover=allow_takeover, workflow_contracts=CONTRACTS
        )
        if claimed is not None:
            self.taken.append((entity_id, claimed.attempt))
        return claimed

    async def _execute_segment(self, job: Any, claimed: Any, cancel_event: Any) -> bool:
        await self._stop.wait()
        return False

    async def _stale_dispatch(self, *, older_than_seconds: float) -> list[tuple[str, str]]:
        return await self._store.aqueued_dispatches(older_than_seconds=older_than_seconds)

    async def _cancel_requested(self, watched: dict[str, str]) -> set[str]:
        return set()

    async def _enqueue_dispatch(self, entity_id: str, tenant_id: str, lane=None) -> None:
        await self._queue.enqueue(run_id=entity_id, tenant_id=tenant_id, **({"lane": lane} if lane else {}))


async def _lose_the_broker_and_the_holder(
    stream: str, holder: PostgresRunStore, own: set[str]
) -> tuple[dict[str, tuple], dict[str, tuple]]:
    """Two runs the holder claimed, each with its stream entry; then the broker restarts empty and the holder dies.

    Returns the rows right after, and after longer than a lease and its grace without any worker.
    """
    queue = _queue(stream, holder.worker_id)
    try:
        for _ in range(2):
            submitted = await holder.asubmit(
                question="Wer hält den Lauf?",
                stack_name="default",
                work=on_lane(lambda _handle: None),
                mode="research",
                workflow_contract=1,
                request_payload={"question": "Wer hält den Lauf?", "body": {"mode": "research"}},
            )
            own.add(submitted["run_id"])
        await queue.ensure_group()
        for run_id in sorted(own):
            await queue.enqueue(run_id=run_id, tenant_id=TENANT)
        assert len(await queue.claim_new(block_ms=100, count=len(own))) == len(own)
        for run_id in sorted(own):
            claimed = await holder.aclaim_for_execution(
                run_id, TENANT, allow_takeover=False, workflow_contracts=CONTRACTS
            )
            assert claimed is not None
        # The broker restarts empty; nothing renews the holder's leases any more.
        await queue._client.delete(stream)
    finally:
        await queue.aclose()
    held = await _rows(own)
    await asyncio.sleep(LEASE + GRACE + 0.5)
    return held, await _rows(own)


async def _one_worker(stream: str, successor: PostgresRunStore, own: set[str]) -> list[tuple[str, int]]:
    """A worker that runs until it took every run, and a few beats more; what its claims took."""
    queue = _queue(stream, successor.worker_id)
    loop = _HoldingLoop(
        store=_OwnRows(successor, own),
        queue=queue,
        concurrency=len(own) + 1,
        max_attempts=3,
        heartbeat_seconds=HEARTBEAT,
        claim_idle_seconds=CLAIM_IDLE,
    )
    claiming = asyncio.create_task(loop.run_forever())
    try:
        deadline = time.monotonic() + 20.0
        while len(loop.taken) < len(own) and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        # Several reconciles and renewals more: still once each.
        await asyncio.sleep(10 * HEARTBEAT)
    finally:
        loop.request_stop()
        try:
            await asyncio.wait_for(claiming, timeout=10)
            await loop.drain(timeout=5)
        finally:
            # Heartbeat, renewal and cancel poll end with the loop, also when it failed.
            loop._terminated.set()
            await asyncio.wait_for(asyncio.gather(*loop._watchers, return_exceptions=True), timeout=5)
            await queue.aclose()
    return loop.taken


@pytest.mark.valkey
def test_holder_lost_after_valkey_loss_is_taken_over_through_its_lease(monkeypatch):
    """No worker, then one worker: while none runs, the rows stay as the dead holder left them, nothing renews and
    nothing takes them. A worker that starts creates the lost group, rests, and once the leases ran out longer than
    the grace ago, its reconcile resends each run and takes each over exactly once, with the next attempt; its own
    renewals then keep the leases alive."""
    monkeypatch.setattr(worker_loop, "_RUNNING_RECONCILE_GRACE_SECONDS", GRACE)
    monkeypatch.setattr(worker_loop, "_RECONCILE_SECONDS", HEARTBEAT)
    monkeypatch.setattr(worker_loop, "_CLAIM_BLOCK_MS", 100)
    stream = f"inqtrix:test:{uuid.uuid4().hex}"
    holder = _run_store(f"worker-holder-{uuid.uuid4().hex[:8]}")
    successor = _run_store(f"worker-b-{uuid.uuid4().hex[:8]}")
    own: set[str] = set()
    try:
        held, waited = holder._call(_lose_the_broker_and_the_holder(stream, holder, own))
        taken = successor._call(_one_worker(stream, successor, own))
        after = holder._call(_rows(own))
    finally:
        try:
            if own:
                holder._call(_admin(delete(runs).where(runs.c.run_id.in_(sorted(own)))))
        finally:
            holder.close()
            successor.close()

    assert waited == held
    assert {row[:3] for row in held.values()} == {("running", holder.worker_id, 1)}
    assert sorted(taken) == [(run_id, 2) for run_id in sorted(own)]
    assert {row[:3] for row in after.values()} == {("running", successor.worker_id, 2)}
