"""Postgres tests for the indexing store's lost-execution guarantee (gated).

An indexing row stuck in ``running``/``cancelling`` without an executing
thread blocks its whole collection: reindex submissions conflict, the
active-collection checks veto asset deletion, and ``cancelling`` has no
API exit at all. These tests pin the fence of the recovery step that frees
the collection, the eager restart sweep, and the paused-rows guard; no read
runs the fence or any cleanup, and a failing recovery step costs the sweep
none of its retention.
"""

from __future__ import annotations

import os
import asyncio
import time
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import insert, select, text

from inqtrix.runs import durable_store
from inqtrix.runs.indexing_postgres import PostgresIndexingJobStore
from inqtrix.runs.indexing_records import IndexingJobNotFound
from inqtrix.storage.db import build_engine, build_session_factory
from inqtrix.storage.indexing_orm import indexing_job_events, indexing_jobs
from inqtrix.storage.migrate import run_migrations

TEST_DATABASE_URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")

pytestmark = pytest.mark.postgres

APP_ROLE = "inqtrix_app"
COLLECTION_ID = "col-lost"
OWN_COLLECTION_ID = "col-lost-own"


@pytest.fixture(scope="session", autouse=True)
def indexing_lost_schema_migrated():
    if TEST_DATABASE_URL:
        run_migrations(TEST_DATABASE_URL)
    yield


@pytest_asyncio.fixture(autouse=True)
async def clean_database():
    engine = build_engine(TEST_DATABASE_URL)
    try:
        factory = build_session_factory(engine)
        async with factory() as session:
            async with session.begin():
                bypasses = (
                    await session.execute(
                        text(
                            "SELECT rolsuper OR rolbypassrls FROM pg_roles "
                            "WHERE rolname = current_user"
                        )
                    )
                ).scalar_one()
                if not bypasses:
                    pytest.fail(
                        "INQTRIX_TEST_DATABASE_URL must connect as "
                        "superuser/BYPASSRLS."
                    )
                await session.execute(text("DELETE FROM indexing_job_events"))
                await session.execute(text("DELETE FROM indexing_jobs"))
                await session.execute(
                    text(
                        "INSERT INTO knowledge_collections "
                        "(id, tenant_id, name, embedding_model, "
                        "embedding_dim, created_at) VALUES "
                        "(:id, 'default', 'Lost fixture', "
                        "'text-embedding-3-large', 8, :created_at) "
                        "ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": COLLECTION_ID, "created_at": time.time()},
                )
    finally:
        await engine.dispose()
    yield


@pytest.fixture()
def zero_grace(monkeypatch):
    monkeypatch.setattr(durable_store, "_EXECUTION_LOST_GRACE_SECONDS", 0.0)


def _build_store() -> PostgresIndexingJobStore:
    return PostgresIndexingJobStore(
        engine=build_engine(TEST_DATABASE_URL),
        app_role=APP_ROLE,
        queue=None,
        max_concurrent=2,
        max_queue_size=10,
        completed_ttl_seconds=300,
        history_limit=5,
        worker_id="pytest-index-lost",
    )


@pytest_asyncio.fixture()
async def store():
    store = _build_store()
    await store.astart()
    yield store
    await store.aclose()


async def _seed_collection(collection_id: str) -> None:
    engine = build_engine(TEST_DATABASE_URL)
    try:
        factory = build_session_factory(engine)
        async with factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        "INSERT INTO knowledge_collections "
                        "(id, tenant_id, name, embedding_model, "
                        "embedding_dim, created_at) VALUES "
                        "(:id, 'default', 'Lost fixture', "
                        "'text-embedding-3-large', 8, :created_at) "
                        "ON CONFLICT (id) DO NOTHING"
                    ),
                    {"id": collection_id, "created_at": time.time()},
                )
    finally:
        await engine.dispose()


async def _seed_job(
    job_id: str,
    *,
    status: str,
    age_seconds: float,
    cancel_requested: bool = False,
    collection_id: str = COLLECTION_ID,
    finished_age: float | None = None,
) -> None:
    engine = build_engine(TEST_DATABASE_URL)
    try:
        factory = build_session_factory(engine)
        async with factory() as session:
            async with session.begin():
                now = time.time()
                await session.execute(
                    insert(indexing_jobs).values(
                        job_id=job_id,
                        tenant_id="default",
                        collection_id=collection_id,
                        collection_name="Lost fixture",
                        embedding_model="text-embedding-3-large",
                        generation_id=f"gen_{job_id}",
                        status=status,
                        cancel_requested=cancel_requested,
                        created_at=now - age_seconds,
                        started_at=now - age_seconds,
                        finished_at=None if finished_age is None else now - finished_age,
                    )
                )
    finally:
        await engine.dispose()


async def _job_row(job_id: str):
    engine = build_engine(TEST_DATABASE_URL)
    try:
        factory = build_session_factory(engine)
        async with factory() as session:
            return (
                (
                    await session.execute(
                        select(
                            indexing_jobs.c.status,
                            indexing_jobs.c.error,
                            indexing_jobs.c.cancel_requested,
                            indexing_jobs.c.created_at,
                        ).where(indexing_jobs.c.job_id == job_id)
                    )
                )
                .mappings()
                .one()
            )
    finally:
        await engine.dispose()


async def _failed_event_count(job_id: str) -> int:
    engine = build_engine(TEST_DATABASE_URL)
    try:
        factory = build_session_factory(engine)
        async with factory() as session:
            rows = (
                await session.execute(
                    select(indexing_job_events.c.sequence).where(
                        indexing_job_events.c.job_id == job_id,
                        indexing_job_events.c.type == "inqtrix.index.failed",
                    )
                )
            ).all()
            return len(rows)
    finally:
        await engine.dispose()


