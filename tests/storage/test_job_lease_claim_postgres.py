"""A worker's claim holds a lease in the job's row, judged by the database clock alone (gated suite).

For runs, indexing jobs and deletions alike: a worker's claim writes ``lease_until`` as the database clock plus its
lease. A running row whose lease still lives belongs to its holder, whichever delivery comes; one whose lease ran out
any delivery takes, once, with the next attempt. A row without a lease (claimed by a store that holds none, as the
API process's) only a redelivery takes, as before. Only the holder renews, only for the attempt it holds, and a row
another transaction holds is skipped, never waited for. The account erasure takes its deletions whatever lease they
hold and writes none. The reconcile finds a running row once its lease ran out longer than a grace ago, with the
attempt a takeover supersedes.
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

import pytest
from sqlalchemy import Float, delete, literal_column, select, text, update

from inqtrix.harness.contracts.binding import RunBindingNewer
from inqtrix.runs.deletion_postgres import PostgresDeletionOperationStore
from inqtrix.runs.indexing_postgres import PostgresIndexingJobStore
from inqtrix.runs.postgres_store import PostgresRunStore
from inqtrix.storage.db import build_engine, build_session_factory
from inqtrix.storage.deletions_orm import deletion_operations
from inqtrix.storage.indexing_orm import indexing_jobs
from inqtrix.storage.knowledge_orm import knowledge_collections
from inqtrix.storage.migrate import run_migrations
from inqtrix.storage.runs_orm import runs
from inqtrix.worker.loop import _RUNNING_RECONCILE_GRACE_SECONDS, job_lease_seconds
from tests._run_bodies import on_lane

TEST_DATABASE_URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")

pytestmark = pytest.mark.postgres

APP_ROLE = "inqtrix_app"
TENANT = "default"
LEASE = job_lease_seconds(heartbeat_seconds=15.0, claim_idle_seconds=90.0)
"""The lease a worker with the shipped heartbeat and reclaim threshold gives its claims."""
DATABASE_CLOCK = "date_part('epoch', now())"
"""Spelled here on its own: the test reads the database's clock, never the code's name for it."""


@pytest.fixture(scope="session", autouse=True)
def lease_schema_migrated():
    if TEST_DATABASE_URL:
        run_migrations(TEST_DATABASE_URL)
    yield


class _Dispatch:
    """A stream nobody reads: a submitted run stays queued for the claims of the test."""

    async def enqueue(self, **_: Any) -> None:
        return None


async def _admin(statement: Any, parameters: dict[str, Any] | None = None) -> Any:
    """Run one statement past the stores, as the admin, in a transaction of its own."""
    engine = build_engine(TEST_DATABASE_URL)
    try:
        async with build_session_factory(engine)() as session:
            async with session.begin():
                result = await session.execute(statement, parameters)
                return result.all() if result.returns_rows else None
    finally:
        await engine.dispose()


def _run_store(worker_id: str, lease_seconds: float | None) -> PostgresRunStore:
    return PostgresRunStore(
        engine=build_engine(TEST_DATABASE_URL),
        app_role=APP_ROLE,
        queue=None,
        dispatch_queue=_Dispatch(),
        recover_orphans=False,
        max_concurrent=1000,
        max_queue_size=1000,
        completed_ttl_seconds=10**9,
        incognito_ttl_seconds=10**9,
        worker_id=worker_id,
        lease_seconds=lease_seconds,
    )


def _indexing_store(worker_id: str, lease_seconds: float | None) -> PostgresIndexingJobStore:
    return PostgresIndexingJobStore(
        engine=build_engine(TEST_DATABASE_URL),
        app_role=APP_ROLE,
        queue=None,
        recover_orphans=False,
        max_concurrent=2,
        max_queue_size=10,
        completed_ttl_seconds=300,
        history_limit=2,
        worker_id=worker_id,
        lease_seconds=lease_seconds,
    )


def _deletion_store(worker_id: str, lease_seconds: float | None) -> PostgresDeletionOperationStore:
    return PostgresDeletionOperationStore(
        engine=build_engine(TEST_DATABASE_URL),
        app_role=APP_ROLE,
        queue=None,
        recover_orphans=False,
        max_concurrent=1,
        completed_ttl_seconds=3600,
        worker_id=worker_id,
        lease_seconds=lease_seconds,
    )


def _seed_run(store: PostgresRunStore, *, mode: str = "research", contract: int = 1) -> str:
    return store.submit(
        question="Wer hält den Lauf?",
        stack_name="default",
        work=on_lane(lambda _handle: None),
        mode=mode,
        workflow_contract=contract,
        request_payload={"question": "Wer hält den Lauf?", "body": {"mode": mode}},
    )["run_id"]


def _seed_indexing_job(store: PostgresIndexingJobStore) -> str:
    """A queued generation job of a collection nobody owns, which a claim may lock."""
    job_id = f"ix_lease_{uuid.uuid4().hex[:12]}"
    parameters = {"job": job_id, "collection": f"col-{job_id}", "now": time.time()}
    store._call(
        _admin(
            text(
                "INSERT INTO knowledge_collections (id, tenant_id, name, embedding_model, embedding_dim, created_at) "
                "VALUES (:collection, 'default', 'Fristen', 'text-embedding-3-large', 8, :now)"
            ),
            parameters,
        )
    )
    store._call(
        _admin(
            text(
                "INSERT INTO indexing_jobs (job_id, collection_id, generation_id, created_at) "
                "VALUES (:job, :collection, :job, :now)"
            ),
            parameters,
        )
    )
    return job_id


def _seed_deletion(store: PostgresDeletionOperationStore) -> str:
    operation_id = f"del_lease_{uuid.uuid4().hex[:12]}"
    store._call(
        _admin(
            text(
                "INSERT INTO deletion_operations (operation_id, target_kind, target_id, created_at, updated_at) "
                "VALUES (:operation, 'asset', :operation, :now, :now)"
            ),
            {"operation": operation_id, "now": time.time()},
        )
    )
    return operation_id


@dataclass(frozen=True)
class _Domain:
    table: Any
    key: Any
    build: Callable[[str, float | None], Any]
    seed: Callable[..., str]
    claim_extra: dict[str, Any] = field(default_factory=dict)


DOMAINS = {
    "runs": _Domain(runs, runs.c.run_id, _run_store, _seed_run, {"workflow_contracts": {"research": 1}}),
    "indexing": _Domain(indexing_jobs, indexing_jobs.c.job_id, _indexing_store, _seed_indexing_job),
    "deletion": _Domain(deletion_operations, deletion_operations.c.operation_id, _deletion_store, _seed_deletion),
}
EVERY_DOMAIN = pytest.mark.parametrize("domain", list(DOMAINS), indirect=True)


class _Lab:
    """One domain's stores and rows for one test; the fixture removes both afterwards."""

    def __init__(self, domain: _Domain) -> None:
        self.domain = domain
        self.stores: list[Any] = []
        self.seeded: list[str] = []

    def store(self, *, lease_seconds: float | None = LEASE) -> Any:
        """A store of a worker of its own; ``lease_seconds=None`` is a store that holds no lease, as the API's."""
        built = self.domain.build(f"pytest-lease-{uuid.uuid4().hex[:8]}", lease_seconds)
        self.stores.append(built)
        return built

    def seed(self, store: Any, **kwargs: Any) -> str:
        entity_id = self.domain.seed(store, **kwargs)
        self.seeded.append(entity_id)
        return entity_id

    def claim(self, store: Any, entity_id: str, *, allow_takeover: bool, **extra: Any) -> Any:
        return store.claim_for_execution(
            entity_id, TENANT, allow_takeover=allow_takeover, **{**self.domain.claim_extra, **extra}
        )

    def row(self, entity_id: str) -> dict[str, Any]:
        """The row's status, holder, attempt and lease, with the database clock of the read."""
        table = self.domain.table
        (row,) = self.stores[0]._call(
            _admin(
                select(
                    table.c.status,
                    table.c.claimed_by,
                    table.c.attempt,
                    table.c.lease_until,
                    literal_column(DATABASE_CLOCK).label("now"),
                ).where(self.domain.key == entity_id)
            )
        )
        return dict(row._mapping)

    def lease_left(self, entity_id: str) -> float | None:
        """How long the row's lease still lives, by the database clock; ``None`` without a lease."""
        row = self.row(entity_id)
        return None if row["lease_until"] is None else row["lease_until"] - row["now"]

    def set(self, entity_id: str, **values: Any) -> None:
        self.stores[0]._call(_admin(update(self.domain.table).where(self.domain.key == entity_id).values(**values)))

    def lease_for(self, entity_id: str, seconds: float) -> None:
        """Let the row's lease live *seconds* more from now on the database clock; a negative value: it ran out."""
        self.set(entity_id, lease_until=literal_column(DATABASE_CLOCK, type_=Float) + seconds)

    def remove(self) -> None:
        if not self.seeded:
            return
        self.stores[0]._call(_admin(delete(self.domain.table).where(self.domain.key.in_(self.seeded))))
        if self.domain.table is indexing_jobs:
            collections = [f"col-{job_id}" for job_id in self.seeded]
            self.stores[0]._call(_admin(delete(knowledge_collections).where(knowledge_collections.c.id.in_(collections))))


