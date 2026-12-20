"""Run the revision that indexes the end time of terminal runs against a real, isolated schema."""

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
PREVIOUS = "0105_account_model_provider"
HEAD = "0106_runs_terminal_finished"


@pytest_asyncio.fixture()
async def isolated_schema():
    engine = build_engine(URL, null_pool=True)
    schema = f"inqtrix_terminal_{uuid.uuid4().hex}"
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


async def _index_definition(fixture) -> str | None:
    engine, schema = fixture
    async with engine.begin() as connection:
        return (
            await connection.execute(
                text(
                    "SELECT indexdef FROM pg_indexes WHERE schemaname = :schema "
                    "AND indexname = 'ix_runs_terminal_finished'"
                ),
                {"schema": schema},
            )
        ).scalar_one_or_none()


@pytest.mark.asyncio
async def test_the_index_holds_the_end_time_of_terminal_runs_and_comes_and_goes_with_the_revision(isolated_schema):
    if not URL:
        pytest.skip("needs INQTRIX_TEST_DATABASE_URL")
    await _migrate(isolated_schema, HEAD)

    definition = await _index_definition(isolated_schema)
    assert definition is not None, "the sweep's index is missing at the head"
    assert "(finished_at)" in definition
    for status in ("cancelled", "completed", "failed"):
        assert f"'{status}'" in definition

    await _migrate(isolated_schema, PREVIOUS, downgrade=True)
    assert await _index_definition(isolated_schema) is None
    await _migrate(isolated_schema, HEAD)
    assert await _index_definition(isolated_schema) is not None
