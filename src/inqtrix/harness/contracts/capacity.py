"""Admission of a single provider request on the owning process loop."""

from __future__ import annotations

import hashlib
from urllib.parse import urlsplit
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from typing import Callable, Literal, Protocol


class TierLane(StrEnum):
    """Continue admitted work before opening new roots in weighted lanes."""

    CONTINUATION = "continuation"
    INTERACTIVE = "interactive"
    STANDARD = "standard"
    HEAVY = "heavy"


class CapacityClass(IntEnum):
    ANSWER = 0
    REVIEW = 1
    EXPLORATION = 2
    INDEXING = 3


# When indexing and foreground work compete, let at most nine foreground
# requests pass before serving the oldest indexing request.
INDEXING_INTERVAL = 10


@dataclass(frozen=True, slots=True)
class CapacityKey:
    provider: str
    deployment: str

    @classmethod
    def foundry(cls, endpoint: str, agent: str) -> CapacityKey:
        """Scope a named agent to its project without keeping endpoint or credential data."""
        url = urlsplit(endpoint)
        identity = f"{url.hostname}:{url.port}{url.path.rstrip('/')}"
        return cls("AzureFoundryWebSearch", hashlib.sha256(identity.encode()).hexdigest() + "/" + agent)


@dataclass(frozen=True, slots=True)
class CapacityLimits:
    """Optional independent ceilings. An absent ceiling leaves that resource unrestricted."""

    max_concurrent: int | None = None
    requests_per_minute: int | None = None

    def __post_init__(self) -> None:
        for value in (self.max_concurrent, self.requests_per_minute):
            if value is not None and (type(value) is not int or value < 1):
                raise ValueError("Provider capacity limits must be positive integers.")


@dataclass(frozen=True, slots=True)
class CapacityGrant:
    key: CapacityKey
    ticket: str
    waited_seconds: float


class CapacityTimeout(Exception):
    """The request exhausted its waiting allowance without sending anything."""


CapacityWait = Callable[[Literal["cooldown", "concurrency", "rate", "queue"], int | None], None]


class CapacityGate(Protocol):
    """A cancelled acquisition must leave neither a waiter nor an active grant."""

    async def acquire(
        self, key: CapacityKey, cls: CapacityClass, *, wait_seconds: float, on_wait: CapacityWait | None = None,
    ) -> CapacityGrant: ...

    async def release(self, grant: CapacityGrant, *, sent: bool = True) -> None: ...

    async def cooldown(self, key: CapacityKey, *, seconds: float) -> None: ...


class CapacityFallback(CapacityGate, Protocol):
    """State the owner needs to carry across a change of backend."""

    def observe(self, grant: CapacityGrant, cls: CapacityClass) -> None: ...

    def busy(self, key: CapacityKey) -> bool: ...

    async def wait_available(self, key: CapacityKey, cls: CapacityClass, on_wait: CapacityWait | None = None) -> bool: ...
