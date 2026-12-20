"""Run the revision that gives job rows their lease against a real, isolated schema.

The canonical workflow stops every service before the revision runs, so a row still running then has no holder left:
it gets a lease that has already run out, and the first claim after the start may take it over. A queued row gets
none. The downgrade drops the columns and keeps the rows.
"""

from __future__ import annotations

import os
import uuid

import pytest
import pytest_asyncio
from alembic import command
from sqlalchemy import text

from inqtrix.storage.db import build_engine
from inqtrix.storage.migrate import build_alembic_config

URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.postgres
PREVIOUS = "0108_artifact_revision_status"
HEAD = "0109_job_leases"
KEYS = {"runs": "run_id", "indexing_jobs": "job_id", "deletion_operations": "operation_id"}
HELD = {"run-held", "job-held", "job-stopping", "op-held"}


@pytest_asyncio.fixture()
async def isolated_schema():
    engine = build_engine(URL, null_pool=True)
    schema = f"inqtrix_job_leases_{uuid.uuid4().hex}"
    async with engine.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        yield engine, schema
    finally:
        async with engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await engine.dispose()


async def _migrate(fixture, revision, *, downgrade=False):
    engine, schema = fixture
    async with engine.begin() as connection:
        await connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))

        def apply(sync):
            config = build_alembic_config(URL)
            config.attributes["connection"] = sync
            config.attributes["version_table_schema"] = schema
            (command.downgrade if downgrade else command.upgrade)(config, revision)

        await connection.run_sync(apply)


async def _execute(fixture, statement):
    engine, schema = fixture
    async with engine.begin() as connection:
        await connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
        result = await connection.execute(text(statement))
        return result.all() if result.returns_rows else []


async def _store_the_rows_of_stopped_services(fixture) -> None:
    """What the old schema holds when the services stopped: held rows of each kind beside queued ones."""
    await _migrate(fixture, PREVIOUS)
    await _execute(
        fixture,
        "INSERT INTO runs (run_id, question, created_at, mode, workflow_contract, status) VALUES "
        "('run-held', 'q', 1, 'research', 1, 'running'), ('run-waiting', 'q', 1, 'research', 1, 'queued')",
    )
    await _execute(
        fixture,
        "INSERT INTO indexing_jobs (job_id, collection_id, generation_id, created_at, status) VALUES "
        "('job-held', 'col-1', 'gen-1', 1, 'running'), ('job-stopping', 'col-2', 'gen-2', 1, 'cancelling'), "
        "('job-waiting', 'col-3', 'gen-3', 1, 'queued')",
    )
    await _execute(
        fixture,
        "INSERT INTO deletion_operations (operation_id, target_kind, target_id, created_at, updated_at, status) "
        "VALUES ('op-held', 'asset', 'asset-1', 1, 1, 'running'), ('op-waiting', 'asset', 'asset-2', 1, 1, 'queued')",
    )


async def _lease_columns(fixture) -> list[str]:
    rows = await _execute(
        fixture,
        "SELECT table_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND column_name = 'lease_until' ORDER BY table_name",
    )
    return [row[0] for row in rows]


@pytest.mark.asyncio
async def test_upgrade_backfills_running_rows_and_downgrade_drops_the_columns(isolated_schema):
    if not URL:
        pytest.skip("needs INQTRIX_TEST_DATABASE_URL")
    await _store_the_rows_of_stopped_services(isolated_schema)

    await _migrate(isolated_schema, HEAD)

    assert await _lease_columns(isolated_schema) == ["deletion_operations", "indexing_jobs", "runs"]
    leases: dict[str, float | None] = {}
    for table, key in KEYS.items():
        rows = await _execute(
            isolated_schema, f"SELECT {key}, date_part('epoch', now()) - lease_until FROM {table}"
        )
        leases.update({str(row[0]): row[1] for row in rows})
    assert {entity_id for entity_id, age in leases.items() if age is not None} == HELD
    # Set by the revision's own clock, so already run out when anything reads it afterwards.
    assert all(0.0 < leases[entity_id] < 600.0 for entity_id in HELD)

    await _migrate(isolated_schema, PREVIOUS, downgrade=True)

    assert await _lease_columns(isolated_schema) == []
    kept = await _execute(
        isolated_schema,
        "SELECT (SELECT count(*) FROM runs) + (SELECT count(*) FROM indexing_jobs) "
        "+ (SELECT count(*) FROM deletion_operations)",
    )
    assert kept[0][0] == 7
