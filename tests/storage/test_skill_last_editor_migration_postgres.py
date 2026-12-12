"""Migration 0103 records who saved each skill's current version.

Until 0103 a skill kept no writer, so for a stored version it is known only
where nobody saved the skill after creating it: ``updated_at = created_at``
is the owner's own first version, and only such rows get the owner as their
writer, in every tenant. Every other row stays unrecorded, which is
fail-closed: its owner's model does not activate it on its own until the
owner saves it. The revision logs both counts, as a WARNING when
``model_allowed`` skills are among the unrecorded ones. The downgrade drops
the writer; after a new upgrade a version saved in between is unrecorded
again.
"""

from __future__ import annotations

import logging
import os
import re
import uuid

import pytest
import pytest_asyncio
from alembic import command
from sqlalchemy import text

from inqtrix.storage.db import build_engine
from inqtrix.storage.migrate import build_alembic_config

URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.postgres

PREVIOUS = "0102_account_last_tiers"
HEAD = "0103_skill_last_editor"
MIGRATION_LOGGER = "inqtrix.storage.migrations.versions.0103_skill_last_editor"
COUNTS = re.compile(r"not recorded: (\d+), of them model_allowed: (\d+)")


@pytest_asyncio.fixture()
async def isolated_schema():
    engine = build_engine(URL, null_pool=True)
    schema = f"inqtrix_writer_{uuid.uuid4().hex}"
    async with engine.begin() as connection:
        privileged = (await connection.execute(text(
            "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user"
        ))).scalar_one()
        assert privileged, "Migration fixture needs a superuser or BYPASSRLS connection"
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        yield engine, schema
    finally:
        async with engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await engine.dispose()


async def migrate(fixture, revision, *, downgrade=False):
    engine, schema = fixture
    async with engine.begin() as connection:
        await connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))

        def apply(sync):
            config = build_alembic_config(URL)
            config.attributes["connection"] = sync
            config.attributes["version_table_schema"] = schema
            (command.downgrade if downgrade else command.upgrade)(config, revision)

        await connection.run_sync(apply)


async def execute(fixture, statement, parameters=None):
    engine, schema = fixture
    async with engine.begin() as connection:
        await connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
        result = await connection.execute(text(statement), parameters or {})
        return result.all() if result.returns_rows else []


async def add_user(fixture, *, tenant="default") -> uuid.UUID:
    user_id = uuid.uuid4()
    await execute(
        fixture,
        "INSERT INTO users (id, tenant_id, issuer, subject, email) "
        "VALUES (:id, :tenant, 'https://idp.example', :subject, '')",
        {"id": user_id, "tenant": tenant, "subject": f"subject-{user_id.hex}"},
    )
    return user_id


async def add_skill(fixture, skill_id, *, owner, updated_at, invocation="user_only", tenant="default"):
    await execute(
        fixture,
        "INSERT INTO skill_templates (id, tenant_id, owner_user_id, label, title, "
        "instructions_markdown, invocation, created_at, updated_at, revision) "
        "VALUES (:id, :tenant, :owner, :label, 'Titel', 'Anleitung', :invocation, 1, :updated_at, 2)",
        {"id": skill_id, "tenant": tenant, "owner": owner, "label": skill_id,
         "invocation": invocation, "updated_at": updated_at},
    )


async def writer(fixture, skill_id):
    rows = await execute(
        fixture,
        "SELECT updated_by_user_id FROM skill_templates WHERE id = :id",
        {"id": skill_id},
    )
    return rows[0][0]


def logged_counts(caplog, level):
    found = [
        COUNTS.search(record.getMessage())
        for record in caplog.records
        if record.name == MIGRATION_LOGGER and record.levelno == level
    ]
    return [(int(match[1]), int(match[2])) for match in found if match]


@pytest.mark.asyncio
async def test_only_a_skill_nobody_saved_after_creating_it_gets_its_owner(isolated_schema, caplog):
    await migrate(isolated_schema, PREVIOUS)
    owner = await add_user(isolated_schema)
    other_owner = await add_user(isolated_schema, tenant="tenant-b")
    await add_skill(isolated_schema, "fresh", owner=owner, updated_at=1, invocation="model_allowed")
    await add_skill(isolated_schema, "saved", owner=owner, updated_at=2, invocation="model_allowed")
    await add_skill(isolated_schema, "saved-user-only", owner=owner, updated_at=2)
    await add_skill(isolated_schema, "ownerless", owner=None, updated_at=1, invocation="model_allowed")
    await add_skill(isolated_schema, "fresh-b", owner=other_owner, updated_at=1, tenant="tenant-b")
    await add_skill(
        isolated_schema, "saved-b", owner=other_owner, updated_at=3,
        invocation="model_allowed", tenant="tenant-b",
    )

    with caplog.at_level(logging.INFO, logger=MIGRATION_LOGGER):
        await migrate(isolated_schema, HEAD)

    assert await writer(isolated_schema, "fresh") == owner
    assert await writer(isolated_schema, "fresh-b") == other_owner
    for unrecorded in ("saved", "saved-user-only", "ownerless", "saved-b"):
        assert await writer(isolated_schema, unrecorded) is None, unrecorded
    # Only skills with an owner count; the two of them that may activate on
    # their own are the ones their owners lose until they save them.
    assert logged_counts(caplog, logging.WARNING) == [(3, 2)]
    _, schema = isolated_schema
    rule = await execute(
        isolated_schema,
        "SELECT c.confdeltype::text FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace "
        "WHERE n.nspname = :schema AND c.conname = 'fk_skill_templates_updated_by_user'",
        {"schema": schema},
    )
    assert rule == [("r",)]


@pytest.mark.asyncio
async def test_without_unrecorded_self_activating_skills_the_count_is_info(isolated_schema, caplog):
    await migrate(isolated_schema, PREVIOUS)
    owner = await add_user(isolated_schema)
    await add_skill(isolated_schema, "fresh", owner=owner, updated_at=1, invocation="model_allowed")
    await add_skill(isolated_schema, "saved-user-only", owner=owner, updated_at=2)

    with caplog.at_level(logging.INFO, logger=MIGRATION_LOGGER):
        await migrate(isolated_schema, HEAD)

    assert logged_counts(caplog, logging.WARNING) == []
    assert logged_counts(caplog, logging.INFO) == [(1, 0)]


@pytest.mark.asyncio
async def test_a_round_trip_loses_the_writer_of_every_later_save(isolated_schema):
    """The way back drops the column; an upgrade after it knows only first versions again."""
    await migrate(isolated_schema, PREVIOUS)
    owner = await add_user(isolated_schema)
    await add_skill(isolated_schema, "fresh", owner=owner, updated_at=1, invocation="model_allowed")
    await add_skill(isolated_schema, "saved", owner=owner, updated_at=2, invocation="model_allowed")
    await migrate(isolated_schema, HEAD)
    # The owner takes the saved version over, as a save of the owner does.
    await execute(
        isolated_schema,
        "UPDATE skill_templates SET updated_by_user_id = :owner, updated_at = 3 WHERE id = 'saved'",
        {"owner": owner},
    )

    await migrate(isolated_schema, PREVIOUS, downgrade=True)
    assert await execute(
        isolated_schema,
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = 'skill_templates' "
        "AND column_name = 'updated_by_user_id'",
    ) == []
    await migrate(isolated_schema, HEAD)

    assert await writer(isolated_schema, "fresh") == owner
    assert await writer(isolated_schema, "saved") is None