async def wait_for_status(store, job_id, statuses, timeout=10.0):
    """Wait for *statuses* while the recovery step runs as on its clock; a read alone recovers nothing."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await store.arecover()
        summary = await store.aget(job_id)
        if summary["status"] in statuses:
            return summary
        store._last_execution_lost_check = None
        await asyncio.sleep(0.05)
    pytest.fail(f"job {job_id} never reached {statuses}")


@pytest.mark.asyncio
async def test_lost_cancelling_job_frees_the_collection(store, zero_grace):
    job_id = f"job_lost_{uuid.uuid4().hex}"
    await _seed_job(
        job_id, status="cancelling", age_seconds=300, cancel_requested=True
    )
    store._last_execution_lost_check = None
    await store.arecover()
    assert await store.ahas_active_job(COLLECTION_ID) is False
    row = await _job_row(job_id)
    assert row["status"] == "failed"
    assert row["error"]["type"] == "execution_lost"
    assert row["cancel_requested"] is True, (
        "the user's cancel intent must stay on the record"
    )
    assert await _failed_event_count(job_id) == 1

    def _work(handle):
        handle.begin(1)
        handle.progress(completed_documents=1, current_document_title="doc")
        handle.complete()

    summary = await store.asubmit(
        collection_id=COLLECTION_ID,
        collection_name="Lost fixture",
        embedding_model="text-embedding-3-large",
        work=_work,
    )
    await wait_for_status(store, summary["job_id"], {"completed"})


@pytest.mark.asyncio
async def test_the_restart_sweep_runs_when_the_process_starts_serving():
    job_id = f"job_boot_{uuid.uuid4().hex}"
    await _seed_job(job_id, status="running", age_seconds=10)
    store = _build_store()
    try:
        await store.astart()
        assert store._sweep_orphans is False
        row = await _job_row(job_id)
        assert row["status"] == "failed"
        assert row["error"]["type"] == "server_restarted"
        assert await store.ahas_active_job(COLLECTION_ID) is False
    finally:
        await store.aclose()


@pytest.mark.asyncio
async def test_paused_rows_are_never_fence_candidates(store, zero_grace):
    job_id = f"job_paused_{uuid.uuid4().hex}"
    await _seed_job(job_id, status="paused_dependency", age_seconds=3600)
    store._last_execution_lost_check = None
    await store.arecover()
    row = await _job_row(job_id)
    assert row["status"] == "paused_dependency"


@pytest.mark.asyncio
async def test_reads_leave_cleanup_to_the_sweep_and_a_lost_job_ends_in_it(store, zero_grace):
    """No read deletes an expired job or ends a lost one; the recovery step and the sweep, each on its clock, do."""
    expired = f"job_expired_{uuid.uuid4().hex}"
    lost = f"job_lost_{uuid.uuid4().hex}"
    await _seed_job(expired, status="completed", age_seconds=900, finished_age=400)
    await _seed_job(lost, status="cancelling", age_seconds=300, cancel_requested=True)
    store._last_execution_lost_check = None

    assert (await store.aget(expired))["status"] == "completed"
    assert {expired, lost} <= {job["job_id"] for job in await store.alist(collection_id=COLLECTION_ID)}
    assert await store.ahas_active_job(COLLECTION_ID) is True
    assert (await _job_row(lost))["status"] == "cancelling"

    await store.arecover()
    await store.asweep()

    assert (await _job_row(lost))["status"] == "failed"
    assert await store.ahas_active_job(COLLECTION_ID) is False
    with pytest.raises(IndexingJobNotFound):
        await store.aget(expired)


@pytest.mark.asyncio
async def test_a_failing_recovery_step_costs_the_sweep_none_of_its_retention(store, monkeypatch):
    """The recovery step keeps a clock of its own: when it fails, the sweep still removes what expired."""
    expired = f"job_expired_{uuid.uuid4().hex}"
    await _seed_job(expired, status="completed", age_seconds=900, finished_age=400)

    async def fails() -> None:
        raise RuntimeError("synthetic recovery failure")

    monkeypatch.setattr(store, "_recover", fails)

    await store.asweep()

    with pytest.raises(IndexingJobNotFound):
        await store.aget(expired)


@pytest.mark.asyncio
async def test_the_restart_sweep_never_ends_a_job_this_process_created():
    """Only jobs created before the store was built belong to the earlier
    process, however late the sweep runs: a first pass that failed is tried
    again later, when this process has jobs of its own."""
    earlier = f"job_earlier_{uuid.uuid4().hex}"
    own = f"job_own_{uuid.uuid4().hex}"
    # One active job per collection: this process's own job indexes another one.
    await _seed_collection(OWN_COLLECTION_ID)
    await _seed_job(earlier, status="running", age_seconds=30)
    store = _build_store()
    try:
        await _seed_job(own, status="queued", age_seconds=0, collection_id=OWN_COLLECTION_ID)

        await store.astart()

        assert (await _job_row(earlier))["status"] == "failed"
        assert (await _job_row(own))["status"] == "queued"
    finally:
        await store.aclose()


@pytest.mark.asyncio
async def test_a_job_created_while_the_clock_lags_the_store_still_counts_as_its_own():
    """The stamp of a new job never lies before the store's construction,
    whatever the wall clock does."""
    store = _build_store()
    try:
        await store.astart()
        # Equivalent to a wall clock that jumped back after the build.
        store._own_rows_since = time.time() + 30

        def _work(handle):
            handle.begin(1)
            handle.complete()

        summary = await store.asubmit(
            collection_id=COLLECTION_ID,
            collection_name="Lost fixture",
            embedding_model="text-embedding-3-large",
            work=_work,
        )

        assert (await _job_row(summary["job_id"]))["created_at"] >= store._own_rows_since
    finally:
        await store.aclose()

