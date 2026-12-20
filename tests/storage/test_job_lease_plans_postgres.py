"""A job's lease finds its rows through an index, and one renewal of a thousand running jobs stays short (gated suite).

No index was added for the lease. A claim and a renewal find their rows by the key, the reconcile's look for leases
that ran out by the index on tenant and status, the tenant coming from the row policy. Whether the planner takes those
indexes only a plan can say, and only on a table that holds far more finished jobs than running ones, as the table of a
deployment does; the plans are read for all three tables that hold a lease. A run loop renews every job it holds in
one statement: with a thousand of them, more than a worker runs today, that renewal stays within a tenth of a second.
"""

from __future__ import annotations

import json
import os
import statistics
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Callable

import pytest
from sqlalchemy import text, update
from sqlalchemy.dialects import postgresql

from inqtrix.runs.deletion_postgres import PostgresDeletionOperationStore
from inqtrix.runs.durable_store import DATABASE_NOW, claim_condition, expired_leases, lease_renewal
from inqtrix.runs.indexing_postgres import _HELD_STATUSES, PostgresIndexingJobStore
from inqtrix.runs.postgres_store import PostgresRunStore
from inqtrix.storage.db import build_engine, build_session_factory
from inqtrix.storage.deletions_orm import deletion_operations
from inqtrix.storage.indexing_orm import indexing_jobs
from inqtrix.storage.migrate import run_migrations
from inqtrix.storage.runs_orm import runs
from inqtrix.worker.loop import _RUNNING_RECONCILE_GRACE_SECONDS, job_lease_seconds

TEST_DATABASE_URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")

pytestmark = pytest.mark.postgres

APP_ROLE = "inqtrix_app"
TENANT = "default"
LEASE = job_lease_seconds(heartbeat_seconds=15.0, claim_idle_seconds=90.0)
FINISHED = 20_000
"""Finished jobs beside the running ones: the table of a deployment keeps far more of them than it runs at once."""
HELD = 50
"""Running jobs of one worker, as many as were running on the plateau of the last measured load stage."""
THOUSAND = 1_000
RENEWAL_LIMIT_SECONDS = 0.1
RENEWALS_TIMED = 5


@pytest.fixture(scope="session", autouse=True)
def lease_plan_schema_migrated():
    if TEST_DATABASE_URL:
        run_migrations(TEST_DATABASE_URL)
    yield


def _run_store(worker_id: str) -> PostgresRunStore:
    return PostgresRunStore(
        engine=build_engine(TEST_DATABASE_URL),
        app_role=APP_ROLE,
        queue=None,
        recover_orphans=False,
        max_concurrent=THOUSAND,
        max_queue_size=THOUSAND,
        completed_ttl_seconds=10**9,
        incognito_ttl_seconds=10**9,
        worker_id=worker_id,
        lease_seconds=LEASE,
    )


def _indexing_store(worker_id: str) -> PostgresIndexingJobStore:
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
        lease_seconds=LEASE,
    )


def _deletion_store(worker_id: str) -> PostgresDeletionOperationStore:
    return PostgresDeletionOperationStore(
        engine=build_engine(TEST_DATABASE_URL),
        app_role=APP_ROLE,
        queue=None,
        recover_orphans=False,
        max_concurrent=1,
        completed_ttl_seconds=3600,
        worker_id=worker_id,
        lease_seconds=LEASE,
    )


@dataclass(frozen=True)
class _Table:
    """One table that holds a lease: its store, the statuses its claims hold, and rows to seed it with."""

    table: Any
    key: Any
    running: tuple[str, ...]
    build: Callable[[str], Any]
    finished: str
    """Finished jobs, ``{count}`` of them, that nothing holds any more."""
    held: str
    """Running jobs ``{prefix}-held-1`` onwards, ``{count}`` of them, held by ``{holder}`` at attempt 1."""