@pytest.fixture()
def domain(request) -> _Domain:
    return DOMAINS[request.param]


@pytest.fixture()
def lab(domain):
    built = _Lab(domain)
    yield built
    try:
        if built.stores:
            built.remove()
    finally:
        for store in built.stores:
            store.close()


def _expect_fresh_lease(lab: _Lab, entity_id: str) -> None:
    """Read after the claim, in a transaction of its own: the lease counts from the claim's clock, a moment earlier."""
    left = lab.lease_left(entity_id)
    assert left is not None and LEASE - 1.0 < left <= LEASE, left


@EVERY_DOMAIN
def test_worker_claim_sets_lease_from_the_database_clock(lab):
    """One heartbeat short of the reclaim threshold, counted from the clock of the database."""
    holder = lab.store()
    entity_id = lab.seed(holder)

    claimed = lab.claim(holder, entity_id, allow_takeover=False)

    assert claimed is not None and claimed.attempt == 1
    row = lab.row(entity_id)
    assert (row["status"], row["claimed_by"], row["attempt"]) == ("running", holder.worker_id, 1)
    assert LEASE == 75.0
    _expect_fresh_lease(lab, entity_id)
    # The clock the lease is compared with has the column's own type, not numeric.
    ((clock_type,),) = holder._call(_admin(text(f"SELECT pg_typeof({DATABASE_CLOCK})::text")))
    assert clock_type == "double precision"


