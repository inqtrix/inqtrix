"""The run event catalog and the emitter of a segment.

The catalog names every type a run may send, built once from the harness and the plugins: what it
publishes, and which of a child's events cross into its parent's log with which fields. The emitter
queues a segment's events and writes them in bundles through one flusher task.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import threading
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from typing import Any

from pydantic import BaseModel

from inqtrix.harness.contracts.events import (
    CORE_EVENT_TYPES,
    TOOL_FINISHED_EVENT,
    Durability,
    EmittedEvent,
    EventOutcome,
    EventTypeSpec,
    OpenEventPayload,
    PendingEvent,
)
from inqtrix.harness.contracts.plugins import PluginManifest

log = logging.getLogger(__name__)

FLUSH_INTERVAL_SECONDS = 0.25
FLUSH_MAX_BYTES = 2048
FLUSH_MAX_EVENTS = 32

CHILD_TOOL_PROGRESS_EVERY = 5
"""A kernel role child's settled tool steps cross to its parent at its first call and every fifth one after,
counted by each call's position in the role's sequence of calls: a review reads up to its ceiling of calls,
and each crossing locks and appends to the parent's log. The line moves in steps, never per call."""

_ROW_FIELDS = frozenset({"message", "current_node", "error", "tool_calls"})
"""The fields of a parent's row that fixed rules read (:meth:`EventCatalog.parent_fields`)."""

_SCHEMA_PROSE = frozenset({"title", "description"})
_SCHEMA_NAME_MAPS = frozenset({"properties", "$defs"})


class UnknownEventType(LookupError):
    """A run sent a type no catalog entry names."""


class RetiredEventType(ValueError):
    """A run sent a type the catalog keeps only so that stored runs replay (``EventTypeSpec.retired_in``)."""


class EmitterUnusable(RuntimeError):
    """The segment's event stream took no further events: a flush failed, or a newer attempt owns the run."""


