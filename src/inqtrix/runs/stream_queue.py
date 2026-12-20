"""Generic Valkey-Streams job queue shared by every durable job kind.

The run worker and the reindex worker dispatch through structurally
identical Valkey streams: the Postgres row stays the source of truth,
the stream carries only ``(<entity_id>, tenant_id)`` dispatch messages,
a lost message is recoverable (the reconciler re-enqueues stale rows),
and a duplicate is harmless (the guarded claim makes redelivery
idempotent). The XADD/XREADGROUP/XAUTOCLAIM/XCLAIM-JUSTID/XACK+XDEL/
dead-letter mechanics are the same for both — the only differences are
the stream/group names and the payload's id field. Factoring that
mechanism here keeps it defined once: a thin
subclass per job kind fixes the stream names, the id field, and the
concrete dispatch dataclass.

Stream invariants (verified against the Valkey 9.x docs, 2026-06):

* the job stream is NEVER trimmed with MAXLEN — XAUTOCLAIM silently
  drops trimmed entries from the pending list, which would lose jobs;
  entries are XACKed and XDELed individually at a terminal state;
* the OWNING worker heartbeats its in-flight entries via
  ``XCLAIM JUSTID`` (resets idle time WITHOUT bumping the delivery
  counter — the counter is the dead-letter budget); other workers
  reclaim via ``XAUTOCLAIM`` once idle exceeds the claim threshold;
* the broker may lose a stream with its group and entries (a restart
  without its data, an eviction): a group command is then answered with
  an error reply, which the queue reports as :class:`GroupCommandRefused`,
  and the group is created again from the stream's start, so a message
  written into the new stream before that is still delivered.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Generic, TypeVar

log = logging.getLogger(__name__)

TJob = TypeVar("TJob")

_SOCKET_TIMEOUT_SECONDS = 30.0

# A consumer entry quiet for longer than this window counts as
# detached in group_info (entries are never auto-removed and worker
# names are boot-unique, so the raw count only grows).
_CONSUMER_RECENCY_MS = 60_000
"""Socket read timeout for the valkey client. MUST exceed the worker's
blocking-claim duration (``BaseWorkerLoop._CLAIM_BLOCK_MS`` = 5 s): a
blocking ``XREADGROUP ... BLOCK`` holds the socket open for the block
duration, and with ``socket_timeout`` left at the library default the
read deadline collapses onto the block window — the deadline fires
before the server's empty reply arrives, so EVERY idle claim spuriously
times out and the worker never picks up a job. An explicit timeout
larger than the block gives the read the headroom it needs; the value
is generous because only the blocking claim approaches it (every other
command is sub-millisecond). ``socket_keepalive`` keeps the long-lived
worker connection from being dropped while idle."""


class GroupCommandRefused(RuntimeError):
    """The broker answered a command of the consumer group with an error reply.

    A broker that restarted without its data, or evicted the stream, has lost the group: a read is answered
    ``NOGROUP``, a read that blocked while the stream vanished with another text. The worker loop creates the group
    again on any of them, so the type carries the decision, never the reply's text, and the loop knows nothing of the
    client.
    """


def _is_reply_error(exc: BaseException) -> bool:
    """Whether *exc* is the client's error for an error reply of the server, as opposed to a lost connection.

    valkey-py and redis-py (which the test fake speaks) each raise a ``ResponseError`` of their own, subclasses
    included; the class decides, never the reply's text.
    """
    return any(cls.__name__ == "ResponseError" for cls in type(exc).__mro__)


class StreamJobQueue(Generic[TJob]):
    """Valkey-Streams queue on the asyncio client.

    Args:
        stream: Job stream key.
        dead_stream: Dead-letter stream key.
        group: Consumer group name.
        entity_field: Payload field carrying the durable id (e.g.
            ``run_id`` or ``job_id``) — also the attribute name read off
            the concrete dispatch dataclass when dead-lettering.
        url: Valkey connection URL (``redis://`` scheme).
        consumer: Consumer name within the worker group — the worker id.
            May stay empty for enqueue-only callers (the API process
            never reads the stream).
        client: Pre-built client (tests inject ``fakeredis`` here);
            ``None`` builds one from *url*.
    """

    def __init__(
        self,
        *,
        stream: str,
        dead_stream: str,
        group: str,
        entity_field: str,
        url: str = "",
        consumer: str = "",
        client: Any | None = None,
    ) -> None:
        self._url = url
        self._injected_client = client
        self._client_class: Any | None = None
        if client is None:
            # Imported where the queue is built, which the worker does before
            # its loop runs: the package is an optional extra, and importing
            # it on first use would hold up the event loop for the import.
            from valkey.asyncio import Valkey

            self._client_class = Valkey
        self._own_client: Any | None = None
        self._consumer = consumer
        self._stream = stream
        self._streams = (stream,)
        self._dead_stream = dead_stream
        self._group = group
        self._entity_field = entity_field

    @property
    def stream(self) -> str:
        """The job stream this queue reads and writes; the worker's lines about its group name it."""
        return self._stream

    @property
    def _client(self) -> Any:
        """The client of this queue, built on its first use."""
        if self._injected_client is not None:
            return self._injected_client
        if self._own_client is None:
            self._own_client = self._client_class.from_url(
                self._url,
                decode_responses=True,
                socket_timeout=_SOCKET_TIMEOUT_SECONDS,
                socket_keepalive=True,
            )
        return self._own_client

    async def aclose(self) -> None:
        """Close the client; a later use opens a new one."""
        client, self._own_client = self._own_client, None
        if client is not None:
            await client.aclose()

    # -- subclass hook ---------------------------------------------------- #

    def _make_job(
        self,
        *,
        message_id: str,
        entity_id: str,
        tenant_id: str,
        delivery_count: int,
    ) -> TJob:
        """Build the concrete dispatch dataclass for this job kind."""
        raise NotImplementedError

    async def group_info(self) -> dict[str, int] | None:
        """Consumer-group liveness snapshot for the runtime manifest.

        Returns ``{'consumers': n, 'pending': m, 'depth': k}`` for this
        queue's worker group — the honest someone-is-attached signal a
        stuck-queued diagnosis needs — or ``None`` while the stream or
        group does not exist yet (no worker ever attached).
        """
        active: set[str] = set()
        pending = depth = 0
        try:
            for stream in self._streams:
                groups = await self._client.xinfo_groups(stream)
                group = next((g for g in groups if g.get("name") == self._group), None)
                if group is None:
                    return None
                pending += int(group.get("pending", 0) or 0)
                depth += int(await self._client.xlen(stream))
                for consumer in await self._client.xinfo_consumers(stream, self._group):
                    if int(consumer.get("idle", 0) or 0) < _CONSUMER_RECENCY_MS:
                        active.add(consumer["name"])
        except Exception:  # noqa: BLE001 — availability is unknown if any lane cannot be read
            return None
        return {"consumers": len(active), "pending": pending, "depth": depth}

    # -- producer side ---------------------------------------------------- #

    async def _enqueue(self, *, entity_id: str, tenant_id: str, stream: str | None = None) -> None:
        """Append one dispatch message; subclasses expose a typed alias."""
        await self._client.xadd(
            stream or self._stream,
            {self._entity_field: entity_id, "tenant_id": tenant_id},
        )

    # -- consumer side ---------------------------------------------------- #

    async def ensure_group(self) -> bool:
        """Create the consumer group from the stream's start, tolerating prior creation.

        From the start, not from its end: after the broker lost the stream, the API may already have written into
        the new one, and those messages are delivered. An entry the group would hand out again is absorbed by the
        guarded claim.

        Returns:
            Whether this call created the group; of all workers on a stream only one call does.
        """
        created = False
        for stream in self._streams:
            try:
                await self._client.xgroup_create(stream, self._group, id="0", mkstream=True)
            except Exception as exc:  # noqa: BLE001 — only BUSYGROUP is benign
                if "BUSYGROUP" not in str(exc):
                    raise
            else:
                created = True
        return created

    @contextmanager
    def _refused_as(self, command: str) -> Iterator[None]:
        """Report an error reply to the group command *command* as :class:`GroupCommandRefused`; all else passes."""
        try:
            yield
        except Exception as exc:
            if not _is_reply_error(exc):
                raise
            raise GroupCommandRefused(
                f"{command} on {self._stream} refused: {exc}"
            ) from exc

    async def claim_pending(self) -> list[TJob]:
        """Drain this consumer's own pending entries (crash recovery)."""
        with self._refused_as("XREADGROUP"):
            response = await self._client.xreadgroup(
                self._group, self._consumer, {stream: "0" for stream in self._streams}
            )
        return await self._jobs_from_read(response)

    async def claim_new(self, *, block_ms: int, count: int = 1) -> list[TJob]:
        """Claim never-delivered messages, blocking up to *block_ms*."""
        return await self._read_new(self._stream, count=count, block=block_ms)

    async def _read_new(self, stream: str, *, count: int, block: int | None = None) -> list[TJob]:
        with self._refused_as("XREADGROUP"):
            response = await self._client.xreadgroup(
                self._group,
                self._consumer,
                {stream: ">"},
                count=count,
                block=block,
            )
        return await self._jobs_from_read(response, fresh=True)

    async def reclaim(self, *, min_idle_ms: int, count: int = 10) -> list[TJob]:
        """Take over at most *count* entries whose owner stopped heartbeating.

        A worker takes only what it can start; the rest stays for whoever has
        room. Uses the full XAUTOCLAIM form (not JUSTID) so the delivery
        counter increments — the counter is the dead-letter budget.
        The loop terminates on the ``0-0`` cursor OR when an iteration
        yields nothing new — claiming resets idle time, so a low
        threshold could otherwise re-match the same entries forever.
        """
        jobs: list[TJob] = []
        for stream in self._streams:
            if len(jobs) >= count:
                break
            jobs.extend(await self._reclaim_stream(stream, min_idle_ms, count - len(jobs)))
        return jobs

    async def _reclaim_stream(self, stream: str, min_idle_ms: int, count: int) -> list[TJob]:
        jobs: list[TJob] = []
        seen: set[str] = set()
        cursor = "0-0"
        while len(jobs) < count:
            with self._refused_as("XAUTOCLAIM"):
                response = await self._client.xautoclaim(
                    stream,
                    self._group,
                    self._consumer,
                    min_idle_time=min_idle_ms,
                    start_id=cursor,
                    count=count - len(jobs),
                )
            cursor, entries = response[0], response[1]
            fresh = [
                (message_id, fields)
                for message_id, fields in entries
                if message_id not in seen
            ]
            for message_id, fields in fresh:
                seen.add(message_id)
                jobs.append(await self._job(stream, message_id, fields))
            if cursor == "0-0" or not fresh:
                break
        return jobs

    async def heartbeat(self, message_ids: list[str]) -> None:
        """Reset idle time on in-flight entries WITHOUT a retry bump.

        ``JUSTID`` is load-bearing: a plain XCLAIM would increment the
        delivery counter and eventually dead-letter healthy long jobs.
        """
        batches: dict[str, list[str]] = {}
        for handle in message_ids:
            stream, raw = self._address(handle)
            batches.setdefault(stream, []).append(raw)
        for stream, ids in batches.items():
            await self._client.xclaim(
                stream, self._group, self._consumer, min_idle_time=0, message_ids=ids, justid=True,
            )

    async def ack(self, message_id: str) -> None:
        """Acknowledge and delete one finished dispatch message.

        Call order is load-bearing: the terminal state must be
        committed to Postgres FIRST — a crash between commit and ack
        causes one redelivery that the job-row state machine absorbs.
        """
        client = self._client
        stream, raw = self._address(message_id)
        await client.xack(stream, self._group, raw)
        await client.xdel(stream, raw)

    async def dead_letter(self, job: TJob, *, reason: str) -> None:
        """Move one poisoned job to the dead-letter stream and ack it."""
        entity_id = getattr(job, self._entity_field)
        await self._client.xadd(
            self._dead_stream,
            {
                self._entity_field: entity_id,
                "tenant_id": job.tenant_id,  # type: ignore[attr-defined]
                "original_id": job.message_id,  # type: ignore[attr-defined]
                "delivery_count": str(job.delivery_count),  # type: ignore[attr-defined]
                "reason": reason,
            },
        )
        log.warning(
            "Job %s moved to the dead-letter stream after %d delivery attempts (%s).",
            entity_id,
            job.delivery_count,  # type: ignore[attr-defined]
            reason,
        )
        await self.ack(job.message_id)  # type: ignore[attr-defined]

    # -- helpers ---------------------------------------------------------- #

    def _address(self, handle: str) -> tuple[str, str]:
        """Stream ids are only unique within a stream. The primary stream needs no suffix."""
        raw, _, stream = handle.partition("/")
        return stream or self._stream, raw

    async def _jobs_from_read(self, response: Any, *, fresh: bool = False) -> list[TJob]:
        jobs: list[TJob] = []
        for stream, entries in response or []:
            for message_id, fields in entries:
                if fields is None:
                    # A trimmed/deleted entry still pending: nothing to
                    # execute — drop it from the PEL visibly.
                    log.warning(
                        "Job stream entry %s discarded because it has no payload.",
                        message_id,
                    )
                    await self._client.xack(stream, self._group, message_id)
                    continue
                jobs.append(await self._job(stream, message_id, fields, fresh=fresh))
        return jobs

    async def _job(self, stream: str, message_id: str, fields: dict[str, str], *, fresh: bool = False) -> TJob:
        tenant_id = fields.get("tenant_id", "")
        if not tenant_id:
            log.warning(
                "Job stream entry %s has no tenant_id; using the default tenant.",
                message_id,
            )
            tenant_id = "default"
        handle = message_id if stream == self._stream else f"{message_id}/{stream}"
        return self._make_job(
            message_id=handle,
            entity_id=fields[self._entity_field],
            tenant_id=tenant_id,
            delivery_count=1 if fresh else await self._delivery_count(handle),
        )

    async def _delivery_count(self, message_id: str) -> int:
        stream, message_id = self._address(message_id)
        with self._refused_as("XPENDING"):
            pending = await self._client.xpending_range(
                stream,
                self._group,
                min=message_id,
                max=message_id,
                count=1,
            )
        if not pending:
            return 1
        entry = pending[0]
        delivered = (
            entry.get("times_delivered")
            if isinstance(entry, dict)
            else getattr(entry, "times_delivered", 1)
        )
        return int(delivered or 1)
