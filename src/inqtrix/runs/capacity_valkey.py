"""Cross-process admission for physical provider calls, with one listener per process."""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import math
from collections.abc import Mapping
from time import monotonic
from typing import Any
from uuid import uuid4

from inqtrix.harness.contracts.capacity import (
    INDEXING_INTERVAL, CapacityClass, CapacityFallback, CapacityGrant, CapacityKey, CapacityLimits, CapacityTimeout, CapacityWait,
)

log = logging.getLogger(__name__)

_CHANNEL = "inqtrix:capacity:wake"

# Tickets stay in the same lease set from enqueue to release. Renew only
# existing tickets, so a delayed heartbeat cannot recreate a released slot.
# All keys of one operation have the same cluster hash tag.
_ADMIT = """
local leases, active, pause, starts, sequence, streak = unpack(KEYS)
local action, ticket, channel = ARGV[1], ARGV[2], ARGV[3]
local ttl, slots, rpm, interval = tonumber(ARGV[4]), tonumber(ARGV[5]), tonumber(ARGV[6]), tonumber(ARGV[7])
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)

local function remove(id)
    redis.call('ZREM', leases, id)
    redis.call('SREM', active, id)
    for i = 7, #KEYS do redis.call('ZREM', KEYS[i], id) end
end
for _, dead in ipairs(redis.call('ZRANGEBYSCORE', leases, '-inf', now)) do remove(dead) end
if action ~= 'take' then
    remove(ticket)
    if action == 'cancel' then redis.call('ZREM', starts, ticket) end
else
    if redis.call('SISMEMBER', active, ticket) == 1 then return 0 end
    local queue = KEYS[7 + tonumber(ARGV[8])]
    if not redis.call('ZSCORE', queue, ticket) then
        redis.call('ZADD', queue, redis.call('INCR', sequence), ticket)
    end
    redis.call('ZADD', leases, now + ttl, ticket)
end
local index = KEYS[#KEYS]
local function head()
    if tonumber(redis.call('GET', streak) or '0') >= interval - 1 then
        local oldest = redis.call('ZRANGE', index, 0, 0)[1]
        if oldest then return oldest end
    end
    for i = 7, #KEYS do
        local oldest = redis.call('ZRANGE', KEYS[i], 0, 0)[1]
        if oldest then return oldest end
    end
end
local function delay()
    local wait = redis.call('PTTL', pause)
    if wait > 0 then return wait, "cooldown" end
    if slots > 0 and redis.call('SCARD', active) >= slots then return -1, "concurrency", slots end
    if rpm > 0 then
        redis.call('ZREMRANGEBYSCORE', starts, '-inf', now - 60000)
        if redis.call('ZCARD', starts) >= rpm then
            return tonumber(redis.call('ZRANGE', starts, 0, 0, 'WITHSCORES')[2]) + 60000 - now, "rate", rpm
        end
    end
    return 0
end

local first = head()
local wait, cause, bound = delay()
if action == 'take' and first == ticket and wait == 0 then
    local queue = KEYS[7 + tonumber(ARGV[8])]
    redis.call('ZREM', queue, ticket)
    if queue == index or redis.call('ZCARD', index) == 0 then
        redis.call('DEL', streak)
    else
        redis.call('INCR', streak)
    end
    redis.call('SADD', active, ticket)
    if rpm > 0 then
        redis.call('ZADD', starts, now, ticket)
        redis.call('PEXPIRE', starts, 60000)
    end
    first = head()
    if first and delay() == 0 then redis.call('PUBLISH', channel, first) end
    return {0, "", false}
end
if not first then redis.call('DEL', sequence, streak) end
if action ~= 'take' or wait == 0 then
    if first and wait == 0 then redis.call('PUBLISH', channel, first) end
    return {-1, "queue", false}
end
return {wait, cause, bound or false}
"""

_RENEW = """
local t = redis.call('TIME')
local until_ms = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000) + tonumber(ARGV[1])
for i = 2, #ARGV do redis.call('ZADD', KEYS[1], 'XX', until_ms, ARGV[i]) end
"""

_COOLDOWN = """
if redis.call('PTTL', KEYS[1]) < tonumber(ARGV[1]) then
    redis.call('SET', KEYS[1], '1', 'PX', ARGV[1])
end
"""


