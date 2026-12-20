"""Wakes, the progress and the answer streams of runs across processes, over the Valkey the job queue already uses.

Every process that commits run or indexing events appends their wakes to one stream, :data:`WAKE_STREAM`.
An entry holds the tenant, the run (or the indexing job), the sequence and the wake's kind, never what the
rows say. The stream keeps about the newest :data:`WAKE_STREAM_LENGTH` entries.

The progress of a run is a hash of its own, ``inqtrix:progress:<tenant>:<run>``: the newest frame of each
open scope as JSON, under the field of its scope (``runs/live_channel.py``). A segment's publisher writes
each bundle into the hash of the run and of every ancestor and appends one wake of kind ``progress`` for
each, in one round trip; the tails a wake reaches read the hash. A frame holds numbers, stages, codes and
the titles of its references. Each write gives the hash :data:`PROGRESS_TTL_SECONDS` to live, and the end of
the run removes it. A segment that died ended none of its scopes, and the writes of the run's next segment keep
its hash alive; so where that segment starts, one round trip reads the fields of the hashes and, where some are
its run's, one more removes them. A Valkey that writes to disk would keep a title a hash held in its append-only
file after the hash is gone, until that file is rewritten, and in any snapshot taken meanwhile; so the frames of an
incognito run hold titles and references only where Valkey keeps nothing on disk, as it answered where the
run's segment started (``services/execution_context.py``). The bundled Valkey keeps nothing on disk.

The answer of a run is a stream of its own, ``inqtrix:answer:<tenant>:<run>``, an entry per frame as JSON. A
segment's answer writer appends each bundle to the stream of its run alone, gives the stream
:data:`ANSWER_TTL_SECONDS` to live and appends one wake of kind ``answer``, in one round trip. The bundle that
begins a new attempt of a message, or a new message, trims away what the stream held before it, in the same
transaction and after its own entries took their ids: the ids keep growing across attempts, so a reader that
reads after the last entry it read misses no beginning. :data:`ANSWER_STREAM_LENGTH` only bounds the stream,
and the end of the run cuts its lifetime to ``ANSWER_KEPT_AFTER_END_SECONDS`` (``runs/live_channel.py``), so
the API's tail still reads the frames written just before the end. An incognito run writes its answer here only
where Valkey keeps nothing on disk, as it answered where the run's segment started; elsewhere it shows its answer
once it is published.

Whether this Valkey keeps nothing on disk, the channel asks it anew each time (``CONFIG GET``), never once for
good: the client connects again without a word after Valkey restarted, so a Valkey that came back with other
settings shows only in its answer, also in a process that saw no outage. One that refuses the question or does
not answer in time counts as one that writes to disk. A line in the log tells each change of the answer.

A process with viewers, the API, reads the stream with one task: a blocking ``XREAD`` from where the stream
stood when the task first read, then after the last entry it read, each entry handed to the listeners, the
tails of the process. There is no reader per viewer and none per run. A process without viewers, the
worker, only writes.

While the reader cannot read, the channel tells its watchers so and the tails poll at their old rate; the
reader warns once per outage, tries again after a pause and says when it reads again. Writing, of wakes,
progress and answers alike, takes every Valkey error for an outage, a Valkey that refuses the write (at its
memory limit, or read-only after a failover) as much as one out of reach: it warns once per outage too, never
raises, and stays quiet until it works again; meanwhile the viewers in other processes read the new rows at
their tail's next poll and get no progress and no answer frames. Neither costs a commit or a segment anything.
Each write an outage cost counts in ``inqtrix_live_publish_failures_total``.
A read of a run's progress, or of its answer, keeps to the time limit of a write and raises; the tail that
reads progress warns once per outage (``runs/event_tail.py``).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any, get_args

from inqtrix.observability.metrics_defs import active_metrics
from inqtrix.runs.live_channel import (
    ANSWER_KEPT_AFTER_END_SECONDS,
    WAKE_TIMEOUT_SECONDS,
    HearingWatcher,
    ProgressFields,
    Wake,
    WakeKind,
    WakeListener,
    is_progress_field_of,
)

log = logging.getLogger(__name__)

WAKE_STREAM = "inqtrix:live:wakes"
"""The one stream every process appends its wakes to."""

WAKE_STREAM_LENGTH = 10_000
"""About how many wakes the stream keeps (``MAXLEN ~``): some seconds of them at full load, for a reader
that lost its connection for a moment. What the trim takes, the tails' poll reads all the same."""