TABLES = {
    "runs": _Table(
        runs,
        runs.c.run_id,
        ("running",),
        _run_store,
        "INSERT INTO runs (run_id, status, mode, workflow_contract, question, created_at, started_at, finished_at, "
        "attempt, segment_count, claimed_by) "
        "SELECT '{prefix}-done-' || n, 'completed', 'research', 1, 'Plan', {now} - n, {now} - n, {now} - n + 1, "
        "1, 1, '{prefix}-gone-1-0' FROM generate_series(1, {count}) AS n",
        "INSERT INTO runs (run_id, status, mode, workflow_contract, question, created_at, started_at, attempt, "
        "segment_count, claimed_by, lease_until) "
        "SELECT '{prefix}-held-' || n, 'running', 'research', 1, 'Plan', {now}, {now}, 1, 1, '{holder}', "
        "date_part('epoch', now()) + {lease} FROM generate_series(1, {count}) AS n",
    ),
    "indexing": _Table(
        indexing_jobs,
        indexing_jobs.c.job_id,
        _HELD_STATUSES,
        _indexing_store,
        "INSERT INTO indexing_jobs (job_id, collection_id, generation_id, status, created_at, started_at, "
        "finished_at, attempt, claimed_by) "
        "SELECT '{prefix}-done-' || n, '{prefix}-col-done', '{prefix}-gen-done-' || n, 'completed', {now} - n, "
        "{now} - n, {now} - n + 1, 1, '{prefix}-gone-1-0' FROM generate_series(1, {count}) AS n",
        # One collection each: a collection has one active generation at a time.
        "INSERT INTO indexing_jobs (job_id, collection_id, generation_id, status, created_at, started_at, attempt, "
        "claimed_by, lease_until) "
        "SELECT '{prefix}-held-' || n, '{prefix}-col-' || n, '{prefix}-gen-' || n, 'running', {now}, {now}, 1, "
        "'{holder}', date_part('epoch', now()) + {lease} FROM generate_series(1, {count}) AS n",
    ),
    "deletion": _Table(
        deletion_operations,
        deletion_operations.c.operation_id,
        ("running",),
        _deletion_store,
        "INSERT INTO deletion_operations (operation_id, target_kind, target_id, status, stage, created_at, "
        "updated_at, started_at, finished_at, attempt, claimed_by) "
        "SELECT '{prefix}-done-' || n, 'asset', '{prefix}-target-done-' || n, 'deleted', 'deleted', {now} - n, "
        "{now} - n, {now} - n, {now} - n + 1, 1, '{prefix}-gone-1-0' FROM generate_series(1, {count}) AS n",
        # One target each: a target has one active deletion at a time.
        "INSERT INTO deletion_operations (operation_id, target_kind, target_id, status, created_at, updated_at, "
        "started_at, attempt, claimed_by, lease_until) "
        "SELECT '{prefix}-held-' || n, 'asset', '{prefix}-target-' || n, 'running', {now}, {now}, {now}, 1, "
        "'{holder}', date_part('epoch', now()) + {lease} FROM generate_series(1, {count}) AS n",
    ),
}


async def _admin(*statements: str) -> None:
    """Statements past the stores and their row policy, as the admin, in one transaction of their own."""
    engine = build_engine(TEST_DATABASE_URL)
    try:
        async with build_session_factory(engine)() as session:
            async with session.begin():
                for statement in statements:
                    await session.execute(text(statement))
    finally:
        await engine.dispose()


class _Lab:
    """The stores and rows of one test, all named by one prefix; the fixture removes both afterwards."""

    def __init__(self) -> None:
        self.prefix = f"pytest-plan-{uuid.uuid4().hex[:10]}"
        self.stores: list[Any] = []
        self.seeded: set[str] = set()

    def store(self, name: str) -> Any:
        built = TABLES[name].build(f"{self.prefix}-worker-1-{uuid.uuid4().hex[:8]}")
        self.stores.append(built)
        return built

    def seed(self, name: str, holder: str, *, finished: int, held: int) -> list[str]:
        """Finished jobs and jobs *holder* holds as running, then fresh statistics for the planner; the held ids."""
        table = TABLES[name]
        values = {"prefix": self.prefix, "now": time.time(), "holder": holder, "lease": LEASE}
        self.seeded.add(name)
        self.stores[0]._call(
            _admin(
                table.finished.format(count=finished, **values),
                table.held.format(count=held, **values),
                f"ANALYZE {table.table.name}",
            )
        )
        return [f"{self.prefix}-held-{number}" for number in range(1, held + 1)]

    def remove(self) -> None:
        if not self.seeded:
            return
        self.stores[0]._call(
            _admin(
                *(
                    f"DELETE FROM {TABLES[name].table.name} WHERE {TABLES[name].key.name} LIKE '{self.prefix}-%'"
                    for name in sorted(self.seeded)
                )
            )
        )


