"""The one write path of a run's event log.

``append_events`` writes the events of one run inside a transaction the caller holds: one sequence
allocation, one multi-row INSERT, at most one snapshot UPDATE, and the child projection into the parent's
log in the same transaction. It checks nothing about authority, attempt or terminal state; the caller does.
The flush of the durable store is the caller for events from a running attempt (it checks all three); the
state transitions of the store are the callers for their own events.

Each row records the version of its type's payload model, and a child's event crosses into the parent's log
as the event catalog of the process says (``event_catalog`` in ``runs/shared.py``). The planning of the child
projection (``plan_child_progress`` there) is shared with the in-memory store, which writes the same rows
under its lock instead of in a transaction.

Every run it writes wakes its viewers once the caller's transaction committed (``runs/live_channel.py``),
so each path that writes events wakes them alike: the flush, the transitions, the terminal writes.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, NamedTuple

from sqlalchemy import insert, select, update

from inqtrix.harness.contracts.events import CHILD_PROGRESS_EVENT, PendingEvent
from inqtrix.runs.live_channel import Wake, wake_after_commit
from inqtrix.runs.records import TERMINAL_RUN_STATUSES
from inqtrix.runs.shared import (
    child_link_of,
    event_catalog,
    snapshot_after_events,
    expand_run_event,
    plan_child_progress,
    row_schema_version,
)
from inqtrix.storage.runs_orm import run_events, runs

_TERMINAL_VALUES = tuple(status.value for status in TERMINAL_RUN_STATUSES)

EventRow = tuple[str, dict[str, Any], PendingEvent]
"""One row of the log before it has a sequence: type, payload, and the event it comes from, whose queue time,
segment, attempt and call the row takes. A projection into the parent's log takes those of its source event."""

SourceEvent = tuple[PendingEvent, dict[str, Any] | None]
"""An event handed in, with the snapshot it carries (``None`` when it carries none)."""


class LockedRunPath(NamedTuple):
    """One run's lineage locked root to leaf, and the root authority resolved over it."""

    target: dict[str, Any]
    root: dict[str, Any]
    access: Any | None

    @classmethod
    def of_written_run(cls, run_id: str) -> "LockedRunPath":
        """The path of a run whose row this transaction has just written, and so holds locked."""
        row = {"run_id": run_id}
        return cls(row, row, None)


async def append_events(
    session: Any,
    path: LockedRunPath,
    events: Sequence[PendingEvent],
    *,
    status: str,
    project: bool = False,
) -> dict[str, int]:
    """Write *events* to the log of the run at *path*, in order, in the caller's transaction.

    Args:
        status: The run's status as the events see it (a child's row in its parent's log names it).
        project: Whether the events cross into the log of the direct parent when the run is an agent child.
            A parent that has ended gets no row.

    Returns:
        The runs written, each with the highest sequence it now holds: the run at *path*, and its direct
        parent when a projection crossed. The viewers of each are woken once the transaction committed.
    """
    run_id = path.target["run_id"]
    rows: list[EventRow] = []
    sources: list[SourceEvent] = []
    for event in events:
        carried, expanded = expand_run_event(event.event_type, event.payload)
        sources.append((event, carried))
        rows.extend((event_type, payload, event) for event_type, payload in expanded)
    if not rows:
        return {}
    state = await _write_event_rows(session, run_id, rows)
    written = {run_id: _written(session, state, run_id)}
    last_snapshot = snapshot_after_events(state.snapshot or {}, sources)
    if last_snapshot is not None:
        await session.execute(update(runs).where(runs.c.run_id == run_id).values(snapshot=last_snapshot))
    if not project:
        return written
    link = child_link_of(
        run_id=run_id,
        kind=str(state.kind or "standard"),
        parent_run_id=state.parent_run_id,
        request_payload=dict(state.request_payload or {}),
    )
    if link is None:
        return written
    planned = plan_child_progress(
        link,
        catalog=event_catalog(),
        status=status,
        attempt=int(state.attempt or 0) or None,
        snapshot=dict(state.snapshot or {}),
        sources=sources,
    )
    if not planned:
        return written
    parent_status = (
        await session.execute(
            select(runs.c.status)
            .where(
                runs.c.run_id == link.parent_run_id,
                runs.c.status.notin_(_TERMINAL_VALUES),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if parent_status is None:
        return written
    parent_rows: list[EventRow] = []
    for payload, source in planned:
        for event_type, clean in expand_run_event(CHILD_PROGRESS_EVENT, payload)[1]:
            parent_rows.append((event_type, clean, source))
    parent_state = await _write_event_rows(session, link.parent_run_id, parent_rows)
    written[link.parent_run_id] = _written(session, parent_state, link.parent_run_id)
    return written


def _written(session: Any, state: Any, run_id: str) -> int:
    """The highest sequence of a run this transaction wrote; its viewers wake once the transaction committed."""
    wake_after_commit(session, Wake(state.tenant_id, run_id, state.event_seq))
    return state.event_seq


async def _write_event_rows(session: Any, run_id: str, rows: Sequence[EventRow]) -> Any:
    """Allocate the sequences of *rows* with one UPDATE and insert them with one statement.

    Each row records the version of its type's payload model as the process's event catalog names it, and the
    segment, attempt and call of its source event. Returns the run's row as it stands after the allocation
    (sequence, tenant, lineage, attempt, snapshot).
    """
    catalog = event_catalog()
    state = (
        await session.execute(
            update(runs)
            .where(runs.c.run_id == run_id)
            .values(event_seq=runs.c.event_seq + len(rows))
            .returning(
                runs.c.event_seq,
                runs.c.tenant_id,
                runs.c.kind,
                runs.c.parent_run_id,
                runs.c.request_payload,
                runs.c.attempt,
                runs.c.snapshot,
            )
        )
    ).one()
    first = state.event_seq - len(rows) + 1
    await session.execute(
        insert(run_events).values(
            [
                {
                    "run_id": run_id,
                    "tenant_id": state.tenant_id,
                    "sequence": first + offset,
                    "type": event_type,
                    "created_at": source.created_at,
                    "schema_version": row_schema_version(catalog, event_type),
                    "segment_id": source.segment_id,
                    "attempt": source.attempt,
                    "invocation_id": source.invocation_id,
                    "data": payload,
                }
                for offset, (event_type, payload, source) in enumerate(rows)
            ]
        )
    )
    return state