@EVERY_DOMAIN
def test_fresh_delivery_takes_over_only_an_expired_lease(lab):
    holder, other = lab.store(), lab.store()
    entity_id = lab.seed(holder)
    assert lab.claim(holder, entity_id, allow_takeover=False) is not None

    assert lab.claim(other, entity_id, allow_takeover=False) is None
    assert lab.row(entity_id)["claimed_by"] == holder.worker_id

    lab.lease_for(entity_id, -1.0)
    taken = lab.claim(other, entity_id, allow_takeover=False)

    assert taken is not None and taken.attempt == 2
    row = lab.row(entity_id)
    assert (row["status"], row["claimed_by"], row["attempt"]) == ("running", other.worker_id, 2)
    _expect_fresh_lease(lab, entity_id)


@EVERY_DOMAIN
def test_redelivery_does_not_take_a_living_lease(lab):
    """The stream may redeliver while the holder lives (it lost the stream, or the reconcile sent the job too)."""
    holder, other = lab.store(), lab.store()
    entity_id = lab.seed(holder)
    assert lab.claim(holder, entity_id, allow_takeover=False) is not None

    assert lab.claim(other, entity_id, allow_takeover=True) is None

    row = lab.row(entity_id)
    assert (row["status"], row["claimed_by"], row["attempt"]) == ("running", holder.worker_id, 1)


@EVERY_DOMAIN
def test_redelivery_still_takes_a_row_without_lease(lab):
    api, worker = lab.store(lease_seconds=None), lab.store()
    entity_id = lab.seed(api)
    assert lab.claim(api, entity_id, allow_takeover=False) is not None
    assert lab.lease_left(entity_id) is None

    taken = lab.claim(worker, entity_id, allow_takeover=True)

    assert taken is not None and taken.attempt == 2
    assert lab.row(entity_id)["claimed_by"] == worker.worker_id
    _expect_fresh_lease(lab, entity_id)


@EVERY_DOMAIN
def test_two_fresh_deliveries_against_one_expired_lease_take_over_once(lab):
    holder, first, second = lab.store(), lab.store(), lab.store()
    entity_id = lab.seed(holder)
    assert lab.claim(holder, entity_id, allow_takeover=False) is not None
    lab.lease_for(entity_id, -1.0)

    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda store: lab.claim(store, entity_id, allow_takeover=False), (first, second)))

    assert sorted(claim is not None for claim in claims) == [False, True]
    row = lab.row(entity_id)
    assert row["attempt"] == 2
    assert row["claimed_by"] in {first.worker_id, second.worker_id}


