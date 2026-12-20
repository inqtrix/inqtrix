"""The Postgres checkpointer opens on the process loop and serves the kernel's threads.

``AsyncPostgresSaver`` reads the running loop in its constructor, so the process
owner opens it on its loop. Until the kernel runs on that loop, it uses the
saver's sync methods from a thread of the transition lane: LangGraph hands
each call to the saver's loop, and the context of the calling thread goes with
it, so a blocked checkpoint type still reaches the kernel's collector.
"""

from __future__ import annotations

import asyncio
import os

import pytest

pytest.importorskip("langgraph.checkpoint.postgres")

from inqtrix import aio
from inqtrix.runs.checkpointing import CheckpointerHandle
from inqtrix.storage.migrate import run_migrations
from tests.storage.test_checkpoint_ownership_postgres import claim_config, running_attempt
from tests._process_loop import run_on_configured_loop
from tests.agents.test_checkpoint_types import ForeignThing, _put_and_load

TEST_DATABASE_URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")

pytestmark = pytest.mark.postgres


def test_a_lane_thread_uses_the_saver_the_process_loop_opened() -> None:
    run_migrations(TEST_DATABASE_URL)

    async def scenario() -> dict[str, object]:
        async with running_attempt() as (handle, store, _, claim):
            config = claim_config(claim)
            saver = handle.saver()
            value, blocked = await aio.run_legacy_segment(lambda: _put_and_load(saver, config))
            stored = await saver.aget_tuple(config)
            assert await store.acomplete(claim.run_id, {"answer": "done"}, fence_attempt=claim.attempt)
            await aio.run_legacy_segment(lambda: handle.delete_thread_strict(claim.run_id))
            return {
                "on_this_loop": saver.loop is asyncio.get_running_loop(),
                "pool_size": saver.conn.max_size,
                "built": isinstance(value, ForeignThing),
                "blocked": blocked,
                "stored": stored is not None,
                "after_delete": await saver.aget_tuple(config),
            }

    outcome = run_on_configured_loop(scenario())

    assert outcome == {
        "on_this_loop": True,
        "pool_size": 2,
        "built": False,
        "blocked": [("tests.agents.test_checkpoint_types", "ForeignThing")],
        "stored": True,
        "after_delete": None,
    }


def test_the_table_setup_leaves_no_connection_in_the_pool() -> None:
    """The setup closes its connection; the pool opens none until the saver is used.

    Through the pool, the setup connection stayed there unused until the pool
    shrank it at its second check after ``max_idle``: some twenty minutes of a
    server connection in a process that may never use the saver again.
    """

    async def scenario() -> dict[str, int]:
        handle = CheckpointerHandle(database_url=TEST_DATABASE_URL, max_connections=2)
        await handle.aopen()
        try:
            stats = handle.saver().conn.get_stats()
            return {"pool_size": stats["pool_size"], "connections_num": stats.get("connections_num", 0)}
        finally:
            await handle.aclose()

    assert run_on_configured_loop(scenario()) == {"pool_size": 0, "connections_num": 0}
