"""A worker may commit graph state only for the durable attempt it owns."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from functools import partial
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from langgraph.checkpoint.base import empty_checkpoint
from sqlalchemy import text

from inqtrix.agents.prompts import KERNEL_TODO_TEXTS
from inqtrix.harness.contracts.ports import RunAttemptFenced
from inqtrix.harness.contracts.segments import CHECKPOINT_CLAIM, CheckpointClaim
from inqtrix.harness.runtime.graph_build import build_kernel_agent
from inqtrix.harness.runtime.model_bridge import build_tool_chat_model
from inqtrix.harness.runtime.segment import CHECKPOINT_DURABILITY
from inqtrix.runs.checkpointing import CheckpointerHandle, acleanup_run_checkpoint
from inqtrix.runs.postgres_store import PostgresRunStore
from inqtrix.storage.db import build_engine
from inqtrix.storage.migrate import run_migrations
from tests._catalog import gate_table
from tests._process_loop import limited
from tests.agents.test_harness_kernel_contract import (
    _declared_turn_middleware, _text_turn, _tool_call_turn, _user_input, echo_tool,
)

URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.postgres
CONTRACTS = {"agent_kernel": 1}


@pytest.fixture(scope="session", autouse=True)
def migrated():
    if URL:
        run_migrations(URL)


def claim_config(claim):
    return {"configurable": {
        "thread_id": claim.run_id, "checkpoint_ns": "",
        CHECKPOINT_CLAIM: CheckpointClaim(claim.tenant_id, claim.run_id, claim.attempt),
    }}


@pytest_asyncio.fixture
async def running():
    async with running_attempt() as state:
        yield state


@asynccontextmanager
async def running_attempt():
    """Open a real claimed run and its checkpoint pool on the current loop."""
    handle = CheckpointerHandle(database_url=URL, max_connections=2)
    await handle.aopen()
    engine = build_engine(URL, null_pool=True)
    store = PostgresRunStore(
        engine=engine, app_role="inqtrix_app", queue=AsyncMock(), max_concurrent=3,
        max_queue_size=8, completed_ttl_seconds=900, worker_id="first", lease_seconds=30,
        checkpoint_cleanup=partial(acleanup_run_checkpoint, handle),
    )
    job = await store.asubmit(
        question="Example", stack_name="default", work=None, mode="agent_kernel",
        workflow_contract=CONTRACTS["agent_kernel"], kind="agent", request_payload={"question": "Example"},
    )
    rid = job["run_id"]
    try:
        claim = await store.aclaim_for_execution(rid, "default", allow_takeover=False, workflow_contracts=CONTRACTS)
        assert claim is not None
        yield handle, store, engine, claim
    finally:
        await handle.adelete_thread_strict(rid)
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM runs WHERE run_id=:id"), {"id": rid})
        await store.aclose()
        await handle.aclose()


async def _counts(engine, rid):
    async with engine.connect() as conn:
        return tuple((await conn.execute(text("""
            SELECT (SELECT count(*) FROM runs WHERE run_id=:id),
                   (SELECT count(*) FROM checkpoints WHERE thread_id=:id),
                   (SELECT count(*) FROM checkpoint_writes WHERE thread_id=:id),
                   (SELECT count(*) FROM checkpoint_blobs WHERE thread_id=:id)
        """), {"id": rid})).one())


@pytest.mark.asyncio
async def test_message_writes_retain_reference_ids_and_reject_foreign_types(running):
    from langchain_core.messages import ToolMessage

    from inqtrix.runs.checkpointing import blocked_checkpoint_types
    from tests.agents.test_checkpoint_types import ForeignThing

    handle, _store, _engine, claim = running
    saver = handle.saver()
    config = claim_config(claim)
    saved = await saver.aput(config, empty_checkpoint(), {}, {})
    coordinate = config["configurable"] | saved["configurable"]
    ids = ["ref_0000000000000001"]
    message = ToolMessage(content="Source", tool_call_id="call", artifact={"evidence_ids": ids})
    await saver.aput_writes(
        {"configurable": coordinate}, [("messages", [message, ForeignThing("x")])], "task", "node"
    )
    with blocked_checkpoint_types() as blocked:
        loaded = await saver.aget_tuple(saved)
    [(_, channel, (result, foreign))] = loaded.pending_writes
    assert channel == "messages" and result.artifact["evidence_ids"] == ids
    assert not isinstance(foreign, ForeignThing)
    assert blocked == [(ForeignThing.__module__, "ForeignThing")]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["checkpoint", "writes"])
async def test_every_checkpoint_write_requires_the_current_claim(running, operation):
    handle, store, engine, claim = running
    saver = handle.saver()
    config = claim_config(claim)
    saved = await saver.aput(config, empty_checkpoint(), {}, {})
    coordinate = config["configurable"] | saved["configurable"]
    assert CHECKPOINT_CLAIM not in (await saver.aget_tuple(saved)).metadata

    async def write(values):
        if operation == "checkpoint":
            await saver.aput({"configurable": values}, empty_checkpoint(), {}, {})
        else:
            await saver.aput_writes({"configurable": values}, [("example", "ok")], "task", "node")

    with pytest.raises(RunAttemptFenced):
        await write(coordinate | {"thread_id": "other-thread"})
    for bad in (
        None, (), CheckpointClaim("other", claim.run_id, 1),
        CheckpointClaim("default", "other", 1), CheckpointClaim("default", claim.run_id, 2),
    ):
        with pytest.raises(RunAttemptFenced):
            await write(coordinate | {CHECKPOINT_CLAIM: bad})
    assert await _counts(engine, claim.run_id) == (1, 1, 0, 0)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE runs SET cancel_requested=true WHERE run_id=:id"), {"id": claim.run_id})
    await write(coordinate)
    assert await _counts(engine, claim.run_id) == ((1, 2, 0, 0) if operation == "checkpoint" else (1, 1, 1, 0))
    assert await store.amark_cancelled(claim.run_id, reason="client_requested_cancel", fence_attempt=claim.attempt)
    with pytest.raises(RunAttemptFenced):
        await write(coordinate)
    await store.adelete(claim.run_id)
    with pytest.raises(RunAttemptFenced):
        await write(coordinate)
    assert await _counts(engine, claim.run_id) == (0, 0, 0, 0)


def _graph(handle, chat):
    return build_kernel_agent(
        build_tool_chat_model(chat), tools=[echo_tool], system_prompt="Example",
        interrupt_on=gate_table("balanced"), checkpointer=handle.saver(), tool_budget=True,
        context_keep_messages=20, turn_middleware=_declared_turn_middleware(), todo_texts=KERNEL_TODO_TEXTS,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("remove", [False, True])
async def test_late_worker_cannot_rewind_or_recreate_the_checkpoint_after_takeover(running, remove):
    handle, store, engine, claim = running
    successor = CheckpointerHandle(database_url=URL, max_connections=1)
    await successor.aopen(set_up=False)
    blocked, resume = asyncio.Event(), asyncio.Event()

    async def slow(messages, **kwargs):
        blocked.set()
        await resume.wait()
        return _text_turn("Stale answer")

    replies = iter([_tool_call_turn("call_one", "echo_tool", {"text": "example"}), _text_turn("New answer")])

    async def fast(messages, **kwargs):
        return next(replies)

    task = asyncio.create_task(_graph(handle, slow).ainvoke(
        _user_input("Example"), claim_config(claim), context=limited(30)(), durability=CHECKPOINT_DURABILITY,
    ))
    try:
        await asyncio.wait_for(blocked.wait(), 5)
        rid = claim.run_id

        async def take_over():
            return await store.aclaim_for_execution(rid, "default", allow_takeover=True, workflow_contracts=CONTRACTS)

        assert await take_over() is None
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE runs SET lease_until=0 WHERE run_id=:id"), {"id": rid})
        current = await take_over()
        assert current and current.attempt == claim.attempt + 1
        graph = _graph(successor, fast)
        await graph.ainvoke(None, claim_config(current), context=limited(30)(), durability=CHECKPOINT_DURABILITY)
        before = await graph.aget_state(claim_config(current))
        assert before.values["messages"][-1].content == "New answer"
        assert before.values["messages"][-2].type == "tool"
        if remove:
            assert await store.acomplete(rid, {"answer": "New answer"}, fence_attempt=current.attempt)
            await store.adelete(rid)
            assert await _counts(engine, rid) == (0, 0, 0, 0)
        resume.set()
        with pytest.raises(RunAttemptFenced):
            await asyncio.wait_for(task, 5)
        assert not await store.acomplete(rid, {"answer": "Stale answer"}, fence_attempt=claim.attempt)
        if remove:
            assert await _counts(engine, rid) == (0, 0, 0, 0)
        else:
            after = await graph.aget_state(claim_config(current))
            assert after.config == before.config and after.values["messages"] == before.values["messages"]
    finally:
        resume.set()
        await asyncio.gather(task, return_exceptions=True)
        await successor.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["inqtrix_app", ""])
async def test_claim_lock_and_library_write_share_one_transaction(running, monkeypatch, role):
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    _, store, engine, claim = running
    rid = claim.run_id
    handle = CheckpointerHandle(database_url=URL, max_connections=1, app_role=role)
    await handle.aopen(set_up=False)
    saver = handle.saver()
    written = asyncio.Event()
    release = asyncio.Event()
    original = AsyncPostgresSaver.aput
    async with saver.conn.connection() as conn:
        prior = await (await conn.execute("SELECT current_user, pg_backend_pid()")).fetchone()

    observed = []
    execute = type(conn).execute

    async def observe_scope(connection, query, *args, **kwargs):
        if connection is conn and "FROM runs " in str(query):
            scope = await execute(conn, "SELECT current_user, current_setting('inqtrix.tenant_id', true)")
            observed.append(await scope.fetchone())
        return await execute(connection, query, *args, **kwargs)

    monkeypatch.setattr(type(conn), "execute", observe_scope)

    async def hold_write(writer, *args, **kwargs):
        config = await original(writer, *args, **kwargs)
        assert writer.conn is conn
        current = await (await conn.execute("SELECT current_user, pg_backend_pid()")).fetchone()
        assert current == prior
        written.set()
        await release.wait()
        return config

    monkeypatch.setattr(AsyncPostgresSaver, "aput", hold_write)
    async with engine.begin() as db:
        await db.execute(text("UPDATE runs SET lease_until=0 WHERE run_id=:id"), {"id": rid})
    pending = asyncio.create_task(saver.aput(claim_config(claim), empty_checkpoint(), {}, {}))
    taking = None
    try:
        async with asyncio.timeout(8):
            await written.wait()
            assert observed == [(role or prior[0], "default")]
            assert await _counts(engine, rid) == (1, 0, 0, 0)
            assert not await store.arenew_leases("default", {rid: claim.attempt})
            taking = asyncio.create_task(store.aclaim_for_execution(
                rid, "default", allow_takeover=True, workflow_contracts=CONTRACTS,
            ))
            async with engine.connect() as db:
                while not await db.scalar(text(
                    "SELECT EXISTS(SELECT FROM pg_stat_activity WHERE :pid = ANY(pg_blocking_pids(pid)))"
                ), {"pid": prior[1]}):
                    assert not taking.done()
                    await asyncio.sleep(0.01)
            release.set()
            await pending
            new = await taking
            assert new and new.attempt == claim.attempt + 1
            assert await _counts(engine, rid) == (1, 1, 0, 0)
            assert await store.arenew_leases("default", {rid: new.attempt}) == {rid}
    finally:
        release.set()
        await asyncio.gather(pending, *([taking] if taking else []), return_exceptions=True)
        await handle.aclose()


@pytest.mark.asyncio
async def test_cancelled_checkpoint_rolls_back_and_releases_the_connection(running, monkeypatch):
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    handle, store, engine, claim = running
    original = AsyncPostgresSaver.aput
    started = asyncio.Event()

    async def abort_after_sql(writer, *args, **kwargs):
        await original(writer, *args, **kwargs)
        started.set()
        await asyncio.Event().wait()

    with monkeypatch.context() as patch:
        patch.setattr(AsyncPostgresSaver, "aput", abort_after_sql)
        writing = asyncio.create_task(handle.saver().aput(claim_config(claim), empty_checkpoint(), {}, {}))
        try:
            await asyncio.wait_for(started.wait(), 5)
        finally:
            writing.cancel()
            with pytest.raises(asyncio.CancelledError):
                await writing
    assert await _counts(engine, claim.run_id) == (1, 0, 0, 0)
    assert await store.arenew_leases("default", {claim.run_id: claim.attempt}) == {claim.run_id}
    await handle.saver().aput(claim_config(claim), empty_checkpoint(), {}, {})
    stats = handle.saver().conn.get_stats()
    assert stats["pool_available"] == stats["pool_size"]
