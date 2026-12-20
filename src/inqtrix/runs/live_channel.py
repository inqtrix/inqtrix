"""Wakes for the viewers of runs whose stored events or progress moved, and the progress of each run.

A transaction that wrote events wakes the tail of each run it wrote (``runs/event_tail.py``): the wake
names the run and the highest sequence the transaction gave it, never what the rows say, and the tail
reads the rows itself. The wake leaves once the transaction committed; a tail woken earlier would read
nothing, and a rollback wakes nobody. Waking is best effort with a time limit of its own: a channel that
fails or hangs costs the viewers a poll interval and a warning, never the write its error.

Progress (``inqtrix.operation.progress``) never reaches a run's log. A channel that keeps it
(:class:`ProgressChannel`) holds per run the newest frame of each open scope, under the field
``<origin run>|<scope>|<scope_id>`` (:func:`progress_field`): a child's frames in its parent's state never
take the place of the parent's own. A segment's publisher writes each bundle into the state of its run and
of every ancestor, without a transaction, and wakes each of them once with a wake of kind ``progress``; the
tail then reads the state. The frame that ends a scope removes its field, and the end of the run the whole
state of the run. A segment that died ended none of its scopes: the next segment of its run removes their fields
where it starts, from the state of the run and of every ancestor (:meth:`ProgressChannel.drop_progress_of`). So
what a state holds is open, or was so when its segment died.

A channel that keeps the answer as the model writes it (:class:`AnswerChannel`) holds per run one stream of
transient frames, in order: the frames of the newest attempt of the run's newest message. A segment's
answer writer appends each bundle to the stream of its own run alone, never of an ancestor, and wakes that run
once with a wake of kind ``answer``; the bundle that begins a new attempt of a message, or a new message, takes
the place of all the stream held. A reader keeps the id of the last entry it read and reads what came after
it. The end of the run lets the stream run out :data:`ANSWER_KEPT_AFTER_END_SECONDS` later: a viewer that
followed the run still gets the frames that came just before the end, also where its tail reads them only after
it, while a stream that connects after the end ends with its replay and gets no frame.

Whether anything a channel keeps reaches a disk, it answers each time it is asked, as its store answers then
(:meth:`ProgressChannel.keeps_nothing_on_disk`). A segment of an incognito run asks where it starts: the titles
and references of its progress leave only over a channel that keeps nothing on disk.

:class:`LocalLiveChannel` stays inside one process: a wake reaches the tails of the process that wrote,
and the progress and the answer stream of a run are its own. With the Valkey job queue, API and workers
share a channel across processes instead (``runs/live_channel_valkey.py``), so a commit in a worker wakes the
tails of every API process, and the progress of a run is a hash there, its answer a stream, that each of them
reads.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import threading
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Literal, NamedTuple, Protocol, runtime_checkable

from pydantic import BaseModel
from sqlalchemy import event

from inqtrix.harness.contracts.events import ANSWER_DELTA_EVENT, PROGRESS_EVENT
from inqtrix.harness.contracts.progress import ProgressPayload

log = logging.getLogger(__name__)

WAKE_TIMEOUT_SECONDS = 1.0
"""How long publishing the wakes of one commit may take before they are given up, with a warning."""

ANSWER_KEPT_AFTER_END_SECONDS = 60
"""How long a run's answer stream stays after the end of the run. The frames written just before the end reach the
viewers that followed the run, also where their tail reads them after the end; a stream that connects after the end
gets none of them all the same, since the stream of a finished run ends with its replay."""

_PENDING_WAKES = "inqtrix_live_wakes"

WakeKind = Literal["durable", "progress", "answer"]
"""What moved: a run's stored events, its progress, or its answer stream."""


class Wake(NamedTuple):
    """A run's stored events, its progress or its answer stream moved: for stored events the highest
    sequence a commit gave them, and nothing of the rows or the frames."""

    tenant_id: str
    run_id: str
    sequence: int
    kind: WakeKind = "durable"


ProgressFields = Mapping[str, Mapping[str, Any] | None]
"""One bundle of progress by field (:func:`progress_field`): a frame is the newest of its scope, ``None`` ends it."""


WakeListener = Callable[[Wake], None]
"""Takes one wake; called on the loop that published it."""

HearingWatcher = Callable[[bool], None]
"""Takes whether this process hears the wakes of the other processes now."""


