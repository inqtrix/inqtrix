"""Short-lived operational notices. Only aggregate changes leave the serving loop."""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import logging
import time
from collections import deque
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import Any, Literal, get_args
from uuid import uuid4
from weakref import WeakKeyDictionary

from pydantic import BaseModel, ConfigDict, Field

from inqtrix.harness.contracts.capacity import CapacityKey

log = logging.getLogger(__name__)
_STREAM = "inqtrix:capacity:events"
_HISTORY = 100
_DAY = 86400
# The queue histogram's first multi-second bucket, well above brief handoffs.
_SLOW_SECONDS = 5
_REPORT_INTERVAL = 60

Provider = Literal[
    "AzureOpenAI", "AzureFoundryWebSearch", "Anthropic", "Bedrock", "PerplexitySearch",
    "AzureOpenAIEmbeddings", "OpenAICompatibleEmbeddings", "CohereRerank",
]
Reason = Literal[
    "provider_throttled", "provider_quota", "provider_pause", "provider_rate", "provider_wait", "queue_wait", "queue_full", "chat_full", "pool_budget",
]
_HINTS: dict[Reason, str] = {
    "provider_throttled": "Check the provider's deployment quota and request rate.",
    "provider_quota": "Check the provider's billing and quota.",
    "provider_pause": "Check the upstream deployment quota and retry interval.",
    "provider_rate": "Check requests_per_minute in INQTRIX_PROVIDER_LIMITS and the provider quota.",
    "provider_wait": "Check INQTRIX_PROVIDER_LIMITS and upstream capacity before increasing parallelism.",
    "queue_wait": "Check worker availability and INQTRIX_WORKER_CONCURRENCY.",
    "queue_full": "Check worker throughput. RUN_QUEUE_MAX_SIZE only increases backlog space.",
    "chat_full": "Check API replica load and MAX_CONCURRENT.",
    "pool_budget": "Check INQTRIX_DATABASE_POOL_SIZE, INQTRIX_REINDEX_MAX_CONCURRENT and INQTRIX_DELETION_MAX_CONCURRENT.",
}