class EventCatalog:
    """The event types of the harness and of every registered plugin, by name."""

    def __init__(self, specs: dict[str, EventTypeSpec]) -> None:
        self._specs = specs

    @classmethod
    def build(cls, manifests: Iterable[PluginManifest]) -> EventCatalog:
        """The catalog of the harness's types and those the *manifests* declare.

        Raises:
            ValueError: A name is declared twice, or a plugin declares a type outside its own prefix; the
                message names every one.
        """
        specs: dict[str, EventTypeSpec] = {}
        errors: list[str] = []
        declared = [(None, spec) for spec in CORE_EVENT_TYPES]
        declared += [(manifest, spec) for manifest in manifests for spec in manifest.events]
        for manifest, spec in declared:
            if spec.event_type in specs:
                errors.append(f"event type {spec.event_type!r} is declared twice")
                continue
            if manifest is not None:
                prefix = f"inqtrix.{manifest.plugin_id}."
                if not spec.event_type.startswith(prefix) or spec.owner != manifest.plugin_id:
                    errors.append(f"plugin {manifest.plugin_id!r} declares {spec.event_type!r} outside {prefix!r}")
                    continue
            specs[spec.event_type] = spec
        if errors:
            raise ValueError("The event catalog breaks its rules: " + "; ".join(errors))
        return cls(specs)

    def __contains__(self, event_type: object) -> bool:
        return event_type in self._specs

    def spec(self, event_type: str) -> EventTypeSpec:
        """The entry of *event_type*.

        Raises:
            UnknownEventType: No entry names it.
        """
        try:
            return self._specs[event_type]
        except KeyError:
            raise UnknownEventType(f"Run event type {event_type!r} is not in the catalog.") from None

    def manifest(self) -> list[dict[str, Any]]:
        """Every type as ``/v1/capabilities`` publishes it, in the catalog's order.

        Each entry names the type, its owner, its durability, the version and the schema hash of its payload
        model, the field the desk keeps one row per entity by, whether and with which fields it crosses into
        a parent's log, and how the desk shows it where it has no handler of its own.
        """
        return [
            {
                "type": spec.event_type,
                "owner": spec.owner,
                "durability": spec.durability.value,
                "schema_version": spec.schema_version,
                "schema_hash": _schema_hash(spec.payload_model),
                "entity_key": spec.entity_key,
                "child_visible": spec.child_visible,
                "projected_fields": sorted(spec.projected_fields),
                "presentation": {
                    "timeline": spec.presentation.timeline,
                    "label_key": spec.presentation.label_key,
                    "detail_fields": list(spec.presentation.detail_fields),
                },
            }
            for spec in self._specs.values()
        ]

    def crosses_to_parent(self, event_type: str, payload: Mapping[str, Any], *, role_child: bool) -> bool:
        """Whether a child's event of *event_type* crosses into the log of its direct parent.

        A type crosses where its entry is ``child_visible``. A settled tool step crosses only from a kernel
        role child (*role_child*), at its first call and every :data:`CHILD_TOOL_PROGRESS_EVERY`-th by the
        call's position (``call_ordinal``), so a batch of parallel calls that settles with one shared counter
        still crosses; a step without its position stays (fail closed), and the role's typed result call
        (``result_call``) is no step. A type outside the catalog never crosses.
        """
        spec = self._specs.get(event_type)
        if spec is None or not spec.child_visible:
            return False
        if event_type != TOOL_FINISHED_EVENT:
            return True
        ordinal = payload.get("call_ordinal")
        if not role_child or payload.get("result_call") or not _is_count(ordinal) or ordinal < 1:
            return False
        return ordinal == 1 or ordinal % CHILD_TOOL_PROGRESS_EVERY == 0

    def parent_fields(
        self, event_type: str, payload: Mapping[str, Any], *, snapshot: Mapping[str, Any]
    ) -> dict[str, Any]:
        """The fields a child's event of *event_type* gives its row in the parent's log: those its entry names.

        *snapshot* is the child's snapshot as it stands; an event that carries one of its own reads that.
        A named field the payload does not hold, or holds as ``None``, is left out; a key of a group crosses
        as the group holds it; a group that keeps nothing is left out. The row's own fields follow fixed
        rules: ``message`` is the first text of the event's
        ``message``, ``label`` or ``last_message``, else of the snapshot's ``last_message``; ``current_node``
        is the snapshot's node; ``error`` keeps an error's type and message, a text being its message; and
        ``tool_calls`` is the server's count of the child's calls in the event's own snapshot, ``None``
        where it carries none.

        Raises:
            UnknownEventType: No entry names *event_type*.
        """
        fields = self.spec(event_type).projected_fields
        carried = payload.get("snapshot")
        source = {**payload, "snapshot": carried if isinstance(carried, Mapping) else snapshot}
        row: dict[str, Any] = {}
        for name in fields:
            target, _, origin = name.partition("=")
            group, _, key = target.partition(".")
            if not key:
                if target not in _ROW_FIELDS and source.get(target) is not None:
                    row[target] = source[target]
            elif origin:
                if source.get(origin) is not None:
                    row.setdefault(group, {})[key] = source[origin]
            else:
                nested = source.get(group)
                if isinstance(nested, Mapping) and key in nested:
                    row.setdefault(group, {})[key] = nested[key]
        selected = row.get("snapshot", {})
        if "message" in fields:
            line = next(
                (
                    str(value).strip()
                    for value in (
                        payload.get("message"),
                        payload.get("label"),
                        payload.get("last_message"),
                        selected.get("last_message"),
                    )
                    if value and str(value).strip()
                ),
                "",
            )
            if line:
                row["message"] = line
        if "current_node" in fields and selected.get("current_node"):
            row["current_node"] = selected["current_node"]
        if "error" in fields:
            error = payload.get("error")
            if isinstance(error, Mapping):
                row["error"] = {key: error[key] for key in ("type", "message") if error.get(key)}
            elif error:
                row["error"] = {"message": str(error)}
        if "tool_calls" in fields:
            row["tool_calls"] = _tool_calls_used(payload)
        return row


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _tool_calls_used(payload: Mapping[str, Any]) -> int | None:
    """The server's count of a child's tool calls after this one, from the event's own snapshot."""
    snapshot = payload.get("snapshot")
    execution = snapshot.get("execution") if isinstance(snapshot, Mapping) else None
    limits = execution.get("limits") if isinstance(execution, Mapping) else None
    calls = limits.get("tool_calls") if isinstance(limits, Mapping) else None
    used = calls.get("used") if isinstance(calls, Mapping) else None
    return used if _is_count(used) and used >= 0 else None


def _structural(schema: Any) -> Any:
    """A JSON schema without its prose; under ``properties`` and ``$defs`` the keys are names and stay."""
    if isinstance(schema, dict):
        return {
            key: {name: _structural(item) for name, item in value.items()}
            if key in _SCHEMA_NAME_MAPS and isinstance(value, dict)
            else _structural(value)
            for key, value in schema.items()
            if key not in _SCHEMA_PROSE
        }
    if isinstance(schema, list):
        return [_structural(item) for item in schema]
    return schema