@EVERY_DOMAIN
def test_claim_of_a_store_without_lease_writes_none_and_is_never_taken_by_expiry(lab):
    api, worker = lab.store(lease_seconds=None), lab.store()
    entity_id = lab.seed(api)
    # A lease an earlier claim left behind, long run out: the next claim writes its own, here none.
    lab.lease_for(entity_id, -600.0)

    assert lab.claim(api, entity_id, allow_takeover=False) is not None

    assert lab.lease_left(entity_id) is None
    assert lab.claim(worker, entity_id, allow_takeover=False) is None
    assert lab.row(entity_id)["claimed_by"] == api.worker_id


@EVERY_DOMAIN
def test_lease_ignores_the_worker_clock(lab, monkeypatch):
    """A worker whose clock runs an hour ahead neither shortens a lease nor writes a longer one."""
    holder, other = lab.store(), lab.store()
    entity_id = lab.seed(holder)
    process_clock = time.time

    with monkeypatch.context() as shifted:
        shifted.setattr(time, "time", lambda: process_clock() + 3600.0)
        assert lab.claim(holder, entity_id, allow_takeover=False) is not None
        assert lab.claim(other, entity_id, allow_takeover=False) is None

    assert lab.row(entity_id)["claimed_by"] == holder.worker_id
    _expect_fresh_lease(lab, entity_id)


@EVERY_DOMAIN
def test_renewal_extends_only_own_rows_of_the_current_attempt(lab):
    worker, other = lab.store(), lab.store()
    own, taken, newer = lab.seed(worker), lab.seed(worker), lab.seed(worker)
    for entity_id in (own, taken, newer):
        assert lab.claim(worker, entity_id, allow_takeover=False) is not None
        lab.lease_for(entity_id, 10.0)
    # Another worker took one over; this worker's account erasure claimed another anew, under the same worker id.
    lab.set(taken, claimed_by=other.worker_id, attempt=2)
    lab.set(newer, attempt=2)

    renewed = worker._call(worker.arenew_leases(TENANT, {own: 1, taken: 1, newer: 1}))

    assert renewed == {own}
    _expect_fresh_lease(lab, own)
    for entity_id in (taken, newer):
        assert lab.lease_left(entity_id) < 10.0


async def _renew_while_held(lab: _Lab, store: Any, held: str, attempts: dict[str, int]) -> set[str]:
    """Renew while another transaction holds *held*'s row, as a claim on its lineage would."""
    locked, release = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        engine = build_engine(TEST_DATABASE_URL)
        try:
            async with build_session_factory(engine)() as holder:
                async with holder.begin():
                    await holder.execute(select(lab.domain.key).where(lab.domain.key == held).with_for_update())
                    locked.set()
                    await release.wait()
        finally:
            await engine.dispose()

    # The holder is a task of its own, as another claim would be: this task holds no connection while it renews.
    holding = asyncio.create_task(hold())
    try:
        await asyncio.wait_for(locked.wait(), timeout=10.0)
        return await asyncio.wait_for(store.arenew_leases(TENANT, attempts), timeout=5.0)
    finally:
        release.set()
        await holding


def _two_held_rows(lab: _Lab) -> tuple[Any, str, str]:
    worker = lab.store()
    held, free = lab.seed(worker), lab.seed(worker)
    for entity_id in (held, free):
        assert lab.claim(worker, entity_id, allow_takeover=False) is not None
        lab.lease_for(entity_id, 10.0)
    return worker, held, free


@EVERY_DOMAIN
def test_renewal_skips_a_locked_row_without_waiting(lab):
    worker, held, free = _two_held_rows(lab)

    renewed = worker._call(_renew_while_held(lab, worker, held, {held: 1, free: 1}))

    assert renewed == {free}
    _expect_fresh_lease(lab, free)
    assert lab.lease_left(held) < 10.0


@EVERY_DOMAIN
def test_a_skipped_row_is_renewed_on_the_next_beat(lab):
    worker, held, free = _two_held_rows(lab)
    assert worker._call(_renew_while_held(lab, worker, held, {held: 1, free: 1})) == {free}

    renewed = worker._call(worker.arenew_leases(TENANT, {held: 1, free: 1}))

    assert renewed == {held, free}
    _expect_fresh_lease(lab, held)