PROGRESS_TTL_SECONDS = 900
"""How long a run's progress hash lives after its last write. The end of the run removes it at once; this
bounds what a run whose end never came, or met an outage, leaves on Valkey."""

ANSWER_TTL_SECONDS = 900
"""How long a run's answer stream lives after its last write. The end of the run cuts that to
``ANSWER_KEPT_AFTER_END_SECONDS``; this bounds what a run whose end never came, or met an outage, leaves on
Valkey."""

ANSWER_STREAM_LENGTH = 4096
"""About how many entries a run's answer stream keeps at most (``MAXLEN ~``). A bound only: the bundle that
begins each new attempt of a message trims away all that came before it."""

READ_BLOCK_MS = 5_000
"""How long one read waits for a new entry before it asks again."""

RETRY_SECONDS = 1.0
"""How long the reader pauses after a failed read before it tries again."""

PUBLISH_TIMEOUT_SECONDS = WAKE_TIMEOUT_SECONDS / 2
"""How long one write, of wakes or of progress, may take: less than the time limit a commit gives its wakes,
so a Valkey that does not answer counts as an outage here, with one warning, instead of a warning per commit
there; and the end of a segment waits no longer than this for each write of its last progress. A read of a
run's progress keeps to it as well, so such a Valkey holds up the progress of a run's viewers this long, not
for the socket's timeout."""

_SOCKET_TIMEOUT_SECONDS = 10.0
"""The client's socket timeout. It has to exceed :data:`READ_BLOCK_MS`: a blocking read holds the socket
for the whole block, and a shorter timeout would end every quiet read as a failure (as the job queue's
client explains, ``runs/stream_queue.py``)."""


def _progress_key(tenant_id: str, run_id: str) -> str:
    """The hash of the progress of *run_id*, under the tenant its wakes name."""
    return f"inqtrix:progress:{tenant_id}:{run_id}"


def _answer_key(tenant_id: str, run_id: str) -> str:
    """The stream of the answer of *run_id*, under the tenant its wakes name."""
    return f"inqtrix:answer:{tenant_id}:{run_id}"


def _append_wake(pipe: Any, wake: Wake) -> None:
    """Queue *wake* on *pipe* as one entry of the stream."""
    pipe.xadd(WAKE_STREAM, wake._asdict(), maxlen=WAKE_STREAM_LENGTH, approximate=True)


