"""An existing deployment can adopt run budgets only at a clean boundary."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from inqtrix.runs.records import RunStatus, TERMINAL_RUN_STATUSES
from tests.storage.test_agent_inputs_migration_postgres import database as database, insert, migrate

pytestmark = pytest.mark.postgres
PREVIOUS = "0112_agent_followup"
REVISION = "0113_run_budget_accounts"


async def _prepare(conn):
    await migrate(conn, PREVIOUS)
    await conn.execute(text("UPDATE runs SET status = 'completed'"))
    await conn.execute(text("""
        UPDATE runs SET status='failed',
            error='{"type":"token_budget_exceeded","message":"limit","extra":"kept"}'::json
        WHERE run_id='run-a'
    """))


async def _refused(conn, reason):
    with pytest.raises(RuntimeError, match=reason):
        async with conn.begin_nested():
            await migrate(conn, REVISION)
    assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == PREVIOUS
    assert await conn.scalar(text("SELECT to_regclass('run_budget_accounts')")) is None
    assert await conn.scalar(text("SELECT error->>'type' FROM runs WHERE run_id='run-a'")) == "token_budget_exceeded"


@pytest.mark.parametrize("state", [s.value for s in RunStatus if s not in TERMINAL_RUN_STATUSES])
@pytest.mark.asyncio
async def test_any_unfinished_run_blocks_the_entire_upgrade(database, state):
    await _prepare(database)
    await database.execute(text(
        "UPDATE runs SET status=:state, kind='agent_child' WHERE run_id='run-b'"
    ), {"state": state})
    await _refused(database, "unfinished run")
    assert await database.scalar(text("SELECT status FROM runs WHERE run_id='run-b'")) == state


@pytest.mark.asyncio
async def test_due_followup_blocks_upgrade_but_held_messages_survive(database):
    await _prepare(database)
    await database.execute(text("UPDATE agent_sessions SET followup_after_run_id='run-b' WHERE id='session-b'"))
    await insert(database, "b", delivery="next_turn")
    await _refused(database, "follow-up")
    await database.execute(text("UPDATE agent_inputs SET hold_reason='unavailable'"))
    await migrate(database, REVISION)
    assert await database.scalar(text("SELECT text FROM agent_inputs")) == "Follow up"
    assert await database.scalar(text("SELECT count(*) FROM run_budget_accounts")) == 0


@pytest.mark.asyncio
async def test_tenant_filtered_preflight_cannot_certify_an_empty_queue(database):
    await _prepare(database)
    await database.execute(text("SET LOCAL row_security = on"))
    await database.execute(text("SET LOCAL ROLE inqtrix_app"))
    await database.execute(text("SET LOCAL inqtrix.tenant_id = 'a'"))
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from importlib import import_module

    def check(conn):
        with Operations.context(MigrationContext.configure(conn)):
            import_module("inqtrix.storage.migrations.versions." + REVISION).upgrade()

    with pytest.raises(RuntimeError, match="all tenants"):
        await database.run_sync(check)


@pytest.mark.asyncio
async def test_only_the_budget_failure_changes_and_no_history_is_rebilled(database):
    await _prepare(database)
    await database.execute(text("""
        UPDATE runs SET status='cancelled', error='{"type":"other","message":"token_budget_exceeded"}'::json
        WHERE run_id='run-b'
    """))
    await migrate(database, REVISION)
    rows = (await database.execute(text("SELECT error FROM runs ORDER BY run_id"))).scalars().all()
    assert rows == [
        {"type": "budget_exhausted", "meter": "tokens", "message": "limit", "extra": "kept"},
        {"type": "other", "message": "token_budget_exceeded"},
    ]
    assert await database.scalar(text("SELECT count(*) FROM run_budget_accounts")) == 0
    with pytest.raises(RuntimeError, match="irreversible"):
        async with database.begin_nested():
            await migrate(database, PREVIOUS, downgrade=True)
    assert await database.scalar(text("SELECT version_num FROM alembic_version")) == REVISION


@pytest.mark.asyncio
async def test_budget_accounts_are_scoped_to_their_run_and_follow_retention(database):
    await _prepare(database)
    await migrate(database, REVISION)
    from inqtrix.storage.budget_orm import run_budget_accounts

    flags = (await database.execute(text(
        "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid='run_budget_accounts'::regclass"
    ))).one()
    assert tuple(flags) == (True, True)
    columns = await database.execute(text(
        "SELECT attname FROM pg_attribute WHERE attrelid='run_budget_accounts'::regclass AND attnum > 0 AND NOT attisdropped"
    ))
    assert set(columns.scalars()) == set(run_budget_accounts.c.keys())
    await database.execute(text("SET LOCAL row_security = on"))
    await database.execute(text("SET LOCAL ROLE inqtrix_app"))
    stmt = text("""
        INSERT INTO run_budget_accounts (tenant_id, run_id, root_run_id, tier, limits)
        VALUES (:tenant, :run, :root, 'quick', '{}')
    """)
    await database.execute(text("SET LOCAL inqtrix.tenant_id = 'a'"))
    with pytest.raises(DBAPIError, match="row-level security"):
        async with database.begin_nested():
            await database.execute(stmt, {"tenant": "b", "run": "run-b", "root": "run-b"})
    for run, root in (("run-b", "run-a"), ("run-a", "run-b")):
        with pytest.raises(IntegrityError, match="foreign key"):
            async with database.begin_nested():
                await database.execute(stmt, {"tenant": "a", "run": run, "root": root})
    await database.execute(stmt, {"tenant": "a", "run": "run-a", "root": "run-a"})
    await database.execute(text("SET LOCAL inqtrix.tenant_id = 'b'"))
    assert await database.scalar(text("SELECT count(*) FROM run_budget_accounts")) == 0
    await database.execute(text("SET LOCAL inqtrix.tenant_id = 'a'"))
    assert await database.scalar(text("SELECT count(*) FROM run_budget_accounts")) == 1
    await database.execute(text("DELETE FROM runs WHERE run_id='run-a'"))
    assert await database.scalar(text("SELECT count(*) FROM run_budget_accounts")) == 0