@EVERY_DOMAIN
def test_expired_running_feed_waits_the_grace(lab):
    """While the stream still holds a dead holder's entry, its reclaim has the first turn: the reconcile names a
    running row only once its lease ran out longer than the grace ago, by the database clock, with the attempt a
    takeover supersedes. A lease a restore brought back ran out long ago; a row without a lease never runs out, and a
    queued row is the other feed's."""
    worker, api = lab.store(), lab.store(lease_seconds=None)
    within, past, restored, waiting = (lab.seed(worker) for _ in range(4))
    unleased = lab.seed(api)
    for entity_id in (within, past, restored):
        assert lab.claim(worker, entity_id, allow_takeover=False) is not None
    assert lab.claim(api, unleased, allow_takeover=False) is not None
    lab.lease_for(within, -60.0)
    lab.lease_for(past, -130.0)
    lab.set(past, attempt=3)
    lab.lease_for(restored, -86_400.0)

    feed = worker._call(worker.astale_running(grace_seconds=_RUNNING_RECONCILE_GRACE_SECONDS))

    assert _RUNNING_RECONCILE_GRACE_SECONDS == 120.0
    assert sorted(entry for entry in feed if entry[0] in lab.seeded) == sorted(
        [(past, TENANT, 3), (restored, TENANT, 1)]
    )


@pytest.mark.parametrize("domain", ["runs"], indirect=True)
def test_cancel_branch_respects_a_living_lease(lab):
    """A stop a user asked for is the holder's to carry out while its lease lives; a claim ends the run only after."""
    holder, other = lab.store(), lab.store()
    run_id = lab.seed(holder)
    assert lab.claim(holder, run_id, allow_takeover=False) is not None
    lab.set(run_id, cancel_requested=True)

    for takeover in (False, True):
        assert lab.claim(other, run_id, allow_takeover=takeover) is None
    assert lab.row(run_id)["status"] == "running"

    lab.lease_for(run_id, -1.0)
    assert lab.claim(other, run_id, allow_takeover=False) is None

    assert lab.row(run_id)["status"] == "cancelled"


@pytest.mark.parametrize("domain", ["runs"], indirect=True)
def test_binding_end_respects_a_living_lease(lab):
    """A worker carrying contract 2 would end a run bound to 1 and stop its claims for one bound to 3, but not while
    their holder's lease lives."""
    holder, judge = lab.store(), lab.store()
    older = lab.seed(holder, mode="agent_kernel", contract=1)
    newer = lab.seed(holder, mode="agent_kernel", contract=3)
    assert lab.claim(holder, older, allow_takeover=False, workflow_contracts={"agent_kernel": 1}) is not None
    assert lab.claim(holder, newer, allow_takeover=False, workflow_contracts={"agent_kernel": 3}) is not None

    for run_id in (older, newer):
        for takeover in (False, True):
            assert lab.claim(judge, run_id, allow_takeover=takeover, workflow_contracts={"agent_kernel": 2}) is None
        assert (lab.row(run_id)["status"], lab.row(run_id)["claimed_by"]) == ("running", holder.worker_id)

    lab.lease_for(older, -1.0)
    lab.lease_for(newer, -1.0)
    assert lab.claim(judge, older, allow_takeover=False, workflow_contracts={"agent_kernel": 2}) is None
    assert lab.row(older)["status"] == "cancelled"
    with pytest.raises(RunBindingNewer):
        lab.claim(judge, newer, allow_takeover=False, workflow_contracts={"agent_kernel": 2})
    assert lab.row(newer)["claimed_by"] == holder.worker_id


@pytest.mark.parametrize("domain", ["deletion"], indirect=True)
def test_forced_takeover_writes_no_lease_and_stays_unconditional(lab):
    """The account erasure runs its deletions inline and renews nothing: it takes them whatever lease they hold."""
    holder, erasure, worker = lab.store(), lab.store(), lab.store()
    queued, held = lab.seed(holder), lab.seed(holder)
    assert lab.claim(holder, held, allow_takeover=False) is not None

    for operation_id in (queued, held):
        assert lab.claim(erasure, operation_id, allow_takeover=True, force_takeover=True) is not None
        assert lab.row(operation_id)["claimed_by"] == erasure.worker_id
        assert lab.lease_left(operation_id) is None
    assert lab.row(held)["attempt"] == 2
    # No lease runs out under the erasure's claim: a fresh delivery never takes it.
    assert lab.claim(worker, held, allow_takeover=False) is None