class _Notice(BaseModel):
    """Only these fields may cross from shared operational storage into the admin view."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    at: float
    source: str = Field(pattern=r"^(api|worker|library)-[a-f0-9]{8}$")
    reason: Reason
    state: Literal["warning", "summary", "recovered"]
    provider: Provider | None = None
    target: str | None = Field(pattern=r"^[a-f0-9]{12}$")
    count: int = Field(ge=1)
    limit: int | None
    seconds: float
    wait_seconds: float


@dataclass
class _Incident:
    start: float
    scheduled: bool = False
    last: float = 0
    limit: int | None = None
    count: int = 0
    longest: float = 0


class CapacityMonitor:
    """Group notices at the source. Silence alone is never evidence of recovery."""

    def __init__(self, service: str = "library", client: Any = None) -> None:
        self.source = service + "-" + uuid4().hex[:8]
        self._client = client
        self._open: dict[tuple[Reason, CapacityKey | None], _Incident] = {}
        self._recent: deque[_Notice] = deque(maxlen=_HISTORY)
        self._writer: asyncio.Task | None = None

    def refused(self, key: CapacityKey, *, permanent: bool) -> None:
        from inqtrix.observability.metrics_defs import active_metrics

        if not permanent and (metrics := active_metrics()) is not None:
            metrics.count_throttle(key.provider if key.provider in get_args(Provider) else "other")
        self.record("provider_quota" if permanent else "provider_throttled", key=key)

    def success(self, key: CapacityKey, *, admitted_at: float) -> None:
        for reason in ("provider_throttled", "provider_quota"):
            incident = self._open.get((reason, key))
            if incident is not None and admitted_at >= incident.last:
                self.record(reason, key=key, recovered=True)

    def queue_wait(self, seconds: float, *, limit: int) -> None:
        self.record("queue_wait", recovered=seconds < _SLOW_SECONDS, limit=limit, waited=seconds)

    @contextmanager
    def provider_wait(self, key: CapacityKey):
        """Arm one timer on actual contention. The gate supplies the cause, including changes while waiting."""
        timer = None
        started = time.monotonic()
        reason: Reason = "provider_wait"
        announced = None
        limit = None

        def overdue() -> None:
            nonlocal announced
            announced = reason
            self.record(reason, key=key, waited=time.monotonic() - started, limit=limit)

        def waiting(cause, bound):
            nonlocal reason, limit, timer
            reason = {"cooldown": "provider_pause", "rate": "provider_rate"}.get(cause, "provider_wait")
            limit = bound
            if timer is None:
                timer = asyncio.get_running_loop().call_later(_SLOW_SECONDS, overdue, context=contextvars.Context())

        try:
            yield waiting
        finally:
            if timer is not None:
                timer.cancel()
            if announced is not None and (incident := self._open.get((announced, key))):
                incident.longest = max(incident.longest, time.monotonic() - started)
        # Only a later, uncontended admission confirms recovery.
        if timer is None:
            for cause in ("provider_wait", "provider_rate", "provider_pause"):
                incident = self._open.get((cause, key))
                if incident is not None and started >= incident.last:
                    self.record(cause, key=key, recovered=True, limit=incident.limit)

    def record(
        self, reason: Reason, *, key: CapacityKey | None = None, recovered: bool = False,
        limit: int | None = None, waited: float = 0, already_logged: bool = False,
    ) -> None:
        """A warning, subsequent cumulative summaries, then a confirmed recovery."""
        group = (reason, key)
        incident = self._open.get(group)
        if recovered and incident is None:
            return
        if incident is None:
            incident = self._open[group] = _Incident(time.monotonic())
        if recovered:
            del self._open[group]
        else:
            incident.last = time.monotonic()
            incident.limit = limit
            incident.count += 1
            incident.longest = max(incident.longest, waited)
            if incident.count > 1:
                if not incident.scheduled:
                    incident.scheduled = True
                    asyncio.get_running_loop().call_later(
                        _REPORT_INTERVAL, self._summarize, group, incident, limit, context=contextvars.Context(),
                    )
                return
        self._emit(reason, key, incident, limit, recovered=recovered, already_logged=already_logged)

    def _summarize(self, group, incident: _Incident, limit: int | None) -> None:
        if self._open.get(group) is incident:
            incident.scheduled = False
            self._emit(*group, incident, limit)

    def _emit(
        self, reason: Reason, key: CapacityKey | None, incident: _Incident, limit: int | None,
        *, recovered: bool = False, already_logged: bool = False,
    ) -> None:
        target = None
        if key is not None:
            target = hashlib.sha256(f"{key.provider}\0{key.deployment}".encode()).hexdigest()[:12]
        notice = _Notice(
            at=time.time(), source=self.source, reason=reason, target=target, limit=limit,
            provider=key.provider if key and key.provider in get_args(Provider) else None,
            state="recovered" if recovered else "warning" if incident.count == 1 else "summary",
            count=incident.count, seconds=round(time.monotonic() - incident.start, 2), wait_seconds=round(incident.longest, 2),
        )
        if not already_logged:
            log.log(
                logging.INFO if recovered else logging.WARNING,
                "Capacity %s source=%s reason=%s provider=%s target=%s count=%d limit=%s longest_wait_s=%s duration_s=%s. %s",
                notice.state, self.source, reason, notice.provider or "-", target or "-", notice.count, limit if limit is not None else "-",
                notice.wait_seconds, notice.seconds, "" if recovered else _HINTS[reason],
            )
        if self._client is not None and len(self._recent) == _HISTORY:
            log.warning("Capacity history writer fell behind. The oldest queued notice expired.")
        self._recent.append(notice)
        if self._client is not None and (self._writer is None or self._writer.done()):
            self._writer = asyncio.create_task(self._publish(), context=contextvars.Context())

    async def _publish(self) -> None:
        while self._recent:
            try:
                async with self._client.pipeline(transaction=False) as pipe:
                    while self._recent:
                        notice = self._recent.popleft()
                        pipe.xadd(_STREAM, {"event": notice.model_dump_json()}, maxlen=_HISTORY, approximate=False)
                    pipe.expire(_STREAM, _DAY)
                    await pipe.execute()
            except Exception:
                self._recent.clear()
                log.warning("Capacity history unavailable. Consult the service logs.")

    async def flush(self) -> None:
        if self._writer is not None:
            await asyncio.shield(self._writer)

    async def history(self) -> list[dict[str, Any]] | None:
        """Latest observations, never a fleet total or a complete audit trail."""
        try:
            cutoff = time.time() - _DAY
            if self._client is None:
                rows = reversed(self._recent)
            else:
                async with asyncio.timeout(2):
                    saved = await self._client.xrevrange(_STREAM, count=_HISTORY)
                rows = (_Notice.model_validate_json(data["event"]) for _, data in saved)
            return [row.model_dump() for row in rows if row.at >= cutoff]
        except Exception:
            log.warning("Capacity history could not be read.")
            return None


_monitors: WeakKeyDictionary[asyncio.AbstractEventLoop, CapacityMonitor] = WeakKeyDictionary()


def capacity_monitor() -> CapacityMonitor:
    """Share state across attempts, including those from standalone library calls."""
    loop = asyncio.get_running_loop()
    if loop not in _monitors:
        _monitors[loop] = CapacityMonitor()
    return _monitors[loop]


@asynccontextmanager
async def capacity_history(service: str, client: Any = None):
    loop = asyncio.get_running_loop()
    previous = _monitors.get(loop)
    monitor = _monitors[loop] = CapacityMonitor(service, client)
    try:
        yield
    finally:
        if previous is None:
            del _monitors[loop]
        else:
            _monitors[loop] = previous
        monitor._open.clear()
        await monitor.flush()