class ValkeyCapacityGate:
    """The owner supplies a decoding async client and closes it after the gate.

    Each process renews its live ticket set together. No waiting request
    needs to keep a connection checked out. A notification is only a hint:
    the admission script decides again after a wake or a lost notification.
    """

    def __init__(
        self, client: Any, limits: Mapping[CapacityKey, CapacityLimits], *,
        fallback: CapacityFallback, lease_seconds: float = 30.0,
    ) -> None:
        from valkey.exceptions import ConnectionError, TimeoutError as ValkeyTimeout

        self._outages = (ConnectionError, ValkeyTimeout, OSError)
        self._client = client
        self._limits = dict(limits)
        # Observe this process's grants for handoff. The local queue
        # only decides admission in an outage and while draining it.
        self._fallback = fallback
        self._local: dict[CapacityKey, set[str]] = {}
        self._local_until: dict[CapacityKey, float] = {}
        self._lease_ms = math.ceil(lease_seconds * 1000)
        if self._lease_ms <= 0:
            raise ValueError("A capacity lease must be positive.")
        self._tickets: dict[CapacityKey, set[str]] = {}
        self._waiting: dict[str, asyncio.Event] = {}
        self._heartbeat: asyncio.Task[None] | None = None
        self._reader: asyncio.Task[None] | None = None
        self.degraded = False

    @staticmethod
    def keys(key: CapacityKey) -> tuple[str, ...]:
        identity = json.dumps([key.provider, key.deployment]).encode()
        prefix = "inqtrix:capacity:{" + hashlib.sha256(identity).hexdigest() + "}:"
        return tuple(prefix + field for field in (
            "leases", "active", "pause", "starts", "sequence", "streak", *(cls.name for cls in CapacityClass),
        ))

    def _status(self, degraded: bool) -> None:
        if degraded == self.degraded:
            return
        self.degraded = degraded
        if degraded:
            log.warning("Valkey unavailable. Provider limits apply only to the local process.")
        else:
            log.info("Valkey provider admission restored.")

    async def _renew(self) -> None:
        while self._tickets:
            await asyncio.sleep(self._lease_ms / 3000)
            try:
                for key in list(self._tickets):
                    if ids := self._tickets.get(key):
                        await self._client.eval(_RENEW, 1, self.keys(key)[0], self._lease_ms, *ids)
            except self._outages:
                self._status(True)

    async def _listen(self) -> None:
        warned = False
        while self._waiting:
            try:
                async with self._client.pubsub() as reader:
                    await reader.subscribe(_CHANNEL)
                    while self._waiting:
                        msg = await reader.get_message(ignore_subscribe_messages=True, timeout=1)
                        if msg:
                            warned = False
                        if msg and (signal := self._waiting.get(msg["data"])):
                            signal.set()
            except self._outages:
                if not warned:
                    log.warning("Provider wake notifications unavailable. Waiting requests will recheck capacity.")
                    warned = True
                await asyncio.sleep(1)

    async def _step(self, action: str, key: CapacityKey, ticket: str, cls: CapacityClass) -> list[Any]:
        keys = self.keys(key)
        limits = self._limits[key]
        return await self._client.eval(
            _ADMIT, len(keys), *keys, action, ticket, _CHANNEL, self._lease_ms,
            limits.max_concurrent or 0, limits.requests_per_minute or 0, INDEXING_INTERVAL, int(cls),
        )

    def _transition(self, key: CapacityKey) -> bool:
        """A local grant is invisible to the broker until its slot and rate window expire."""
        if key not in self._local and self._local_until.get(key, 0) <= monotonic():
            self._local_until.pop(key, None)
            return False
        return self._fallback.busy(key)

    async def acquire(
        self, key: CapacityKey, cls: CapacityClass, *, wait_seconds: float, on_wait: CapacityWait | None = None,
    ) -> CapacityGrant:
        if wait_seconds <= 0:
            raise CapacityTimeout
        start = monotonic()
        waited_locally = False
        try:
            async with asyncio.timeout(wait_seconds):
                while True:
                    try:
                        return await self._remote(key, cls, start, waited_locally, on_wait)
                    except self._outages:
                        self._status(True)
                    if await self._fallback.wait_available(key, cls, on_wait):
                        waited_locally = True
                        # A different worker may have imposed a cooldown while
                        # this process was offline. Re-evaluate on every wake.
                        continue
                    grant = CapacityGrant(key, uuid4().hex, monotonic() - start)
                    if limits := self._limits.get(key):
                        self._local.setdefault(key, set()).add(grant.ticket)
                        if limits.requests_per_minute:
                            self._local_until[key] = max(self._local_until.get(key, 0), monotonic() + 60)
                    self._fallback.observe(grant, cls)
                    return grant
        except TimeoutError as exc:
            raise CapacityTimeout from exc

    async def _remote(self, key: CapacityKey, cls: CapacityClass, start: float, waited: bool, on_wait: CapacityWait | None) -> CapacityGrant:
        ticket = uuid4().hex
        signal = asyncio.Event()
        if key in self._limits:
            self._tickets.setdefault(key, set()).add(ticket)
            if self._heartbeat is None or self._heartbeat.done():
                self._heartbeat = asyncio.create_task(
                    self._renew(), name="provider-lease-renewal", context=contextvars.Context(),
                )
        granted = False
        try:
            while True:
                signal.clear()
                if key in self._limits:
                    pause, cause, bound = await self._step("take", key, ticket, cls)
                else:
                    # Even an otherwise unrestricted deployment shares a throttle.
                    cause, bound = "cooldown", None
                    pause = max(0, await self._client.pttl(self.keys(key)[2]))
                if pause == 0 and self._transition(key):
                    # Only during recovery: give back the unsent grant before
                    # waiting for a slot held while the broker was offline.
                    if key in self._limits:
                        await self._step("cancel", key, ticket, cls)
                    waited = True
                    await self._fallback.wait_available(key, cls, on_wait)
                    continue
                self._status(False)
                if pause == 0:
                    grant = CapacityGrant(key, ticket, monotonic() - start if waited else 0.0)
                    self._fallback.observe(grant, cls)
                    granted = True
                    return grant
                waited = True
                if on_wait:
                    on_wait(cause, bound)
                if key not in self._limits:
                    await asyncio.sleep(pause / 1000)
                    continue
                self._waiting[ticket] = signal
                if self._reader is None or self._reader.done():
                    self._reader = asyncio.create_task(
                        self._listen(), name="provider-capacity-wakes", context=contextvars.Context(),
                    )
                try:
                    async with asyncio.timeout(min(1.0, pause / 1000) if pause > 0 else 1.0):
                        await signal.wait()
                except TimeoutError:
                    continue
        finally:
            self._waiting.pop(ticket, None)
            if not granted and key in self._limits:
                await asyncio.shield(self._drop(key, ticket, sent=False))

    async def _drop(self, key: CapacityKey, ticket: str, *, sent: bool) -> None:
        """Atomically drop either side of the wait-to-grant handoff."""
        ids = self._tickets.get(key)
        if not ids or ticket not in ids:
            return
        ids.remove(ticket)
        if not ids:
            del self._tickets[key]
        try:
            await self._step("release" if sent else "cancel", key, ticket, CapacityClass.ANSWER)
        except self._outages:
            self._status(True)

    async def release(self, grant: CapacityGrant, *, sent: bool = True) -> None:
        await self._fallback.release(grant, sent=sent)
        if grant.ticket in self._tickets.get(grant.key, ()):
            await self._drop(grant.key, grant.ticket, sent=sent)
        elif local := self._local.get(grant.key):
            local.discard(grant.ticket)
            if not local:
                del self._local[grant.key]

    async def cooldown(self, key: CapacityKey, *, seconds: float) -> None:
        if seconds <= 0:
            return
        await self._fallback.cooldown(key, seconds=seconds)
        self._local_until[key] = max(self._local_until.get(key, 0), monotonic() + seconds)
        try:
            await self._client.eval(_COOLDOWN, 1, self.keys(key)[2], math.ceil(seconds * 1000))
        except self._outages:
            self._status(True)

    async def aclose(self) -> None:
        """Stop the two process tasks. Outstanding leases then age out on the server."""
        tasks = [task for task in (self._heartbeat, self._reader) if task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks)
