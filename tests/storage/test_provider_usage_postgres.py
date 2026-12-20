"""Usage history retains incomplete measurements and separately counted search tools."""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from inqtrix.storage.usage_postgres import PostgresUsageStore
from inqtrix.usage.memory import MemoryUsageStore
from inqtrix.usage.models import UsageRow, summarize_usage_cost
from tests.storage.test_agent_inputs_migration_postgres import database as database, migrate

pytestmark = pytest.mark.postgres
PREVIOUS = "0113_run_budget_accounts"
REVISION = "0114_provider_usage"


async def _prepare(conn):
    await conn.execute(text("UPDATE runs SET status = 'completed'"))
    await migrate(conn, PREVIOUS)


@pytest.mark.asyncio
async def test_old_usage_stays_unclassified_and_downgrade_refuses_new_history(database):
    await _prepare(database)
    await database.execute(text("""
        INSERT INTO llm_usage (tenant_id, user_id, feature, operation, model, input_tokens, outcome, created_at)
        VALUES ('a', gen_random_uuid(), 'agent', 'web_search', 'hosted', 12, 'success', 1)
    """))
    await migrate(database, REVISION)
    assert (await database.execute(text(
        "SELECT usage_status, search_tool, search_tool_calls, input_tokens FROM llm_usage"
    ))).one() == (None, None, None, 12)
    await migrate(database, PREVIOUS, downgrade=True)
    await migrate(database, REVISION)
    await database.execute(text("UPDATE llm_usage SET usage_status='known', search_tool_calls=0"))
    with pytest.raises(RuntimeError, match="usage"):
        async with database.begin_nested():
            await migrate(database, PREVIOUS, downgrade=True)
    assert await database.scalar(text("SELECT version_num FROM alembic_version")) == REVISION
    for clause in ("search_tool_calls=-1", "usage_status='success'", "outcome='unknown'"):
        with pytest.raises(IntegrityError):
            async with database.begin_nested():
                await database.execute(text(f"UPDATE llm_usage SET {clause}"))


@pytest.mark.asyncio
async def test_usage_stores_price_the_same_measurements_within_each_tenant(database):
    await _prepare(database)
    await migrate(database, REVISION)
    # This fixture keeps the migration transaction open. Application sessions use row filtering.
    await database.execute(text("SET LOCAL row_security = on"))
    user = uuid.uuid4()
    rows = [
        UsageRow(tenant, user, None, "r", "agent", "web_search", "claude-haiku-4-5",
                 1_000_000, 0, 1, 10, "success", 1, usage_status="known",
                 search_tool="bing_grounding", search_tool_calls=count)
        for tenant, count in (("a", None), ("a", 0), ("a", 2), ("b", 1))
    ]
    rows.append(UsageRow("a", user, None, "r", "agent", "rerank", "external",
                         0, 0, 1, 10, "timeout", 1, usage_status="unknown"))
    stores = [
        MemoryUsageStore(),
        PostgresUsageStore(session_factory=async_sessionmaker(database, join_transaction_mode="create_savepoint"),
                           app_role="inqtrix_app"),
    ]
    for store in stores:
        assert await store.insert_rows(rows) == len(rows)
        first = await store.aggregate(tenant_id="a", user_id=user, run_id="r")
        other = await store.aggregate(tenant_id="b")
        assert sum(r["request_count"] for r in first) == 4
        assert summarize_usage_cost(first).cost_usd == pytest.approx(3.028)
        assert not summarize_usage_cost(first).is_complete
        assert summarize_usage_cost(other).is_complete
        assert summarize_usage_cost(other).cost_usd == pytest.approx(1.014)
        assert {r["search_tool_calls"] for r in first if r["operation"] == "web_search"} == {None, 2}


@pytest.mark.asyncio
@pytest.mark.usefixtures("standalone_provider_calls")
async def test_two_searches_reach_the_usage_api_in_one_database_batch(database, monkeypatch):
    from types import SimpleNamespace

    import httpx
    from fastapi import FastAPI
    from sqlalchemy import event

    from inqtrix.observability.content import ContentCapturePolicy
    from inqtrix.observability.context import bind_usage_subject, clear_usage_subject
    from inqtrix.providers.tracing import instrument_search
    from inqtrix.server.routers.usage import build_router
    from inqtrix.usage import recorder
    from tests.providers.test_async_transport import Gateway, _foundry, _search_answer

    await _prepare(database)
    await migrate(database, REVISION)
    await database.execute(text("SET LOCAL row_security = on"))
    store = PostgresUsageStore(session_factory=async_sessionmaker(database, join_transaction_mode="create_savepoint"),
                               app_role="inqtrix_app")
    usage = recorder.UsageRecorder(store)
    monkeypatch.setattr(recorder, "_active", usage)
    user = uuid.uuid4()

    async def principal(request):
        return SimpleNamespace(user_id=user)

    app = FastAPI()
    app.include_router(build_router(SimpleNamespace(auth_provider=None, principal_dependency=principal)))
    answers = []
    for count in (1, 2):
        payload = _search_answer().json()
        payload.update(model="claude-haiku-4-5", output=[
            {"type": "web_search_call", "id": str(i), "status": "completed"} for i in range(count)
        ])
        answers.append(httpx.Response(200, json=payload))
    gateway = Gateway(*answers)
    search = instrument_search(_foundry(gateway), policy=ContentCapturePolicy(
        configured_capture=False, max_attr_bytes=32_768,
    ))
    statements = []

    def statement(conn, cursor, sql, parameters, context, many):
        statements.append((sql, many))

    event.listen(database.sync_connection, "before_cursor_execute", statement)
    bind_usage_subject("default", user)
    try:
        for query in ("first", "second"):
            await search.asearch(query)
        assert not statements
        await usage.aclose()
        assert [many for sql, many in statements if "INSERT INTO llm_usage" in sql] == [True]
    finally:
        clear_usage_subject()
        event.remove(database.sync_connection, "before_cursor_execute", statement)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for axis in ("feature", "operation", "model"):
            response = await client.get("/v1/usage", params={"group_by": axis})
            assert response.status_code == 200
            report = response.json()
            assert report["total"]["cost_usd"] == pytest.approx(0.042026)
            assert report["total"]["is_complete"]
            assert report["data"][0]["request_count"] == 2
        assert (await client.get("/v1/usage", params={"group_by": "search_tool"})).status_code == 400