@pytest.fixture()
def lab():
    built = _Lab()
    yield built
    try:
        if built.stores:
            built.remove()
    finally:
        for store in built.stores:
            store.close()


def _sql(statement: Any) -> str:
    return str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


def _nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield plan
    for child in plan.get("Plans", ()):
        yield from _nodes(child)


async def _plan(store: Any, statement: Any) -> list[dict[str, Any]]:
    """The planner's nodes for *statement* in the store's own tenant session, the row policy included; nothing runs."""
    async with store._session(TENANT) as session:
        connection = await session.connection()
        result = await connection.exec_driver_sql(f"EXPLAIN (FORMAT JSON) {_sql(statement)}")
        (document,) = result.one()
    if isinstance(document, str):
        document = json.loads(document)
    return list(_nodes(document[0]["Plan"]))


def _claim(table: _Table, entity_id: str, worker_id: str) -> Any:
    """The write of a claim as the stores build it: one row by its key, while it waits or once its lease ran out."""
    columns = table.table.c
    condition = claim_condition(
        columns.status, columns.lease_until, queued="queued", running=table.running, allow_takeover=False
    )
    return (
        update(table.table)
        .where(table.key == entity_id, condition)
        .values(status=table.running[0], claimed_by=worker_id, attempt=columns.attempt + 1, lease_until=DATABASE_NOW + LEASE)
        .returning(columns.attempt)
    )


@pytest.mark.parametrize("name", list(TABLES))
def test_the_statements_of_a_lease_find_their_rows_through_an_index(lab, name):
    """The claim, the renewal of what a loop holds and the reconcile's look for leases that ran out, read off the plan.

    A sequential scan here would read every finished job of the deployment, on each claim, every beat of every loop
    and every minute of every reconcile.
    """
    table = TABLES[name]
    holder = lab.store(name)
    held = lab.seed(name, holder.worker_id, finished=FINISHED, held=HELD)
    statements = {
        "claim": _claim(table, held[0], holder.worker_id),
        "renewal": lease_renewal(
            table.key,
            {entity_id: 1 for entity_id in held},
            worker_id=holder.worker_id,
            running=table.running,
            lease_seconds=LEASE,
        ),
        "expired leases": expired_leases(
            table.key, running=table.running, grace_seconds=_RUNNING_RECONCILE_GRACE_SECONDS
        ),
    }

    scans = {
        kind: [
            (node["Node Type"], node.get("Index Name"))
            for node in holder._call(_plan(holder, statement))
            if node.get("Relation Name") == table.table.name
        ]
        for kind, statement in statements.items()
    }

    # Each plan reads the table it names, and none of them reads all of it.
    assert all(scans.values()), scans
    assert not [kind for kind, plan in scans.items() if any(node == "Seq Scan" for node, _ in plan)], scans


def test_a_renewal_of_a_thousand_running_jobs_stays_within_a_tenth_of_a_second(lab):
    """One statement for every run a loop holds, fenced by holder and attempt; the loop waits for it every beat."""
    holder = lab.store("runs")
    held = lab.seed("runs", holder.worker_id, finished=FINISHED, held=THOUSAND)
    attempts = {run_id: 1 for run_id in held}
    # The first renewal opens the store's connection; a loop renews on the connections its pool keeps.
    assert holder._call(holder.arenew_leases(TENANT, attempts)) == set(held)

    durations = []
    for _ in range(RENEWALS_TIMED):
        started = time.perf_counter()
        renewed = holder._call(holder.arenew_leases(TENANT, attempts))
        durations.append(time.perf_counter() - started)
        assert renewed == set(held)

    median = statistics.median(durations)
    reading = (
        f"a renewal of {THOUSAND} running jobs: median {median * 1000:.1f} ms over {RENEWALS_TIMED}, "
        f"each {[round(seconds * 1000, 1) for seconds in durations]} ms"
    )
    print(reading)
    assert median < RENEWAL_LIMIT_SECONDS, reading