class LiveChannel(Protocol):
    """Carries wakes from the process that wrote to the tails that watch the runs."""

    async def publish(self, wakes: Sequence[Wake]) -> None:
        """Hand *wakes* to every listener."""
        ...

    def listen(self, listener: WakeListener) -> None:
        """Hand every later wake to *listener* too."""
        ...

    def watch(self, hears: HearingWatcher) -> None:
        """Tell *hears* now, and at every change, whether this process hears the wakes of the others.

        The one thing a tail needs beyond the wakes: while a channel across processes cannot read, the
        commits of other processes wake nobody here, so the tail polls at its old rate until the channel
        reads again (``runs/event_tail.py``).
        """
        ...


@runtime_checkable
class ProgressChannel(Protocol):
    """Keeps the progress of each run, the newest frame of each open scope by field, and wakes its viewers."""

    async def keeps_nothing_on_disk(self) -> bool:
        """Whether nothing this channel keeps reaches a disk, as its store answers now.

        Asked anew each time: a store that came back from a restart with other settings answers otherwise. One that
        refuses the question or does not answer in time counts as one that writes to disk.
        """
        ...

    async def write_progress(self, tenant_id: str, run_ids: Sequence[str], fields: ProgressFields) -> None:
        """Write one bundle into the progress of each of *run_ids*, then wake each once with a ``progress`` wake.

        A field with a frame takes it as its newest; a field with ``None`` goes, its scope has ended.
        """
        ...

    async def read_progress(self, tenant_id: str, run_id: str) -> dict[str, dict[str, Any]]:
        """The progress of *run_id*: the newest frame of each open scope, by field."""
        ...

    async def clear_progress(self, tenant_id: str, run_id: str) -> None:
        """Remove the progress of *run_id*, which has ended."""
        ...

    async def drop_progress_of(self, tenant_id: str, run_ids: Sequence[str], origin_run_id: str) -> None:
        """Remove every field of *origin_run_id* (:func:`is_progress_field_of`) from the progress of each of *run_ids*.

        A segment that died ended none of its scopes. The next segment of its run calls this where it starts, before
        it reports, so no viewer reads what the dead one left. It wakes nobody: the next read of the progress, where a
        viewer joins or a bundle wakes it, finds the fields gone.
        """
        ...


@runtime_checkable
class AnswerChannel(Protocol):
    """Keeps the answer stream of each run, the frames of the newest attempt of its newest message in order, and
    wakes its viewers."""

    async def keeps_nothing_on_disk(self) -> bool:
        """Whether nothing this channel keeps reaches a disk now (see :class:`ProgressChannel`)."""
        ...

    async def append_answer(
        self, tenant_id: str, run_id: str, frames: Sequence[Mapping[str, Any]], *, begins: bool
    ) -> None:
        """Append *frames* to the answer stream of *run_id* alone, then wake it once with an ``answer`` wake.

        With *begins* the frames begin a new attempt of a message, or a new message, and take the place of
        all the stream held.
        """
        ...

    async def read_answer(
        self, tenant_id: str, run_id: str, after: str | None = None
    ) -> list[tuple[str, dict[str, Any]]]:
        """The frames of the answer stream of *run_id* after the entry *after*, in order, each with the id of its
        entry; without *after* the whole stream. A later entry has a later id, the first of a new attempt too."""
        ...

    async def clear_answer(self, tenant_id: str, run_id: str) -> None:
        """Let the answer stream of *run_id*, which has ended, run out :data:`ANSWER_KEPT_AFTER_END_SECONDS` later;
        until then it stays readable."""
        ...


