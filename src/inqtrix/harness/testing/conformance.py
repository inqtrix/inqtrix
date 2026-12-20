"""Contract checks of the host ports, the same for every adapter.

Each check is an async function that drives ports and raises :class:`AssertionError`
at the first broken promise. The test suite runs them against the memory and the
Postgres adapters; a host of its own can run them against its adapters.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any

from inqtrix.harness.contracts.errors import ErrorCode, OperationError
from inqtrix.harness.contracts.events import EventOutcome
from inqtrix.harness.contracts.ports import (
    ArtifactNotFound,
    ArtifactPort,
    RunAttemptFenced,
    ArtifactRevisionConflict,
    ChildRunPort,
    ClarificationNotFound,
    ClarificationRecord,
    EventSinkPort,
    InteractionPort,
)
from inqtrix.harness.testing import PROBE_EVENT

if TYPE_CHECKING:
    from inqtrix.harness.contracts.context import ExecutionContext
    from inqtrix.harness.contracts.workflows import ChildRequest

ReadEvents = Callable[[], Awaitable[list[Mapping[str, Any]]]]
"""Reads the run's events in order, each with ``type`` and ``data``."""


async def _write(port: ArtifactPort, artifact_id: str, text: str, expected_revision: int | None):
    return await port.upsert(
        kind="deliverable",
        title="Probe",
        content_markdown=text,
        payload={"deliverable_kind": "memo"},
        refs=(),
        artifact_id=artifact_id,
        expected_revision=expected_revision,
    )


async def _refused(call: Awaitable[Any], error: type[BaseException], what: str) -> BaseException:
    try:
        await call
    except error as exc:
        return exc
    raise AssertionError(f"{what} was not refused with {error.__name__}")


async def check_artifact_documents(port: ArtifactPort, *, artifact_id: str) -> None:
    """A document is created once and only under its id, read with its body, revised under its revision and listed without it.

    Args:
        port: The port of a segment in a session.
        artifact_id: An id no document of the session carries yet.
    """
    listed_before = {record.artifact_id for record in await port.list_for_session()}
    await _refused(_write(port, "", "Ohne Kennung", 0), ValueError, "a create without an id")
    await _refused(_write(port, "", "Ohne Kennung", None), ValueError, "a write without an id")
    assert {record.artifact_id for record in await port.list_for_session()} == listed_before
    created = await _write(port, artifact_id, "Erster Stand", 0)
    assert created.revision == 1, created
    assert (await port.get(artifact_id)).content_markdown == "Erster Stand"
    twice = await _refused(_write(port, artifact_id, "Doppelt", 0), ArtifactRevisionConflict, "a second create")
    assert getattr(twice, "current_revision", None) == 1, twice
    revised = await _write(port, artifact_id, "Zweiter Stand", 1)
    assert revised.revision == 2, revised
    stale = await _refused(_write(port, artifact_id, "Veraltet", 1), ArtifactRevisionConflict, "a stale revision")
    assert getattr(stale, "current_revision", None) == 2, stale
    assert (await port.get(artifact_id)).content_markdown == "Zweiter Stand"
    listed = [record for record in await port.list_for_session() if record.artifact_id == artifact_id]
    assert len(listed) == 1, listed
    assert listed[0].revision == 2 and listed[0].content_markdown == "", listed[0]
    await _refused(port.get(artifact_id + "_unknown"), ArtifactNotFound, "a read of an unknown id")


async def check_unreadable_run(reader: ArtifactPort, writer: ArtifactPort, *, artifact_id: str) -> None:
    """A document whose run the reading segment may not read reads as missing, for an update and a create too.

    A create under its id must not answer with a conflict, which would name its revision.

    Args:
        reader: The port of a segment that may not read the writer's run.
        writer: The port of a segment of another run in the same session.
        artifact_id: An id no document of the session carries yet.
    """
    await _write(writer, artifact_id, "Fremder Stand", 0)
    await _refused(reader.get(artifact_id), ArtifactNotFound, "a read of an unreadable run's document")
    assert artifact_id not in {record.artifact_id for record in await reader.list_for_session()}
    await _refused(_write(reader, artifact_id, "Überschrieben", 1), ArtifactNotFound, "an update of it")
    await _refused(_write(reader, artifact_id, "Angelegt", 0), ArtifactNotFound, "a create under its id")
    kept = await writer.get(artifact_id)
    assert kept.revision == 1 and kept.content_markdown == "Fremder Stand", kept


async def check_other_session(port: ArtifactPort, other: ArtifactPort, *, artifact_id: str) -> None:
    """A document of another session reads as missing, for an update and a create too.

    Args:
        port: The port that writes the document.
        other: The port of a segment in another session.
        artifact_id: An id no document carries yet.
    """
    await _write(port, artifact_id, "Eigener Stand", 0)
    await _refused(other.get(artifact_id), ArtifactNotFound, "a read across sessions")
    await _refused(_write(other, artifact_id, "Übergriff", 1), ArtifactNotFound, "an update across sessions")
    await _refused(_write(other, artifact_id, "Angelegt", 0), ArtifactNotFound, "a create across sessions")
    assert (await port.get(artifact_id)).revision == 1