@functools.cache
def _schema_hash(model: type[BaseModel]) -> str:
    """The digest of a payload model's schema: a field added, removed or retyped changes it, a reworded docstring not."""
    text = json.dumps(_structural(model.model_json_schema()), sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


Flush = Callable[[Sequence[PendingEvent]], Awaitable[Sequence[EventOutcome]]]
"""Writes a bundle of one run's events and says what became of each, in order."""


def _invocation_of(data: Mapping[str, Any]) -> str | None:
    """The call an event belongs to: the ``invocation_id`` its payload names, ``None`` where it names none."""
    invocation_id = data.get("invocation_id")
    return invocation_id if isinstance(invocation_id, str) and invocation_id else None


class EventEmitter:
    """The event queue of one kernel segment, with the one flusher task that writes it.

    ``emit`` is synchronous and thread-safe: the segment's loop and the transition lane both call it, and
    the order of each caller's events is kept. The flusher writes a bundle after
    :data:`FLUSH_INTERVAL_SECONDS`, :data:`FLUSH_MAX_BYTES` or :data:`FLUSH_MAX_EVENTS`, and at once when
    :meth:`flush` asks. Where an effect must come after its events, the caller awaits :meth:`flush` first.

    A flush that fails, or that finds a newer attempt owning the run, makes the emitter unusable: later
    ``emit`` and ``flush`` calls raise, and nothing is written again. The segment then ends without a
    terminal write.

    Args:
        flush: Writes one bundle of the segment's run and returns one outcome per event.
        catalog: The event types a segment may send.
        segment_id: The segment whose events these are; every event names it.
        attempt: The attempt of that segment (its binding's); every event names it.
    """

    def __init__(
        self,
        flush: Flush,
        catalog: EventCatalog,
        *,
        segment_id: str,
        attempt: int,
        interval: float = FLUSH_INTERVAL_SECONDS,
        max_bytes: int = FLUSH_MAX_BYTES,
        max_events: int = FLUSH_MAX_EVENTS,
    ) -> None:
        self._write_bundle = flush
        self._catalog = catalog
        self._segment_id = segment_id
        self._attempt = attempt
        self._interval = interval
        self._max_bytes = max_bytes
        self._max_events = max_events
        self._lock = threading.Lock()
        self._buffer: list[tuple[PendingEvent, EmittedEvent]] = []
        self._buffered_bytes = 0
        self._oldest = 0.0
        self._urgent = False
        self._enqueued = 0
        self._written = 0
        self._unreported: list[EmittedEvent] = []
        self._waiters: list[tuple[int, asyncio.Future[None]]] = []
        self._unusable: BaseException | str | None = None
        self._closed = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def closed(self) -> bool:
        """Whether the segment ended: the flusher is gone and no event is taken."""
        return self._closed

    @property
    def unusable(self) -> bool:
        """Whether a flush failed or found a newer attempt owning the run; it stays so after the segment ends."""
        with self._lock:
            return self._unusable is not None

    def start(self) -> None:
        """Start the flusher on the running loop; the segment calls it once, where it begins."""
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._task = self._loop.create_task(self._run(), name="inqtrix-event-flusher")

    def emit(self, event_type: str, data: Mapping[str, Any]) -> EmittedEvent:
        """Queue one event, stamped with the time it is queued, the segment and its attempt.

        An event whose payload names its call (``invocation_id``) belongs to that call and names it too.
        A transient type never enters the run's log: progress has its one path, the segment's progress
        publisher (``harness.progress``). A retired type is no longer sent at all. A type with a payload model of
        its own enters the log only as that model allows.

        Raises:
            UnknownEventType: The type is not in the catalog.
            RetiredEventType: The type is retired.
            ValueError: The type is transient.
            ValidationError: The payload breaks the model of its type.
            EmitterUnusable: An earlier flush failed or was superseded, or the segment ended.
        """
        spec = self._catalog.spec(event_type)
        if spec.retired_in is not None:
            raise RetiredEventType(
                f"Run event type {event_type!r} is retired since {spec.retired_in}; only stored runs carry it."
            )
        if spec.durability is Durability.TRANSIENT:
            raise ValueError(f"Run event type {event_type!r} is transient and never enters the run's log.")
        if spec.payload_model is not OpenEventPayload:
            spec.payload_model.model_validate(data)
        event = PendingEvent(
            event_type,
            dict(data),
            time.time(),
            segment_id=self._segment_id,
            attempt=self._attempt,
            invocation_id=_invocation_of(data),
        )
        ticket = EmittedEvent()
        with self._lock:
            self._check_usable_locked()
            if not self._buffer:
                self._oldest = time.monotonic()
            self._buffer.append((event, ticket))
            self._unreported.append(ticket)
            self._enqueued += 1
            self._buffered_bytes += len(repr(event.payload))
            if len(self._buffer) >= self._max_events or self._buffered_bytes >= self._max_bytes:
                self._urgent = True
            wake = len(self._buffer) == 1 or self._urgent
        if wake:
            self._poke()
        return ticket

    async def flush(self) -> list[EventOutcome]:
        """Write everything queued so far; give the outcome of each event queued since the last call.

        Raises:
            EmitterUnusable: An earlier flush failed or was superseded.
            Exception: The bundle's write failed; the stream is unusable from then on.
        """
        loop = asyncio.get_running_loop()
        future: asyncio.Future[None] | None = None
        with self._lock:
            self._check_usable_locked()
            target = self._enqueued
            reported, self._unreported = self._unreported, []
            if self._written < target:
                self._urgent = True
                future = loop.create_future()
                self._waiters.append((target, future))
        if future is not None:
            self._poke()
            await asyncio.shield(future)
        return [ticket.outcome for ticket in reported if ticket.outcome is not None]

    def check_usable(self) -> None:
        """Raise unless the stream still takes events: a flush that just ran may have found it superseded."""
        with self._lock:
            self._check_usable_locked()

    async def aclose(self) -> None:
        """End the segment's stream: write what is queued, then end the flusher.

        A stream that is already unusable has written all it will; nothing is raised for it here.
        """
        task = self._task
        try:
            with self._lock:
                usable = self._unusable is None
            if usable and task is not None:
                await self.flush()
        except Exception:  # noqa: BLE001 — the failure is already logged and the segment ends without a terminal write
            pass
        finally:
            with self._lock:
                self._closed = True
            if task is not None:
                try:
                    self._poke()
                    await asyncio.wait({task})
                finally:
                    # Only a caller that is itself cancelled gets here with the flusher still running.
                    task.cancel()

    def _check_usable_locked(self) -> None:
        if self._closed:
            raise EmitterUnusable("The segment's event stream has ended.")
        if self._unusable is not None:
            cause = self._unusable
            raise EmitterUnusable(
                f"The segment's event stream is unusable: {cause if isinstance(cause, str) else type(cause).__name__}."
            ) from (cause if isinstance(cause, BaseException) else None)

    def _poke(self) -> None:
        loop, wake = self._loop, self._wake
        if loop is None or wake is None:
            raise RuntimeError("The event emitter was not started.")
        with contextlib.suppress(RuntimeError):  # a closed loop has no flusher left to wake
            loop.call_soon_threadsafe(wake.set)

    async def _run(self) -> None:
        wake = self._wake
        assert wake is not None
        while True:
            await wake.wait()
            wake.clear()
            while True:
                with self._lock:
                    pending, urgent = bool(self._buffer), self._urgent
                    delay = self._oldest + self._interval - time.monotonic()
                    closed = self._closed
                if not pending:
                    if closed:
                        return
                    break
                if not urgent and delay > 0:
                    try:
                        await asyncio.wait_for(wake.wait(), delay)
                    except TimeoutError:
                        pass
                    else:
                        wake.clear()
                        continue
                if not await self._write():
                    return

    async def _write(self) -> bool:
        """Write the queued bundle once; ``False`` where the stream is unusable from now on."""
        with self._lock:
            batch, self._buffer = self._buffer, []
            self._buffered_bytes = 0
            self._urgent = False
        if not batch:
            return True
        try:
            outcomes = list(await self._write_bundle([event for event, _ in batch]))
            if len(outcomes) != len(batch):
                raise RuntimeError("The event flush answered for another number of events than it was given.")
        except Exception as exc:  # noqa: BLE001 — every failure ends the stream the same way
            log.warning(
                "The segment's event flush failed (detail_code=event_flush_failed, events=%d, error_type=%s); "
                "the segment ends without a terminal write.",
                len(batch),
                type(exc).__name__,
            )
            self._finish(len(batch), exc)
            return False
        superseded = False
        for (_, ticket), outcome in zip(batch, outcomes, strict=True):
            ticket.outcome = outcome
            superseded = superseded or outcome is EventOutcome.SUPERSEDED
        self._finish(len(batch), None, superseded=superseded)
        return not superseded

    def _finish(self, count: int, error: Exception | None, *, superseded: bool = False) -> None:
        with self._lock:
            self._written += count
            if error is not None or superseded:
                # Nothing queued meanwhile is ever written: the stream ends, and its waiters are released.
                self._unusable = error if error is not None else "a newer attempt owns the run"
                for _, ticket in self._buffer:
                    ticket.outcome = EventOutcome.SUPERSEDED if superseded else None
                self._buffer = []
                self._written = self._enqueued
            done = [pair for pair in self._waiters if pair[0] <= self._written]
            self._waiters = [pair for pair in self._waiters if pair not in done]
        for _, future in done:
            if future.done():
                continue
            if error is not None:
                future.set_exception(error)
            else:
                future.set_result(None)
