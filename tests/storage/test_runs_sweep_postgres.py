"""The run store's sweep: no read cleans up, the sweep deletes batch by batch, recovery keeps its own clock.

A read neither deletes nor ends a run; the periodic sweep does, within its interval. An incognito run
past its window is hidden from every read before the sweep removes it, so its window stays hard. The
sweep takes each lineage root with ``FOR UPDATE SKIP LOCKED``: a root another transaction holds, as a
second sweep would, is skipped and never waited for. A checkpoint thread is deleted while no row lock is
held, by the sweep and by a user's delete alike. A run no process executes ends on the recovery clock
without a reader or a stream, a failed restart sweep is retried on that clock, never by a read, and a
failing recovery step costs the sweep none of its retention.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any

import pytest
from sqlalchemy import insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError

from inqtrix.exceptions import RunNotFound
from inqtrix.periodic_sweep import PeriodicSweep
from inqtrix.runs import durable_store
from inqtrix.runs.postgres_store import PostgresRunStore
from inqtrix.storage.db import build_engine, build_session_factory
from inqtrix.storage.runs_orm import runs
from tests._run_bodies import on_lane
from tests.storage.test_runs_postgres import (  # noqa: F401  (fixtures)
    APP_ROLE,
    TEST_DATABASE_URL,
    engine,
    runs_schema_migrated,
    submit_noop,
    wait_for_status,
)

pytestmark = pytest.mark.postgres


@pytest.fixture()
def store(engine):  # noqa: F811
    store = PostgresRunStore(
        engine=build_engine(TEST_DATABASE_URL),
        app_role=APP_ROLE,
        queue=None,
        max_concurrent=2,
        max_queue_size=10,
        completed_ttl_seconds=300,
        worker_id="pytest-sweep",
    )
    yield store
    store.close()


def _own_store(worker_id: str) -> PostgresRunStore:
    return PostgresRunStore(
        engine=build_engine(TEST_DATABASE_URL),
        app_role=APP_ROLE,
        queue=None,
        max_concurrent=2,
        max_queue_size=10,
        completed_ttl_seconds=300,
        worker_id=worker_id,
    )


async def _admin(statement: Any) -> Any:
    """Run one statement past the store, as the admin, in a transaction of its own."""
    admin_engine = build_engine(TEST_DATABASE_URL)
    try:
        async with build_session_factory(admin_engine)() as session:
            async with session.begin():
                result = await session.execute(statement)
                return result.all() if statement.is_select else None
    finally:
        await admin_engine.dispose()


async def _remaining(*run_ids: str) -> set[str]:
    return {row.run_id for row in await _admin(select(runs.c.run_id).where(runs.c.run_id.in_(run_ids)))}


async def _status(run_id: str) -> str | None:
    rows = await _admin(select(runs.c.status).where(runs.c.run_id == run_id))
    return rows[0].status if rows else None


async def _set_columns(run_id: str, **values: Any) -> None:
    await _admin(runs.update().where(runs.c.run_id == run_id).values(**values))


async def _copy_as_child(parent_id: str, **values: Any) -> str:
    """A terminal child row under *parent_id*, copied from the parent with *values* on top."""
    child_id = f"run_{uuid.uuid4().hex}"
    parent = dict((await _admin(select(runs).where(runs.c.run_id == parent_id)))[0]._mapping)
    parent.update(run_id=child_id, parent_run_id=parent_id, root_run_id=parent_id, kind="agent_child", **values)
    await _admin(pg_insert(runs).values(**parent))
    return child_id


async def _row_lock_free(run_id: str) -> bool:
    """Whether a third transaction could lock the run's row at once."""
    probe_engine = build_engine(TEST_DATABASE_URL)
    try:
        async with build_session_factory(probe_engine)() as session:
            async with session.begin():
                await session.execute(
                    select(runs.c.run_id).where(runs.c.run_id == run_id).with_for_update(nowait=True)
                )
        return True
    except DBAPIError:
        return False
    finally:
        await probe_engine.dispose()


