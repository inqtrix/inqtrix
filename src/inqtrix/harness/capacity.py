"""One local admission queue per provider deployment, confined to its event loop."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from time import monotonic
from uuid import uuid4
from weakref import WeakKeyDictionary
from contextlib import contextmanager

from inqtrix.harness.contracts.capacity import (
    INDEXING_INTERVAL, CapacityGate, CapacityClass, CapacityGrant, CapacityKey, CapacityLimits, CapacityTimeout, CapacityWait,
)


@dataclass
class _Queue:
    limits: CapacityLimits
    active: set[str] = field(default_factory=set)
    starts: OrderedDict[str, float] = field(default_factory=OrderedDict)
    paused_until: float = 0.0
    foreground: int = 0
    waiting: dict[CapacityClass, dict[asyncio.Event, None]] = field(
        default_factory=lambda: {cls: {} for cls in CapacityClass}
    )

    def head(self) -> asyncio.Event | None:
        if self.foreground >= INDEXING_INTERVAL - 1 and self.waiting[CapacityClass.INDEXING]:
            return next(iter(self.waiting[CapacityClass.INDEXING]))
        return next((next(iter(queue)) for queue in self.waiting.values() if queue), None)

    def wake(self) -> None:
        if (head := self.head()) is not None:
            head.set()

    def expire(self, now: float) -> None:
        while self.starts and next(iter(self.starts.values())) <= now - 60:
            self.starts.popitem(last=False)

    def delay(self, now: float, on_wait: CapacityWait | None = None) -> float | None:
        """Share the exact blocking condition with the observer on the same admission decision."""
        if self.paused_until > now:
            if on_wait:
                on_wait("cooldown", None)
            return self.paused_until - now
        if self.limits.max_concurrent is not None and len(self.active) >= self.limits.max_concurrent:
            if on_wait:
                on_wait("concurrency", self.limits.max_concurrent)
            return None
        if limit := self.limits.requests_per_minute:
            self.expire(now)
            if len(self.starts) >= limit:
                if on_wait:
                    on_wait("rate", limit)
                return next(iter(self.starts.values())) + 60 - now
        return 0

    def admit(self, cls: CapacityClass, ticket: str, now: float) -> None:
        if self.limits.max_concurrent:
            self.active.add(ticket)
        if self.limits.requests_per_minute:
            self.expire(now)
            self.starts[ticket] = now
        if cls is CapacityClass.INDEXING or not self.waiting[CapacityClass.INDEXING]:
            self.foreground = 0
        else:
            self.foreground += 1


class InMemoryCapacityGate:
    """Queue only contended work. No polling, timer or task survives the last waiter."""

    def __init__(self, limits: Mapping[CapacityKey, CapacityLimits]) -> None:
        self._queues = {key: _Queue(limit) for key, limit in limits.items()}

    def observe(self, grant: CapacityGrant, cls: CapacityClass) -> None:
        """Keep already admitted work visible to a local takeover without acquiring again."""
        if queue := self._queues.get(grant.key):
            queue.admit(cls, grant.ticket, monotonic())
            queue.wake()

    def busy(self, key: CapacityKey) -> bool:
        """Whether a switch back would reuse capacity still held by this process."""
        queue = self._queues.get(key)
        return queue is not None and queue.delay(monotonic()) != 0

    async def wait_available(self, key: CapacityKey, cls: CapacityClass, on_wait: CapacityWait | None = None) -> bool:
        """Wait for an earlier grant or pause to clear without taking a second slot."""
        queue = self._queues.get(key)
        if queue is None:
            return False
        signal = asyncio.Event()
        waiting = queue.waiting[cls]
        waiting[signal] = None
        waited = False
        try:
            while True:
                signal.clear()
                delay = queue.delay(monotonic(), on_wait)
                if queue.head() is not signal:
                    if delay == 0 and on_wait:
                        on_wait("queue", None)
                    delay = None
                if delay == 0:
                    return waited
                waited = True
                try:
                    async with asyncio.timeout(delay):
                        await signal.wait()
                except TimeoutError:
                    continue
        finally:
            del waiting[signal]
            queue.wake()

    async def acquire(
        self, key: CapacityKey, cls: CapacityClass, *, wait_seconds: float, on_wait: CapacityWait | None = None,
    ) -> CapacityGrant:
        if wait_seconds <= 0:
            raise CapacityTimeout
        started = monotonic()
        try:
            async with asyncio.timeout(wait_seconds):
                waited = await self.wait_available(key, cls, on_wait)
        except TimeoutError as exc:
            raise CapacityTimeout from exc
        grant = CapacityGrant(key, uuid4().hex, monotonic() - started if waited else 0.0)
        self.observe(grant, cls)
        return grant

    async def release(self, grant: CapacityGrant, *, sent: bool = True) -> None:
        queue = self._queues.get(grant.key)
        if queue is None:
            return
        returned = not sent and queue.starts.pop(grant.ticket, None) is not None
        if returned or grant.ticket in queue.active:
            queue.active.discard(grant.ticket)
            queue.wake()

    async def cooldown(self, key: CapacityKey, *, seconds: float) -> None:
        queue = self._queues.setdefault(key, _Queue(CapacityLimits()))
        queue.paused_until = max(queue.paused_until, monotonic() + seconds)


_gates: WeakKeyDictionary[asyncio.AbstractEventLoop, CapacityGate] = WeakKeyDictionary()


def process_capacity() -> CapacityGate:
    """Standalone library calls on one loop also share provider cooldowns."""
    loop = asyncio.get_running_loop()
    if loop not in _gates:
        _gates[loop] = InMemoryCapacityGate({})
    return _gates[loop]


@contextmanager
def install_capacity(gate: CapacityGate):
    """Keep admission available to all jobs on the serving loop, including thread callbacks."""
    loop = asyncio.get_running_loop()
    previous = _gates.get(loop)
    _gates[loop] = gate
    try:
        yield
    finally:
        if previous is None:
            del _gates[loop]
        else:
            _gates[loop] = previous
