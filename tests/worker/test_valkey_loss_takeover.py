"""What the broker answers when it lost a stream, on a real Valkey.

The broker keeps nothing on disk: after a restart it is empty, its streams and groups are gone. A read that was
blocking ends with an error reply of its own text, and an ack of an entry the broker lost is answered with nothing;
only a real server shows either. The takeover of a dead holder's job through its lease, which needs Postgres as well,
lives in ``tests/storage/test_valkey_loss_takeover_postgres.py``.
"""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest

# The worker builds its queue, and with it the client package, before its loop
# runs. These tests build theirs on a running loop, so the package comes in
# with this module, as the worker has it by the time its loop starts.
import valkey.asyncio  # noqa: F401

from inqtrix.runs.stream_queue import GroupCommandRefused
from inqtrix.runs.valkey_queue import ValkeyRunQueue

pytestmark = pytest.mark.valkey


def _queue(stream: str, consumer: str) -> ValkeyRunQueue:
    return ValkeyRunQueue(url=os.environ["INQTRIX_TEST_VALKEY_URL"], consumer=consumer, stream=stream)


@pytest.fixture
def stream() -> str:
    return f"inqtrix:test:{uuid.uuid4().hex}"


@pytest.mark.asyncio
async def test_ack_of_a_lost_entry_is_quiet(stream):
    """A job that ends after the broker lost its entry acks nothing and fails nothing, so a successor held behind it
    still starts; once the group is back, a heartbeat for the lost entry goes nowhere."""
    queue = _queue(stream, "worker-a")
    try:
        await queue.ensure_group()
        await queue.enqueue(run_id="run_1", tenant_id="default")
        (lost,) = await queue.claim_new(block_ms=100)
        await queue._client.delete(stream)

        await queue.ack(lost.message_id)
        assert await queue.ensure_group() is True
        await queue.heartbeat([lost.message_id])
        await queue.ack(lost.message_id)

        assert (await queue.group_info())["pending"] == 0
    finally:
        await queue.aclose()


@pytest.mark.asyncio
async def test_a_flush_during_a_blocking_read_recreates_the_group(stream):
    """A read that blocks while the broker loses the stream (deleting its key is what a flush does to it) ends with an
    error reply, whatever its text: the queue reports it as refused, so the loop creates the group again, from the
    stream's start."""
    queue = _queue(stream, "worker-a")
    try:
        await queue.ensure_group()
        reading = asyncio.create_task(queue.claim_new(block_ms=5_000))
        await asyncio.sleep(0.3)
        await queue._client.delete(stream)

        with pytest.raises(GroupCommandRefused):
            await asyncio.wait_for(reading, timeout=10)
        assert await queue.ensure_group() is True
        await queue.enqueue(run_id="run_after", tenant_id="default")
        assert [job.run_id for job in await queue.claim_new(block_ms=100)] == ["run_after"]
    finally:
        await queue.aclose()