def _expired_completed(store: PostgresRunStore) -> str:
    run_id = submit_noop(store)["run_id"]
    wait_for_status(store, run_id, {"completed"})
    store._call(_set_columns(run_id, finished_at=time.time() - 400))
    return run_id


def test_a_read_leaves_an_expired_run_standing_and_the_next_sweep_removes_it(store):
    run_id = _expired_completed(store)

    assert store.get(run_id)["status"] == "completed"
    assert run_id in {item["run_id"] for item in store.list()}
    assert store.result(run_id)["answer"] == "fertig"
    assert store._call(_remaining(run_id)) == {run_id}

    store.sweep()

    assert store._call(_remaining(run_id)) == set()
    with pytest.raises(RunNotFound):
        store.get(run_id)


def test_a_failing_recovery_step_costs_the_sweep_none_of_its_retention(store, monkeypatch):
    """The recovery step keeps a clock of its own: when it fails, the sweep still removes what expired."""
    run_id = _expired_completed(store)

    async def fails() -> None:
        raise RuntimeError("synthetic recovery failure")

    monkeypatch.setattr(store, "_recover", fails)

    store.sweep()

    assert store._call(_remaining(run_id)) == set()


def test_an_expired_incognito_run_is_hidden_from_every_read_before_the_sweep(store):
    incognito = store.submit(
        workflow_contract=1,
        question="Eine Frage, die niemand behalten soll?",
        stack_name="default",
        work=on_lane(lambda handle: handle.complete({"answer": "fertig"})),
        mode="knowledge",
        request_payload={"question": "x", "body": {"mode": "knowledge", "incognito": True}},
    )["run_id"]
    parent = submit_noop(store)["run_id"]
    wait_for_status(store, incognito, {"completed"})
    wait_for_status(store, parent, {"completed"})
    expired = time.time() - 1000
    store._call(_set_columns(incognito, finished_at=expired))
    child = store._call(_copy_as_child(parent, incognito=True, finished_at=expired))

    for read in (
        lambda: store.get(incognito),
        lambda: store.result(incognito),
        lambda: store.subscribe(incognito, stream=False),
    ):
        with pytest.raises(RunNotFound):
            read()
    listed = {item["run_id"] for item in store.list()}
    paged = {item["run_id"] for item in store.list_page(limit=50)[0]}
    assert parent in listed and parent in paged
    assert {incognito, child}.isdisjoint(listed | paged)
    assert [item["run_id"] for item in store.children(parent)] == []
    # Hidden, not deleted: no read removes a row.
    assert store._call(_remaining(incognito, child, parent)) == {incognito, child, parent}

    store.sweep()

    assert store._call(_remaining(incognito, child, parent)) == {parent}


def test_a_sweep_skips_a_root_another_transaction_holds_and_never_waits_for_it(store):
    """The holder takes the root as a second sweep would; this sweep goes on without it."""
    held, free = _expired_completed(store), _expired_completed(store)

    async def sweep_while_held() -> set[str]:
        # The holder is a task of its own, as a second sweep would be: this task holds no connection while it sweeps.
        locked, release = asyncio.Event(), asyncio.Event()

        async def hold() -> None:
            holder_engine = build_engine(TEST_DATABASE_URL)
            try:
                async with build_session_factory(holder_engine)() as holder:
                    async with holder.begin():
                        await holder.execute(select(runs.c.run_id).where(runs.c.run_id == held).with_for_update())
                        locked.set()
                        await release.wait()
            finally:
                await holder_engine.dispose()

        holder_task = asyncio.create_task(hold())
        try:
            await asyncio.wait_for(locked.wait(), timeout=10.0)
            await asyncio.wait_for(store.asweep(), timeout=10.0)
            return await _remaining(held, free)
        finally:
            release.set()
            await holder_task

    assert store._call(sweep_while_held()) == {held}

    store.sweep()

    assert store._call(_remaining(held, free)) == set()


