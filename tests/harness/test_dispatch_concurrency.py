"""Reads of one turn run side by side, writes of one segment run one after the other.

The write lock is the only scheduling rule of its own: a read takes no lock, a write
holds the segment's lock for its whole call, and a cancelled write gives the lock back.
"""

from __future__ import annotations

import asyncio

import pytest

from inqtrix.harness import dispatch
from inqtrix.harness.contracts.operations import Effect
from tests.harness.dispatch_probe import ProbeOut, catalog, completed, invocation, segment, spec


def _recording(events: list[str], *, pause: float = 0.05):
    async def handler(payload, call):
        events.append(f"{payload.text}+")
        await asyncio.sleep(pause)
        events.append(f"{payload.text}-")
        return completed(ProbeOut(text=payload.text))

    return handler


async def _run_pair(effect: Effect) -> list[str]:
    events: list[str] = []
    registry = catalog(spec("probe.call", _recording(events), effect=effect, idempotent=effect is Effect.READ))
    ctx = segment()
    await asyncio.gather(
        dispatch(registry, "probe.call", {"text": "a"}, invocation("probe.call", call_id="call_a"), ctx),
        dispatch(registry, "probe.call", {"text": "b"}, invocation("probe.call", call_id="call_b"), ctx),
    )
    return events


@pytest.mark.asyncio
async def test_two_reads_of_one_turn_overlap():
    events = await _run_pair(Effect.READ)

    assert events[:2] == ["a+", "b+"]


@pytest.mark.asyncio
async def test_two_writes_of_one_segment_run_one_after_the_other():
    events = await _run_pair(Effect.WRITE)

    assert events == ["a+", "a-", "b+", "b-"]


@pytest.mark.asyncio
async def test_a_cancelled_write_gives_the_lock_back():
    events: list[str] = []
    registry = catalog(spec("probe.call", _recording(events, pause=30), effect=Effect.WRITE, idempotent=False))
    ctx = segment()
    first = asyncio.create_task(dispatch(registry, "probe.call", {"text": "a"}, invocation("probe.call", call_id="call_a"), ctx))
    while "a+" not in events:
        await asyncio.sleep(0)

    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    quick = catalog(spec("probe.call", _recording(events, pause=0), effect=Effect.WRITE, idempotent=False))
    result = await asyncio.wait_for(
        dispatch(quick, "probe.call", {"text": "b"}, invocation("probe.call", call_id="call_b"), ctx), timeout=2
    )

    assert result.output == ProbeOut(text="b")
