"""Weighted Valkey streams for native run dispatch.

The queue carries only dispatch messages (``run_id`` + ``tenant_id``);
the Postgres run row stays the source of truth, so a lost message is
recoverable (the worker's reconciler re-enqueues stale queued rows)
and a duplicated message is harmless (the guarded claim makes
redelivery idempotent).

Stream layout (verified against the Valkey 9.x docs, 2026-06):

* ``inqtrix:runs:jobs`` (standard) and its continuation, interactive
  and heavy lanes each have one group of workers. Streams are NEVER
  trimmed with MAXLEN (XAUTOCLAIM silently drops trimmed entries from
  the pending list, which would lose jobs); entries are XACKed and
  XDELed after the run reaches a terminal state.
* ``inqtrix:runs:dead`` — dead-letter stream for jobs that exceeded
  the delivery budget; carries the original payload plus diagnosis.

The XADD/claim/reclaim/heartbeat/dead-letter mechanics live in
:class:`~inqtrix.runs.stream_queue.StreamJobQueue` (shared with the
reindex-job queue); this class only fixes the run stream names, the
``run_id`` payload field, and the :class:`QueuedJob` dataclass.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from inqtrix.constants import DEFAULT_LANE_WEIGHTS
from inqtrix.harness.contracts.capacity import TierLane
from inqtrix.runs.admission import LaneSchedule
from inqtrix.runs.stream_queue import GroupCommandRefused, StreamJobQueue

JOB_STREAM = "inqtrix:runs:jobs"
DEAD_STREAM = "inqtrix:runs:dead"
GROUP = "workers"


@dataclass(frozen=True)
class QueuedJob:
    """One claimed dispatch message.

    Attributes:
        message_id: Acknowledgement handle including the stream when outside the primary lane.
        run_id: Run to execute.
        tenant_id: Tenant the run row lives in (needed before the row
            can be read under row-level security).
        delivery_count: How often this entry has been delivered;
            ``> 1`` means redelivery (crash recovery or reclaim).
    """

    message_id: str
    run_id: str
    tenant_id: str
    delivery_count: int


class ValkeyRunQueue(StreamJobQueue[QueuedJob]):
    """Run-dispatch queue over the shared stream-queue mechanics.

    Args:
        url: Valkey connection URL (``redis://`` scheme).
        consumer: Consumer name within the worker group — the worker
            id. May stay empty for enqueue-only callers (the API
            process never reads the stream).
        stream: Job stream key; override only in tests.
        group: Consumer group name; override only in tests.
        weights: Relative shares of the three lanes for new roots.
        client: Pre-built client (tests inject ``fakeredis`` here);
            ``None`` builds one from *url*.
    """

    def __init__(
        self,
        *,
        url: str = "",
        consumer: str = "",
        stream: str = JOB_STREAM,
        group: str = GROUP,
        client: Any | None = None,
        weights: tuple[int, int, int] = DEFAULT_LANE_WEIGHTS,
    ) -> None:
        super().__init__(
            stream=stream,
            dead_stream=DEAD_STREAM,
            group=group,
            entity_field="run_id",
            url=url,
            consumer=consumer,
            client=client,
        )

        self._streams = tuple(self.stream_for(lane) for lane in TierLane)
        self._schedule = LaneSchedule(weights)

    def stream_for(self, lane: TierLane) -> str:
        return self.stream if lane == TierLane.STANDARD else f"{self.stream}:{lane.value}"

    async def enqueue(self, *, run_id: str, tenant_id: str, lane: TierLane = TierLane.STANDARD) -> None:
        """Append one dispatch message, leaving the durable request in PostgreSQL."""
        await self._enqueue(entity_id=run_id, tenant_id=tenant_id, stream=self.stream_for(lane))

    async def _take_ready(self, count: int) -> list[QueuedJob]:
        available = set(TierLane)
        jobs = []
        while available and len(jobs) < count:
            lane, width = self._schedule.turn(available, count - len(jobs))
            batch = await self._read_new(self.stream_for(lane), count=width)
            jobs.extend(batch)
            self._schedule.taken(lane, len(batch))
            if len(batch) < width:
                available.remove(lane)
        return jobs

    async def claim_new(self, *, block_ms: int, count: int = 1) -> list[QueuedJob]:
        """Wait on all streams without taking ownership of more entries than free slots.

        XREADGROUP applies COUNT to each stream. Only read the chosen lane with
        it. XREAD is a wakeup, starting at each group's last delivery so an
        arrival between the empty scan and the blocking read is visible.
        """
        ready = await self._take_ready(count)
        if ready or block_ms <= 0:
            return ready
        with self._refused_as("XREAD"):
            async with self._client.pipeline(transaction=False) as pipe:
                for stream in self._streams:
                    pipe.xinfo_groups(stream)
                groups = await pipe.execute()
            cursors = {}
            for stream, entries in zip(self._streams, groups, strict=True):
                group = next((entry for entry in entries if entry["name"] == self._group), None)
                if group is None:
                    raise GroupCommandRefused(f"Group missing on {stream}")
                cursors[stream] = group["last-delivered-id"]
            await self._client.xread(cursors, count=1, block=block_ms)
        return await self._take_ready(count)

    def _make_job(
        self,
        *,
        message_id: str,
        entity_id: str,
        tenant_id: str,
        delivery_count: int,
    ) -> QueuedJob:
        return QueuedJob(
            message_id=message_id,
            run_id=entity_id,
            tenant_id=tenant_id,
            delivery_count=delivery_count,
        )
