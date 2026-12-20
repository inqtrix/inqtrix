"""Admission limits cover each deployment and release on cancellation."""

import asyncio

import pytest

from inqtrix.harness import InMemoryCapacityGate
from inqtrix.harness import capacity
from inqtrix.harness.contracts.capacity import (
    CapacityClass as C, CapacityKey, CapacityLimits, CapacityTimeout,
)

KEY = CapacityKey("provider", "chat")


async def acquire(gate, cls=C.EXPLORATION, *, key=KEY, seconds=2):
    return await gate.acquire(key, cls, wait_seconds=seconds)


@pytest.mark.asyncio
async def test_two_slots_an_independent_deployment_and_an_unlimited_default():
    other = CapacityKey(KEY.provider, "search")
    gate = InMemoryCapacityGate({KEY: CapacityLimits(max_concurrent=2)})
    first, second = await acquire(gate), await acquire(gate)
    others = [await acquire(gate, key=other) for _ in range(10)]
    with pytest.raises(CapacityTimeout):
        await acquire(gate, seconds=0.01)
    await gate.release(first)
    third = await acquire(gate)
    await gate.release(first)
    with pytest.raises(CapacityTimeout):
        await acquire(gate, seconds=0.01)
    for grant in [second, third, *others]:
        await gate.release(grant)


@pytest.mark.asyncio
async def test_waiters_keep_priority_and_fifo_within_their_class():
    gate = InMemoryCapacityGate({KEY: CapacityLimits(max_concurrent=1)})
    first = await acquire(gate)
    order = []

    async def work(cls, name):
        grant = await acquire(gate, cls)
        order.append(name)
        await gate.release(grant)

    tasks = [asyncio.create_task(work(cls, name)) for cls, name in (
        (C.INDEXING, "index"), (C.REVIEW, "review"), (C.EXPLORATION, "explore"),
        (C.ANSWER, "a"), (C.ANSWER, "b"),
    )]
    await asyncio.sleep(0)
    await gate.release(first)
    await asyncio.gather(*tasks)
    assert order == ["a", "b", "review", "explore", "index"]


@pytest.mark.asyncio
async def test_a_waiting_indexer_gets_one_of_ten_contested_grants():
    gate = InMemoryCapacityGate({KEY: CapacityLimits(max_concurrent=1)})
    held = await acquire(gate)
    order = []

    async def work(cls):
        grant = await acquire(gate, cls)
        order.append(cls)
        await gate.release(grant)

    tasks = [asyncio.create_task(work(c)) for c in [C.INDEXING] + [C.ANSWER] * 11]
    await asyncio.sleep(0)
    await gate.release(held)
    await asyncio.gather(*tasks)
    assert order == [C.ANSWER] * 9 + [C.INDEXING] + [C.ANSWER] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("already_granted", [False, True])
async def test_cancel_before_or_during_handoff_leaves_no_slot_behind(already_granted):
    gate = InMemoryCapacityGate({KEY: CapacityLimits(max_concurrent=1)})
    held = await acquire(gate)
    waiting = asyncio.create_task(acquire(gate))
    await asyncio.sleep(0)
    assert not waiting.done()
    if already_granted:
        await gate.release(held)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    if not already_granted:
        await gate.release(held)
    await gate.release(await acquire(gate))


@pytest.mark.asyncio
async def test_releasing_a_slot_does_not_restore_the_minute_allowance(monkeypatch):
    now = 0.0
    monkeypatch.setattr(capacity, "monotonic", lambda: now)
    gate = InMemoryCapacityGate({KEY: CapacityLimits(requests_per_minute=1)})
    await gate.release(await acquire(gate))
    now = 59.0
    with pytest.raises(CapacityTimeout):
        await acquire(gate, seconds=0.01)
    now = 60.0
    await gate.release(await acquire(gate))


@pytest.mark.asyncio
async def test_cooldown_without_config_is_shared_and_never_shortened():
    gate = InMemoryCapacityGate({})
    await gate.cooldown(KEY, seconds=0.08)
    await gate.cooldown(KEY, seconds=0.001)
    with pytest.raises(CapacityTimeout):
        await acquire(gate, seconds=0.01)
    other = await acquire(gate, key=CapacityKey("other", KEY.deployment))
    assert other.waited_seconds == 0
    await gate.release(other)
    grant = await acquire(gate)
    assert grant.waited_seconds > 0
    await gate.release(grant)


@pytest.mark.parametrize("limit", [0, -1, True, 2.5])
def test_limits_must_be_positive_whole_numbers(limit):
    with pytest.raises(ValueError):
        CapacityLimits(max_concurrent=limit)
    with pytest.raises(ValueError):
        CapacityLimits(requests_per_minute=limit)
