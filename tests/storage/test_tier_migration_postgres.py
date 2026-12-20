"""A tier cutover preserves completed history and requires an idle installation."""

import json
import logging
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from inqtrix.runs.records import RunStatus, TERMINAL_RUN_STATUSES
from tests.storage.test_agent_inputs_migration_postgres import database as database, insert, migrate

pytestmark = pytest.mark.postgres
PREVIOUS = "0114_provider_usage"
REVISION = "0115_agent_overrides_tier"


async def _prepare(conn):
    await conn.execute(text("UPDATE runs SET status='completed'"))
    await migrate(conn, PREVIOUS)


@pytest.mark.asyncio
@pytest.mark.parametrize("old,expected", [
    ({"agent_tier": "schnell"}, "schnell"),
    ({"depth": "deep"}, "tief"),
    ({"agent_tier": "gruendlich", "depth": "normal"}, "gruendlich"),
    ({"agent_tier": "", "depth": "deep"}, "tief"),
    ({"agent_tier": "", "depth": "normal"}, "gruendlich"),
    ({}, "gruendlich"),
])
async def test_tier_is_consistent_across_summary_and_saved_request(database, old, expected, caplog):
    await _prepare(database)
    body = {"agent_overrides": {**old, "model": "chosen"}, "question": "Original"}
    payload = {"body": body, "followup_choices": {"depth": "normal", "model": "chosen"}}
    await database.execute(text("""
        UPDATE runs SET agent_overrides=CAST(:prefs AS json), request_payload=CAST(:payload AS json)
        WHERE run_id='run-a'
    """), {"prefs": json.dumps({**old, "autonomy": "strict"}), "payload": json.dumps(payload)})
    await database.execute(text("UPDATE runs SET kind='standard', mode='research' WHERE run_id='run-b'"))
    with caplog.at_level(logging.WARNING):
        await migrate(database, REVISION)
    summary, saved = (await database.execute(text(
        "SELECT agent_overrides, request_payload FROM runs WHERE run_id='run-a'"
    ))).one()
    assert summary == {"tier": expected, "autonomy": "strict"}
    assert saved == {**payload, "body": {"agent_overrides": {"tier": expected, "model": "chosen"}, "question": "Original"}}
    assert ("empty agent tier" in caplog.text) == (old.get("agent_tier") == "")
    assert (await database.execute(text(
        "SELECT agent_overrides, request_payload FROM runs WHERE run_id='run-b'"
    ))).one() == ({}, None)
    with pytest.raises(RuntimeError, match="irreversible"):
        async with database.begin_nested():
            await migrate(database, PREVIOUS, downgrade=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [s.value for s in RunStatus if s not in TERMINAL_RUN_STATUSES])
async def test_an_open_run_in_another_tenant_prevents_any_change(database, status):
    await _prepare(database)
    await database.execute(text("UPDATE runs SET status=:status WHERE run_id='run-b'"), {"status": status})
    with pytest.raises(RuntimeError, match="unfinished run"):
        async with database.begin_nested():
            await migrate(database, REVISION)
    assert await database.scalar(text("SELECT agent_overrides FROM runs WHERE run_id='run-a'")) == {}
    assert await database.scalar(text("SELECT version_num FROM alembic_version")) == PREVIOUS


@pytest.mark.asyncio
async def test_only_due_orders_block_the_change_and_a_held_order_keeps_its_receipt(database):
    await _prepare(database)
    await database.execute(text("UPDATE agent_sessions SET followup_after_run_id='run-b' WHERE id='session-b'"))
    await insert(database, "b", delivery="next_turn")
    await database.execute(text("UPDATE agent_inputs SET options=jsonb_build_object('choices', jsonb_build_object('depth', 'deep'))"))
    receipt = text("SELECT text, options, request_digest, state FROM agent_inputs")
    before = (await database.execute(receipt)).one()
    with pytest.raises(RuntimeError, match="follow-up"):
        async with database.begin_nested():
            await migrate(database, REVISION)
    await database.execute(text("UPDATE agent_inputs SET hold_reason='settings_unavailable'"))
    await migrate(database, REVISION)
    assert (await database.execute(receipt)).one() == before
    assert await database.scalar(text("SELECT hold_reason FROM agent_inputs")) == "settings_unavailable"
    assert await database.scalar(text("SELECT request_payload IS NULL FROM runs WHERE run_id='run-a'"))


@pytest.mark.asyncio
async def test_the_saved_pick_is_preserved_and_only_the_agent_ladder_expands(database):
    await _prepare(database)
    actor = uuid.uuid4()
    await database.execute(text("""
        INSERT INTO users (id, tenant_id, issuer, subject, email)
        VALUES (:id, 'a', 'local', 'user', 'user@example.invalid')
    """), {"id": actor})
    await database.execute(text("""
        INSERT INTO account_preferences (user_id, tenant_id, last_agent_tier, last_research_profile, updated_at)
        VALUES (:id, 'a', 'tief', 'compact', 1)
    """), {"id": actor})
    await migrate(database, REVISION)
    assert (await database.execute(text(
        "SELECT last_agent_tier, last_research_profile FROM account_preferences"
    ))).one() == ("tief", "compact")
    for tier in ("", "direkt", "schnell", "standard", "gruendlich", "tief", "ultra"):
        await database.execute(text("UPDATE account_preferences SET last_agent_tier=:tier"), {"tier": tier})
    for change in ("last_agent_tier='unknown'", "last_research_profile='ultra'"):
        with pytest.raises(IntegrityError):
            async with database.begin_nested():
                await database.execute(text(f"UPDATE account_preferences SET {change}"))


@pytest.mark.asyncio
async def test_a_saved_conversation_is_not_normalized_as_binary_json(database):
    await _prepare(database)
    payload = {"history": "before\x00after", "body": {"question": "Original", "agent_overrides": {"depth": "deep"}},
               "messages": [{"role": "user", "content": "Text"}]}
    await database.execute(text(
        "UPDATE runs SET request_payload=CAST(:data AS json) WHERE run_id='run-a'"
    ), {"data": json.dumps(payload)})
    await migrate(database, REVISION)
    stored = await database.scalar(text("SELECT request_payload FROM runs WHERE run_id='run-a'"))
    payload["body"]["agent_overrides"] = {"tier": "tief"}
    assert json.dumps(stored) == json.dumps(payload)


@pytest.mark.asyncio
async def test_every_page_including_children_uses_the_recorded_choice(database):
    await _prepare(database)
    await database.execute(text("""
        INSERT INTO runs (run_id, tenant_id, mode, kind, workflow_contract, question, status,
                          created_at, request_payload)
        SELECT 'child-' || n, 'b', 'research', 'agent_child', 1, 'q', 'completed', 1,
               json_build_object('body', json_build_object('agent_overrides',
                   json_build_object('agent_tier', 'schnell', 'depth', 'normal', 'model_tier', 'high')))
        FROM generate_series(1,205) AS n
    """))
    await migrate(database, REVISION)
    assert await database.scalar(text("""
        SELECT count(*) FROM runs WHERE kind='agent_child'
          AND agent_overrides->>'tier'='schnell'
          AND request_payload #>> '{body,agent_overrides,tier}'='schnell'
          AND request_payload #>> '{body,agent_overrides,model_tier}'='high'
    """)) == 205