class ValkeyLiveChannel:
    """The live channel of API and workers over one stream and a hash per run on the Valkey of the job queue.

    Args:
        url: Connection URL of that Valkey (``INQTRIX_VALKEY_URL``).
        client: A client built elsewhere that decodes responses (tests inject a fake); ``None`` builds one
            from *url* on first use.
    """

    def __init__(self, *, url: str = "", client: Any | None = None) -> None:
        # Imported where the channel is built, before the loop runs: the package is an optional extra,
        # and importing it on first use would hold up the event loop for the import.
        from valkey.asyncio import Valkey
        from valkey.exceptions import ValkeyError

        # What a Valkey raises that cannot be reached, does not answer in time, or refuses a command (at its
        # memory limit, read-only after a failover): an outage, never an error of a write.
        self._outages = (ValkeyError, TimeoutError, OSError)
        self._client_class = Valkey
        self._url = url
        self._injected_client = client
        self._own_client: Any | None = None
        self._listeners: list[WakeListener] = []
        self._watchers: list[HearingWatcher] = []
        self._reader: asyncio.Task[None] | None = None
        self._reading = False
        self._read_outage = False
        self._publish_outage = False
        self._closed = False
        self._disk_told: str | None = None

    @property
    def reading(self) -> bool:
        """Whether the reader reads the stream now."""
        return self._reading

    @property
    def _client(self) -> Any:
        """The client of this channel, built on its first use."""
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

    def listen(self, listener: WakeListener) -> None:
        """Hand every wake the reader reads to *listener* too; the reader starts with :meth:`start`."""
        self._listeners.append(listener)

    def watch(self, hears: HearingWatcher) -> None:
        """Tell *hears* now, and at every change, whether the reader reads the stream."""
        self._watchers.append(hears)
        hears(self._reading)

    async def publish(self, wakes: Sequence[Wake]) -> None:
        """Append each of *wakes* to the stream: the tenant, the run, the sequence and the kind, nothing else.

        An outage is no error of the commit (see :meth:`_send`).
        """

        def append(pipe: Any) -> None:
            for wake in wakes:
                _append_wake(pipe, wake)

        await self._send(append)

    async def write_progress(self, tenant_id: str, run_ids: Sequence[str], fields: ProgressFields) -> None:
        """Write one bundle into the progress hash of each of *run_ids* and wake each once, in one round trip.

        A field with a frame takes it as JSON, a field with ``None`` goes; each write gives the hash
        :data:`PROGRESS_TTL_SECONDS` to live. An outage is no error of the segment (see :meth:`_send`).
        """
        frames = {
            field: json.dumps(dict(frame), ensure_ascii=False, separators=(",", ":"))
            for field, frame in fields.items()
            if frame is not None
        }
        ended = [field for field, frame in fields.items() if frame is None]

        def write(pipe: Any) -> None:
            for run_id in run_ids:
                key = _progress_key(tenant_id, run_id)
                if frames:
                    pipe.hset(key, mapping=frames)
                if ended:
                    pipe.hdel(key, *ended)
                pipe.expire(key, PROGRESS_TTL_SECONDS)
                _append_wake(pipe, Wake(tenant_id, run_id, 0, "progress"))

        await self._send(write)

    async def read_progress(self, tenant_id: str, run_id: str) -> dict[str, dict[str, Any]]:
        """The progress of *run_id*: the newest frame of each open scope, by field.

        The read keeps to the time limit of a write (:data:`PUBLISH_TIMEOUT_SECONDS`). An outage raises, a
        Valkey that does not answer in that time ``TimeoutError``; the tail that reads warns once per outage.
        """
        async with asyncio.timeout(PUBLISH_TIMEOUT_SECONDS):
            held = await self._client.hgetall(_progress_key(tenant_id, run_id))
        return {field: json.loads(frame) for field, frame in held.items()}

    async def clear_progress(self, tenant_id: str, run_id: str) -> None:
        """Remove the progress hash of *run_id*, which has ended; after an outage its lifetime removes it."""
        await self._send(lambda pipe: pipe.delete(_progress_key(tenant_id, run_id)))

    async def drop_progress_of(self, tenant_id: str, run_ids: Sequence[str], origin_run_id: str) -> None:
        """Remove every field of *origin_run_id* from the progress hash of each of *run_ids*: one round trip reads the
        fields of the hashes, one more removes those of the run where there are any.

        An outage is no error of the segment (see :meth:`_send`); the fields it leaves go with the end of the run.
        """
        keys = [_progress_key(tenant_id, run_id) for run_id in run_ids]

        def read(pipe: Any) -> None:
            for key in keys:
                pipe.hkeys(key)

        held = await self._send(read)
        if held is None:
            return
        left = {
            key: [field for field in fields if is_progress_field_of(field, origin_run_id)]
            for key, fields in zip(keys, held, strict=True)
        }

        def drop(pipe: Any) -> None:
            for key, fields in left.items():
                if fields:
                    pipe.hdel(key, *fields)

        if any(left.values()):
            await self._send(drop)

    async def keeps_nothing_on_disk(self) -> bool:
        """Whether this Valkey keeps nothing on disk now: no append-only file and no snapshots.

        Each call asks Valkey, ``CONFIG GET appendonly`` and then ``CONFIG GET save``, both within the time limit of
        one write. A Valkey that refuses the command, as a managed one may, or does not answer in time counts as one
        that writes to disk. A line in the log tells each change of the answer: an info line once Valkey keeps
        nothing on disk, a warning once it writes, and one once the question fails.
        """
        try:
            async with asyncio.timeout(PUBLISH_TIMEOUT_SECONDS):
                appendonly = (await self._client.config_get("appendonly")).get("appendonly")
                save = (await self._client.config_get("save")).get("save")
        except self._outages as error:
            self._tell_disk(
                logging.WARNING,
                "Asking Valkey whether it writes to disk failed (error_type=%s); the live channel counts as one"
                " that does, and incognito runs send it no titles, no references and no answer text.",
                type(error).__name__,
            )
            return False
        if appendonly == "no" and save == "":
            self._tell_disk(
                logging.INFO,
                "The Valkey of the live channel keeps nothing on disk; incognito runs send it what any run sends.",
            )
            return True
        self._tell_disk(
            logging.WARNING,
            "The Valkey of the live channel writes to disk (appendonly=%s, save=%r); incognito runs send it no"
            " titles, no references and no answer text.",
            appendonly,
            save,
        )
        return False

    def _tell_disk(self, level: int, message: str, *args: object) -> None:
        """Log *message* unless it told the last answer already: each change of the answer costs one line."""
        if message != self._disk_told:
            self._disk_told = message
            log.log(level, message, *args)

    async def append_answer(
        self, tenant_id: str, run_id: str, frames: Sequence[Mapping[str, Any]], *, begins: bool
    ) -> None:
        """Append *frames* to the answer stream of *run_id* alone, an entry per frame as JSON, give the stream
        :data:`ANSWER_TTL_SECONDS` to live and wake the run once, in one round trip.

        With *begins* the same transaction then trims the stream to these entries, and what it held before goes.
        The new entries were numbered while the old ones still stood, so their ids come after every id of the old
        attempt, and so after any reader's cursor, even within the same millisecond or after the clock stepped
        back; a stream deleted first would number them from the clock again. An outage is no error of the
        segment (see :meth:`_send`).
        """
        key = _answer_key(tenant_id, run_id)
        entries = [json.dumps(dict(frame), ensure_ascii=False, separators=(",", ":")) for frame in frames]

        def write(pipe: Any) -> None:
            for entry in entries:
                pipe.xadd(key, {"frame": entry}, maxlen=ANSWER_STREAM_LENGTH, approximate=True)
            if begins:
                pipe.xtrim(key, maxlen=len(entries), approximate=False)
            pipe.expire(key, ANSWER_TTL_SECONDS)
            _append_wake(pipe, Wake(tenant_id, run_id, 0, "answer"))

        await self._send(write, transaction=begins)

    async def read_answer(
        self, tenant_id: str, run_id: str, after: str | None = None
    ) -> list[tuple[str, dict[str, Any]]]:
        """The frames of the answer stream of *run_id* after the entry *after*, in order, each with its entry's id;
        without *after* the whole stream.

        The read keeps to the time limit of a write; an outage raises, as a read of progress does.
        """
        async with asyncio.timeout(PUBLISH_TIMEOUT_SECONDS):
            entries = await self._client.xrange(
                _answer_key(tenant_id, run_id), min="-" if after is None else f"({after}"
            )
        return [(entry_id, json.loads(fields["frame"])) for entry_id, fields in entries]

    async def clear_answer(self, tenant_id: str, run_id: str) -> None:
        """Cut the lifetime of the answer stream of *run_id*, which has ended, to
        ``ANSWER_KEPT_AFTER_END_SECONDS``: until then the tails still read it. After an outage its lifetime of
        :data:`ANSWER_TTL_SECONDS` removes it."""
        await self._send(lambda pipe: pipe.expire(_answer_key(tenant_id, run_id), ANSWER_KEPT_AFTER_END_SECONDS))

    def start(self) -> None:
        """Start the reader on the running loop when this process listens; a process that only writes reads nothing."""
        self._closed = False
        if self._listeners and self._reader is None:
            self._reader = asyncio.get_running_loop().create_task(self._read(), name="inqtrix-live-wakes")

    async def aclose(self) -> None:
        """Stop the reader and close the client; what is written after this is dropped."""
        self._closed = True
        reader, self._reader = self._reader, None
        if reader is not None:
            reader.cancel()
            await asyncio.wait([reader])
        self._set_reading(False)
        client, self._own_client = self._own_client, None
        if client is not None:
            await client.aclose()

    async def _send(self, queue: Callable[[Any], object], *, transaction: bool = False) -> list[Any] | None:
        """Send what *queue* puts into one pipeline, in one round trip within :data:`PUBLISH_TIMEOUT_SECONDS`;
        with *transaction* as one ``MULTI``/``EXEC``. Return the replies in order; ``None`` where the channel is
        closed or the round trip met an outage.

        Every Valkey error is an outage, not an error of the writer: a Valkey that cannot be reached or does
        not answer in time, and one that refuses the write, at its memory limit (``OOM``) or read-only after
        a failover (``READONLY``). An outage costs one warning when it begins and an info line once a write
        works again, counts each write it cost, and never raises.
        """
        if self._closed:
            return None
        try:
            async with asyncio.timeout(PUBLISH_TIMEOUT_SECONDS):
                async with self._client.pipeline(transaction=transaction) as pipe:
                    queue(pipe)
                    replies = await pipe.execute()
        except self._outages as error:
            metrics = active_metrics()
            if metrics is not None:
                metrics.count_live_publish_failure()
            if not self._publish_outage:
                self._publish_outage = True
                log.warning(
                    "Publishing live wakes, progress and answer text to Valkey failed (error_type=%s); until it"
                    " works again, viewers in other processes read new events at their next poll and get no"
                    " progress and no live answer text, and each answer comes complete once it is published.",
                    type(error).__name__,
                )
            return None
        if self._publish_outage:
            self._publish_outage = False
            log.info("Publishing live wakes, progress and answer text to Valkey works again.")
        return replies

    async def _read(self) -> None:
        after: str | None = None
        while True:
            try:
                if not self._reading:
                    newest = await self._client.xrevrange(WAKE_STREAM, count=1)
                    if after is None:
                        after = newest[0][0] if newest else "0-0"
                    self._reads()
                response = await self._client.xread({WAKE_STREAM: after}, block=READ_BLOCK_MS)
                for _stream, entries in response or []:
                    for entry_id, fields in entries:
                        after = entry_id
                        # An entry without a kind, as a process of an earlier version appends it, or with a kind
                        # this version does not know, wakes stored events.
                        kind = fields.get("kind")
                        if kind not in get_args(WakeKind):
                            kind = "durable"
                        self._hand_out(Wake(fields["tenant_id"], fields["run_id"], int(fields["sequence"]), kind))
            except Exception as error:  # noqa: BLE001 - the tails poll at their old rate until it reads again
                self._lost(error)
                await asyncio.sleep(RETRY_SECONDS)

    def _hand_out(self, wake: Wake) -> None:
        """Hand *wake* to every listener of this process."""
        for listener in self._listeners:
            listener(wake)

    def _lost(self, error: Exception) -> None:
        """The reader cannot read: one warning per outage, and the watchers learn it."""
        if not self._read_outage:
            self._read_outage = True
            log.warning(
                "Reading the live wakes from Valkey failed (error_type=%s); open event streams poll for new"
                " events until it reads again.",
                type(error).__name__,
            )
        self._set_reading(False)

    def _reads(self) -> None:
        """The reader reads: an info line ends an outage, and the watchers learn it."""
        if self._read_outage:
            self._read_outage = False
            log.info("Reading the live wakes from Valkey works again.")
        self._set_reading(True)

    def _set_reading(self, reading: bool) -> None:
        if reading == self._reading:
            return
        self._reading = reading
        for hears in list(self._watchers):
            hears(reading)