async def check_without_session(port: ArtifactPort, *, artifact_id: str) -> None:
    """A segment without a session creates its document with the run, but reads and lists none.

    Args:
        port: The port of a segment of a run without a session.
        artifact_id: An id no document carries yet.
    """
    created = await _write(port, artifact_id, "Ohne Sitzung", 0)
    assert created.session_id is None and created.revision == 1, created
    await _refused(port.get(artifact_id), ArtifactNotFound, "a read without a session")
    assert await port.list_for_session() == ()


async def check_artifact_fence(stale: ArtifactPort, current: ArtifactPort, *, artifact_id: str) -> None:
    """A write under a superseded attempt is fenced and leaves no document.

    Args:
        stale: The port bound to an attempt that no longer owns the run.
        current: The port bound to the attempt that owns it.
        artifact_id: An id no document carries yet.
    """
    await _refused(_write(stale, artifact_id, "Zombie", 0), RunAttemptFenced, "a superseded attempt's write")
    await _refused(current.get(artifact_id), ArtifactNotFound, "a read of the fenced document")
    assert (await _write(current, artifact_id, "Gültig", 0)).revision == 1


async def check_event_sink(port: EventSinkPort, read_events: ReadEvents) -> None:
    """Two events reach the run's stream in order, with their data, and the flush says that each landed.

    Args:
        port: The event port of a running segment.
        read_events: Reads the run's events.
    """
    before = len(await read_events())
    first, second = port.emit(PROBE_EVENT, {"probe": 1}), port.emit(PROBE_EVENT, {"probe": 2})
    outcomes = await port.flush()
    assert outcomes == [EventOutcome.LANDED, EventOutcome.LANDED], outcomes
    assert (first.outcome, second.outcome) == (EventOutcome.LANDED, EventOutcome.LANDED)
    new = (await read_events())[before:]
    assert [(event.get("type"), dict(event.get("data") or {}).get("probe")) for event in new] == [
        (PROBE_EVENT, 1),
        (PROBE_EVENT, 2),
    ], new


async def check_event_fence(stale: EventSinkPort, read_events: ReadEvents) -> None:
    """An event of a superseded attempt never reaches the run's stream, and the flush says it was superseded.

    Args:
        stale: The event port bound to an attempt that no longer owns the run.
        read_events: Reads the run's events.
    """
    before = len(await read_events())
    stale.emit(PROBE_EVENT, {"probe": "superseded"})
    outcomes = await stale.flush()
    assert len(await read_events()) == before, "an event of a superseded attempt reached the run"
    assert outcomes == [EventOutcome.SUPERSEDED], "the flush did not say that it dropped the event"


async def check_interaction_rounds(
    port: InteractionPort, other: InteractionPort, *, other_run_id: str, clarification_id: str
) -> None:
    """A round is stored once under its id, for the port's own run, and only that run reads it.

    Args:
        port: The interaction port of one run.
        other: The interaction port of another run.
        other_run_id: The run of *other*. The round names it, and the port stores the round for its own run all the
            same.
        clarification_id: An id no round carries yet.
    """
    await _refused(port.get(clarification_id), ClarificationNotFound, "a read of a round never asked")
    asked = ClarificationRecord(
        clarification_id=clarification_id, run_id=other_run_id, question="Which year?", default_assumption="2026"
    )
    stored = await port.ensure_clarification(asked)
    assert stored.run_id != other_run_id, "the round was stored for the run it named, not for the port's run"
    assert stored.status == "pending", stored
    again = await port.ensure_clarification(dataclasses.replace(asked, question="Another question?"))
    assert again.question == "Which year?", "a second ask under the same id replaced the round"
    assert (await port.get(clarification_id)).question == "Which year?"
    await _refused(other.get(clarification_id), ClarificationNotFound, "a read of another run's round")


async def check_child_runs(
    port: ChildRunPort, ctx: "ExecutionContext", *, first: "ChildRequest", second: "ChildRequest"
) -> None:
    """A child starts once per origin key, ``find`` names it and submits nothing, and a full queue starts none.

    Args:
        port: The child port of a running parent whose run queue has room for exactly one more run.
        ctx: The parent's context.
        first: A request under an origin key no child of the parent carries yet.
        second: A request under another such key.
    """
    assert await port.find(ctx, first.origin_key) is None, "find named a child before any was submitted"
    started = await port.submit_once(ctx, first)
    assert await port.find(ctx, first.origin_key) == started
    assert await port.submit_once(ctx, first) == started, "a second call under the same key started another child"
    full = await _refused(port.submit_once(ctx, second), OperationError, "a submission to a full run queue")
    code = getattr(full, "code", None)
    assert code is ErrorCode.RESOURCE_UNAVAILABLE, f"a full queue was named {code}"
    assert await port.find(ctx, second.origin_key) is None, "a refused submission left a child"