class LocalLiveChannel:
    """The live channel of one process: a wake reaches the listeners of the process that published it,
    and the progress and the answer stream of each run live in this process.

    The answer stream of a run that ended stays until :data:`ANSWER_KEPT_AFTER_END_SECONDS` passed on *clock*; the
    first access to an answer stream after that, a read, a write or the end of any run, drops it. No timer and no
    task of its own: a process that touches no answer stream keeps such a stream until it does.

    Args:
        clock: The monotonic clock the end of a run's answer stream is measured on.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._listeners: list[WakeListener] = []
        self._progress: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
        self._answers: dict[tuple[str, str], list[tuple[int, dict[str, Any]]]] = {}
        self._answer_ends: dict[tuple[str, str], float] = {}
        """When the answer stream of each ended run runs out, on the clock."""
        self._clock = clock
        self._entry_ids = itertools.count(1)
        # A loop of a test may read while the process loop writes; in a process both are one loop.
        self._lock = threading.Lock()

    def listen(self, listener: WakeListener) -> None:
        """Hand every later wake to *listener* too."""
        self._listeners.append(listener)

    def watch(self, hears: HearingWatcher) -> None:
        """All wakes come from this process and reach its listeners, so *hears* learns ``True`` once."""
        hears(True)

    async def publish(self, wakes: Sequence[Wake]) -> None:
        """Hand *wakes* to every listener of this process."""
        for wake in wakes:
            for listener in self._listeners:
                listener(wake)

    async def write_progress(self, tenant_id: str, run_ids: Sequence[str], fields: ProgressFields) -> None:
        """Write one bundle into the progress of each of *run_ids*, then wake each once (see :class:`ProgressChannel`)."""
        with self._lock:
            for run_id in run_ids:
                state = self._progress.setdefault((tenant_id, run_id), {})
                for field, frame in fields.items():
                    if frame is None:
                        state.pop(field, None)
                    else:
                        state[field] = dict(frame)
                if not state:
                    del self._progress[(tenant_id, run_id)]
        await self.publish([Wake(tenant_id, run_id, 0, "progress") for run_id in run_ids])

    async def read_progress(self, tenant_id: str, run_id: str) -> dict[str, dict[str, Any]]:
        """The progress of *run_id*: the newest frame of each open scope, by field."""
        with self._lock:
            return dict(self._progress.get((tenant_id, run_id), {}))

    async def clear_progress(self, tenant_id: str, run_id: str) -> None:
        """Remove the progress of *run_id*, which has ended."""
        with self._lock:
            self._progress.pop((tenant_id, run_id), None)

    async def drop_progress_of(self, tenant_id: str, run_ids: Sequence[str], origin_run_id: str) -> None:
        """Remove every field of *origin_run_id* from the progress of each of *run_ids* (see :class:`ProgressChannel`)."""
        with self._lock:
            for run_id in run_ids:
                key = (tenant_id, run_id)
                kept = {
                    field: frame
                    for field, frame in self._progress.get(key, {}).items()
                    if not is_progress_field_of(field, origin_run_id)
                }
                if kept:
                    self._progress[key] = kept
                else:
                    self._progress.pop(key, None)

    async def keeps_nothing_on_disk(self) -> bool:
        """The progress and the answer streams of this channel live in the memory of its process alone."""
        return True

    async def append_answer(
        self, tenant_id: str, run_id: str, frames: Sequence[Mapping[str, Any]], *, begins: bool
    ) -> None:
        """Append *frames* to the answer stream of *run_id* alone, then wake it once (see :class:`AnswerChannel`).

        An entry's id counts on across the streams of the channel, so the first entry of a new attempt comes
        after every entry of the old one.
        """
        key = (tenant_id, run_id)
        with self._lock:
            self._drop_run_out_locked()
            stream = self._answers[key] = [] if begins else self._answers.get(key, [])
            stream.extend((next(self._entry_ids), dict(frame)) for frame in frames)
        await self.publish([Wake(tenant_id, run_id, 0, "answer")])

    async def read_answer(
        self, tenant_id: str, run_id: str, after: str | None = None
    ) -> list[tuple[str, dict[str, Any]]]:
        """The frames of the answer stream of *run_id* after the entry *after*, in order (see :class:`AnswerChannel`)."""
        newer_than = 0 if after is None else int(after)
        with self._lock:
            self._drop_run_out_locked()
            stream = self._answers.get((tenant_id, run_id), [])
            return [(str(entry_id), frame) for entry_id, frame in stream if entry_id > newer_than]

    async def clear_answer(self, tenant_id: str, run_id: str) -> None:
        """Let the answer stream of *run_id*, which has ended, run out :data:`ANSWER_KEPT_AFTER_END_SECONDS` later."""
        key = (tenant_id, run_id)
        with self._lock:
            self._drop_run_out_locked()
            if key in self._answers:
                self._answer_ends[key] = self._clock() + ANSWER_KEPT_AFTER_END_SECONDS

    def _drop_run_out_locked(self) -> None:
        """Drop the answer streams of the runs whose end lies :data:`ANSWER_KEPT_AFTER_END_SECONDS` back."""
        now = self._clock()
        for key in [key for key, until in self._answer_ends.items() if until <= now]:
            del self._answer_ends[key]
            self._answers.pop(key, None)


def progress_field(run_id: str, scope: str, scope_id: str) -> str:
    """The field of one scope in a run's progress, named by the run it comes from first."""
    return f"{run_id}|{scope}|{scope_id}"


