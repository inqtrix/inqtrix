"""Run the revision that names the statuses of an artifact's revisions against a real, isolated schema.

Revisions stored before it keep their ``writing`` and ``ready``; after it a revision records one of the four
statuses the code writes and no other. The downgrade drops the check and keeps every row, and a second upgrade
admits them again: the cutover there and back.
"""

from __future__ import annotations

import os
import uuid

import pytest
import pytest_asyncio
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from inqtrix.storage.db import build_engine
from inqtrix.storage.migrate import build_alembic_config

URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.postgres
PREVIOUS = "0107_run_events_envelope_v2"
HEAD = "0108_artifact_revision_status"
CHECK = "ck_run_artifact_revisions_status"
STORED = [(1, "writing", "Erste"), (2, "ready", "Erste Antwort.")]
"""The revisions of an answer as the code before the revision stored them."""
NEW = [(3, "draft", "Entwurf."), (4, "interrupted", "Der Satz bric")]
"""The two statuses the answer records from this revision on."""


@pytest_asyncio.fixture()
async def isolated_schema():
    engine = build_engine(URL, null_pool=True)
    schema = f"inqtrix_revision_status_{uuid.uuid4().hex}"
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


async def _execute(fixture, statement, parameters=None):
    engine, schema = fixture
    async with engine.begin() as connection:
        await connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
        result = await connection.execute(text(statement), parameters or {})
        return result.all() if result.returns_rows else []


async def _store_revision(fixture, revision: int, status: str, body: str) -> None:
    await _execute(
        fixture,
        "INSERT INTO run_artifact_revisions (artifact_id, revision, content_markdown, created_at, status) "
        "VALUES ('art-answer', :revision, :body, 1.5, :status)",
        {"revision": revision, "status": status, "body": body},
    )


async def _revisions(fixture) -> list[tuple[int, str, str]]:
    rows = await _execute(
        fixture,
        "SELECT revision, status, content_markdown FROM run_artifact_revisions "
        "WHERE artifact_id = 'art-answer' ORDER BY revision",
    )
    return [tuple(row) for row in rows]


async def _checks(fixture) -> list[str]:
    rows = await _execute(
        fixture,
        "SELECT conname FROM pg_constraint WHERE conrelid = 'run_artifact_revisions'::regclass AND contype = 'c' "
        "AND conname = :name",
        {"name": CHECK},
    )
    return [row[0] for row in rows]


@pytest.mark.asyncio
async def test_revision_status_check_refuses_unknown_values(isolated_schema):
    if not URL:
        pytest.skip("needs INQTRIX_TEST_DATABASE_URL")
    await _migrate(isolated_schema, PREVIOUS)
    await _execute(
        isolated_schema,
        "INSERT INTO runs (run_id, question, created_at, mode, workflow_contract, kind) "
        "VALUES ('run-answer', 'q', 1, 'agent_kernel', 1, 'agent')",
    )
    await _execute(
        isolated_schema,
        "INSERT INTO run_artifacts (artifact_id, run_id, kind, title, status, revision, created_at, updated_at) "
        "VALUES ('art-answer', 'run-answer', 'answer', 'Antwort', 'ready', 2, 1.5, 1.5)",
    )
    for row in STORED:
        await _store_revision(isolated_schema, *row)

    await _migrate(isolated_schema, HEAD)

    assert await _checks(isolated_schema) == [CHECK]
    assert await _revisions(isolated_schema) == STORED
    for row in NEW:
        await _store_revision(isolated_schema, *row)
    with pytest.raises(IntegrityError, match=CHECK):
        await _store_revision(isolated_schema, 5, "unknown", "x")
    assert await _revisions(isolated_schema) == STORED + NEW

    await _migrate(isolated_schema, PREVIOUS, downgrade=True)

    assert await _checks(isolated_schema) == []
    assert await _revisions(isolated_schema) == STORED + NEW

    await _migrate(isolated_schema, HEAD)

    assert await _checks(isolated_schema) == [CHECK]
    assert await _revisions(isolated_schema) == STORED + NEW