@pytest.mark.parametrize("deletion", ["retention", "user"])
def test_a_checkpoint_thread_is_deleted_while_no_row_lock_is_held(store, deletion):
    seen: list[tuple[str, bool]] = []

    async def cleanup(run_id: str, mode: str, *, never_claimed: bool = False) -> None:
        del mode, never_claimed
        seen.append((run_id, await _row_lock_free(run_id)))

    store.bind_checkpoint_cleanup(cleanup)
    if deletion == "retention":
        run_id = _expired_completed(store)
        store.sweep()
    else:
        run_id = submit_noop(store)["run_id"]
        wait_for_status(store, run_id, {"completed"})
        store.delete(run_id)

    assert seen == [(run_id, True)]
    assert store._call(_remaining(run_id)) == set()


async def _insert_run(run_id: str, *, status: str, age_seconds: float, **values: Any) -> None:
    now = time.time()
    await _admin(
        insert(runs).values(
            run_id=run_id,
            tenant_id="default",
            mode=values.pop("mode", "research"),
            workflow_contract=1,
            status=status,
            question="Zeile eines anderen Prozesses",
            stack_name="default",
            created_at=now - age_seconds,
            **values,
        )
    )


@pytest.mark.asyncio
async def test_a_lost_run_ends_on_the_recovery_clock_without_a_stream_or_a_reader(engine, monkeypatch):  # noqa: F811
    del engine  # the fixture empties the database
    monkeypatch.setattr(durable_store, "_EXECUTION_LOST_GRACE_SECONDS", 0.0)
    store = _own_store("pytest-recovery-clock")
    await store.astart()
    run_id = f"run_lost_{uuid.uuid4().hex}"
    await _insert_run(run_id, status="running", age_seconds=300, active_started_at=time.time() - 300)
    store._last_execution_lost_check = None  # the start's own pass does not count
    clock = PeriodicSweep(name="pytest-run-recovery", label="Run recovery", sweep=store.arecover, interval_seconds=1.0)
    clock.start()
    try:
        deadline = time.monotonic() + 10.0
        while await _status(run_id) != "failed":
            assert time.monotonic() < deadline, "the lost run never ended"
            await asyncio.sleep(0.1)
    finally:
        await clock.aclose()
        await store.aclose()
    rows = await _admin(select(runs.c.error).where(runs.c.run_id == run_id))
    assert rows[0].error["type"] == "execution_lost"


@pytest.mark.asyncio
async def test_a_failed_restart_sweep_is_retried_by_the_periodic_sweep_and_never_by_a_read(
    engine, monkeypatch, caplog  # noqa: F811
):
    del engine  # the fixture empties the database
    parked = f"run_parked_{uuid.uuid4().hex}"
    await _insert_run(
        parked,
        status="waiting_for_approval",
        age_seconds=30,
        waiting_since=time.time() - 30,
        mode="agent_kernel",
        kind="agent",
    )
    store = _own_store("pytest-restart-retry")
    original = PostgresRunStore._recover_orphans_db
    failures = {"left": 1}

    async def fail_once(self: PostgresRunStore, session: Any, **kwargs: Any) -> list[str]:
        if failures["left"]:
            failures["left"] -= 1
            raise RuntimeError("synthetic restart failure")
        return await original(self, session, **kwargs)

    monkeypatch.setattr(PostgresRunStore, "_recover_orphans_db", fail_once)
    try:
        with caplog.at_level(logging.WARNING, logger="inqtrix.runs.postgres_store"):
            await store.astart()
        assert "Startup cleanup failed" in caplog.text
        store._restart_sweep_tried_at = None  # the retry interval has passed

        assert (await store.aget(parked))["status"] == "waiting_for_approval"
        assert parked in {item["run_id"] for item in await store.alist()}
        assert await _status(parked) == "waiting_for_approval"

        await store.arecover()

        assert await _status(parked) == "failed"
    finally:
        await store.aclose()