def is_progress_field_of(field: str, run_id: str) -> bool:
    """Whether *field* holds a scope of *run_id*: the run :func:`progress_field` names it by first."""
    return field.startswith(f"{run_id}|")


def progress_sender(
    channel: ProgressChannel,
    *,
    tenant_id: str,
    run_id: str,
    ancestor_run_ids: Sequence[str],
    segment_id: str,
    attempt: int,
) -> Callable[[Sequence[ProgressPayload]], Awaitable[None]]:
    """How a segment's publisher sends: each bundle in one write into the progress of the run and of every ancestor.

    A frame names its run, the run's parent, its segment and its attempt, and carries no sequence; the
    frame that ends its scope removes the scope's field instead.
    """
    run_ids = (run_id, *ancestor_run_ids)
    parent_run_id = ancestor_run_ids[0] if ancestor_run_ids else None

    def envelope(frame: ProgressPayload) -> dict[str, Any]:
        return {
            "type": PROGRESS_EVENT,
            "run_id": run_id,
            "parent_run_id": parent_run_id,
            "segment_id": segment_id,
            "attempt": attempt,
            "data": frame.model_dump(mode="json"),
        }

    async def send(frames: Sequence[ProgressPayload]) -> None:
        fields = {
            progress_field(run_id, frame.scope, frame.scope_id): None if frame.final else envelope(frame)
            for frame in frames
        }
        await channel.write_progress(tenant_id, run_ids, fields)

    return send


def answer_sender(
    channel: AnswerChannel,
    *,
    tenant_id: str,
    run_id: str,
    segment_id: str,
    attempt: int,
) -> Callable[[Sequence[BaseModel], bool], Awaitable[None]]:
    """How a segment's answer writer sends: each bundle into the answer stream of its run alone, never of an ancestor.

    A frame names its run, its segment and its attempt. ``begins`` says that the bundle begins a new attempt
    of a message, or a new message, and so takes the place of all the stream held.
    """

    def envelope(frame: BaseModel) -> dict[str, Any]:
        return {
            "type": ANSWER_DELTA_EVENT,
            "run_id": run_id,
            "segment_id": segment_id,
            "attempt": attempt,
            "data": frame.model_dump(mode="json"),
        }

    async def send(frames: Sequence[BaseModel], begins: bool) -> None:
        await channel.append_answer(tenant_id, run_id, [envelope(frame) for frame in frames], begins=begins)

    return send


_active: LiveChannel | None = None
_publishing: set[asyncio.Task[None]] = set()


def active_live_channel() -> LiveChannel | None:
    """The live channel of this process; ``None`` while it has none."""
    return _active


def set_active_live_channel(channel: LiveChannel | None) -> None:
    """Make *channel* the live channel of this process; with ``None`` commits wake nobody."""
    global _active
    _active = channel


def wake_after_commit(session: Any, wake: Wake) -> None:
    """Wake the viewers of *wake*'s run once the transaction of *session* committed.

    One hook per transaction carries the highest sequence of every run the transaction wrote. A
    transaction that rolls back wakes nobody.
    """
    sync_session = session.sync_session
    pending = sync_session.info.get(_PENDING_WAKES)
    if pending is None:
        pending = sync_session.info[_PENDING_WAKES] = {}

        @event.listens_for(sync_session, "after_commit", once=True)
        def _committed(committed_session: Any) -> None:
            _publish_soon(committed_session.info.pop(_PENDING_WAKES, {}))

    key = (wake.tenant_id, wake.run_id)
    pending[key] = max(pending.get(key, 0), wake.sequence)


def _publish_soon(pending: dict[tuple[str, str], int]) -> None:
    """Start publishing the wakes of a commit that just landed; the commit does not wait for it."""
    channel = _active
    if channel is None or not pending:
        return
    wakes = [Wake(tenant_id, run_id, sequence) for (tenant_id, run_id), sequence in pending.items()]
    task = asyncio.get_running_loop().create_task(_publish(channel, wakes))
    _publishing.add(task)
    task.add_done_callback(_publishing.discard)


async def _publish(channel: LiveChannel, wakes: Sequence[Wake]) -> None:
    try:
        await asyncio.wait_for(channel.publish(wakes), WAKE_TIMEOUT_SECONDS)
    except Exception:  # noqa: BLE001 - best effort: the tail's poll reads the rows all the same
        log.warning(
            "Waking the viewers of %d runs failed; they read the new events at their next poll.",
            len(wakes),
            exc_info=True,
        )
