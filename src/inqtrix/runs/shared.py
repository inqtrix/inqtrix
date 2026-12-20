"""Pure helpers shared by every run-store backend.

The byte-level wire contract (run summary keys, SSE event envelope, the
run's snapshot set by the event that carries it) is pinned by
``tests/contract/``. Both the in-memory store and the Postgres store build
summaries and read events through these functions, so the contract has
exactly one implementation.
"""

from __future__ import annotations

import functools
import json
import time
from collections.abc import Callable, Coroutine, Sequence
from typing import Any, Mapping, NamedTuple, Protocol, TypeVar

from inqtrix import aio
from inqtrix.auth.permissions import SharePermission
from inqtrix.runtime_logging import sanitize_event_payload
from inqtrix.text import QUESTION_CLIP_MARK
from inqtrix.harness.contracts.events import (
    BUDGET_UPDATED_EVENT,
    CHILD_PROGRESS_EVENT,
    PAYLOAD_SCHEMA_VERSION,
    RUN_STARTED_EVENT,
    USER_CANCEL_REASONS,
    EventTypeSpec,
    PendingEvent,
)


_T = TypeVar("_T")

# String form of the terminal lifecycle statuses. Single source of truth:
# ``inqtrix.runs.records.TERMINAL_RUN_STATUSES`` derives its enum set from
# this value set (this module must stay import-free of the server layer).
TERMINAL_RUN_STATUS_VALUES = frozenset({"completed", "failed", "cancelled"})

RETENTION_SWEEP_SECONDS = 60.0
"""How often the API process runs a store's maintenance pass (``sweep``), so a
retention window holds within about this long; a durable store's reads leave
it to this pass."""

EVENT_PAGE_LIMIT = 1000
"""The most stored events one replay read returns: the page size of the
``?format=json`` read (its default and its ceiling) and of every read a
stream's replay is made of."""


class RunEventCatalog(Protocol):
    """What a store reads of the event catalog (``inqtrix.harness.EventCatalog``) when it writes a run's log."""

    def __contains__(self, event_type: object) -> bool: ...

    def spec(self, event_type: str) -> EventTypeSpec: ...

    def crosses_to_parent(self, event_type: str, payload: Mapping[str, Any], *, role_child: bool) -> bool: ...

    def parent_fields(
        self, event_type: str, payload: Mapping[str, Any], *, snapshot: Mapping[str, Any]
    ) -> dict[str, Any]: ...


_event_catalog: RunEventCatalog | None = None


def set_event_catalog(catalog: RunEventCatalog) -> None:
    """Make *catalog* the event catalog this process writes run logs against; the composition root sets it."""
    global _event_catalog
    _event_catalog = catalog


def event_catalog() -> RunEventCatalog:
    """The event catalog this process writes run logs against.

    Raises:
        RuntimeError: The process set none, so no store could write a row's version or a child's projection.
    """
    if _event_catalog is None:
        raise RuntimeError("No event catalog is set for this process; the composition root sets it at start.")
    return _event_catalog


def row_schema_version(catalog: RunEventCatalog, event_type: str) -> int:
    """The version a row of *event_type* records: its catalog entry's.

    A type the catalog does not name records the first version: the stored form of a type no code sends any
    more, which a store still takes.
    """
    return catalog.spec(event_type).schema_version if event_type in catalog else PAYLOAD_SCHEMA_VERSION


class RunRecordView(Protocol):
    """Attribute surface a record must offer to be summarized.

    Satisfied by the in-memory ``RunRecord`` dataclass and the row
    view the Postgres store builds from a ``runs`` row — ``status``
    may be the ``RunStatus`` enum or its string value.
    """

    run_id: str
    status: Any
    question: str
    stack_name: str
    workspace_id: str | None
    mode: str
    agent_overrides: dict[str, Any]
    created_at: float
    started_at: float | None
    finished_at: float | None
    snapshot: dict[str, Any]
    error: dict[str, Any] | None
    # ``cancel_requested`` is an OPTIONAL additive attribute read via
    # ``getattr`` with a False default, so record views that predate the
    # field keep summarizing unchanged.


def status_value(status: Any) -> str:
    """String form of a status that may be an enum or already a string."""
    return getattr(status, "value", status)


def run_segment_id(run_id: str, ordinal: int) -> str:
    """Stable public identity for one execution segment of a run."""
    suffix = run_id.removeprefix("run_")[-20:]
    return f"seg_{suffix}_{ordinal}"


def answer_artifact_id(run_id: str) -> str:
    """Stable run-local artifact identity for one native answer."""
    return f"art_{run_id[-12:]}_answer"


def answer_publication_id(run_id: str) -> str:
    """Stable event-publication identity for one native answer."""
    return f"pub_{run_id[-12:]}_answer"


def answer_draft_id(run_id: str) -> str:
    """Stable event identity for the one draft of a native answer."""
    return f"drf_{run_id[-12:]}_answer"


def access_annotation(
    shared: Any,
    *,
    owner_user_id: Any,
) -> dict[str, Any]:
    """Canonical public access object for one visible run."""
    if shared is not None:
        return {"mode": "shared", "permission": shared.value}
    if owner_user_id is None:
        return {"mode": "unscoped"}
    return {"mode": "owner"}


def access_permits_edit(access: Mapping[str, Any] | None) -> bool:
    """Whether a run summary's ``access`` annotation permits mutation.

    The consumer twin of :func:`access_annotation` — produce and consume of
    the ``access`` wire shape live in one file so they cannot drift. Missing or
    unknown annotations fail closed. A shared annotation permits mutation only
    with the sole mutable direct-share permission, ``edit``.
    """
    if access is None:
        return False
    if access.get("mode") in {"owner", "unscoped"}:
        return True
    if access.get("mode") != "shared":
        return False
    try:
        return SharePermission(access.get("permission")).at_least(SharePermission.EDIT)
    except ValueError:
        return False


QUESTION_COLUMN_LIMIT = 500


def clipped_question(question: str) -> str:
    """Bounded summary/row question with a VISIBLE cut (no silent caps).

    The full text always survives in ``request_payload`` for execution
    and replay; this bound only keeps list/summary rows small. A cut
    that hides itself lets a delegated assignment end mid-word on the
    gate card — the marker tells every consumer that more exists.
    """
    if len(question) <= QUESTION_COLUMN_LIMIT:
        return question
    return question[:QUESTION_COLUMN_LIMIT] + QUESTION_CLIP_MARK


def question_was_clipped(record: Any) -> bool:
    """Whether this row's stored question is a cut of what was asked.

    Decided by COMPARING the column against the durable payload, never by
    sniffing a trailing ellipsis: a user may legitimately end a question
    with one, and guessing would put a dead "show more" on their text. The
    column is a cut when it differs from what was asked and what was asked
    is at least as long. Lengths alone would miss a question one character
    over the limit: its cut is the limit plus the mark, exactly as long as
    the question itself.
    """
    full = getattr(record, "question_full", None)
    return bool(full) and full != record.question and len(full) >= len(record.question)


def build_run_summary(
    record: RunRecordView,
    *,
    queue_position: int | None,
    access: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Public run summary — the 17-key wire shape of ``/v1/runs``.

    *access* is the required canonical ``unscoped|owner|shared`` annotation.

    Agent-tree keys (``kind``, ``parent_run_id``, ``root_run_id``,
    ``session_id``) follow the same rule: emitted ONLY when non-default,
    so a standard run's summary carries none of them. Read via
    ``getattr`` with defaults so record views that predate the fields
    keep summarizing.

    ``cancel_requested`` follows the same additive rule: emitted only as
    ``True`` and only while the run is still non-terminal, letting
    clients render a "cancelling" state (and gate delete flows) without
    a new status enum value.

    ``last_event_sequence`` is the run's event allocator at the moment
    this summary was read, and it exists because a summary and the run's
    event stream are two views of the same run that a client consumes at
    once. A summary is a snapshot of the row; the stream keeps moving.
    Without a position, a client cannot tell a summary that is NEWER than
    what it has streamed from one that is already behind -- and the
    decision endpoints return a summary read inside the transaction that
    re-queues the run, so theirs is behind by construction: the worker
    picks the run up milliseconds later. A client that writes such a
    status over its streamed state shows "queued" for a run that is
    working. Every run carries it, whatever its kind: the client lays
    summary and stream over each other for every run, and after a broken
    frame chain it resets the run from its summary.

    ``question_clipped`` is additive in the same way, and deliberately
    carries only the FLAG: the whole point of ``clipped_question`` is to
    keep list rows small, so the full text stays behind the single-run
    read (``GET /v1/runs/{id}`` adds ``question_full``). The flag is what
    lets a client offer "show more" without guessing from an ellipsis.
    """
    now = time.time()
    elapsed = run_elapsed_seconds(record, now=now)
    cancel_requested = bool(getattr(record, "cancel_requested", False)) and (
        status_value(record.status) not in TERMINAL_RUN_STATUS_VALUES
    )
    agent_tree: dict[str, Any] = {}
    kind = getattr(record, "kind", "standard") or "standard"
    if kind != "standard":
        agent_tree["kind"] = kind
        agent_tree["children_url"] = f"/v1/runs/{record.run_id}/children"
        agent_tree["artifacts_url"] = f"/v1/runs/{record.run_id}/artifacts"
    for key in ("parent_run_id", "root_run_id", "session_id", "origin_key", "work_profile"):
        value = getattr(record, key, None)
        if value:
            agent_tree[key] = value
    if question_was_clipped(record):
        agent_tree["question_clipped"] = True
    segment_count = max(0, int(getattr(record, "segment_count", 0) or 0))
    status = status_value(record.status)
    active_seconds = max(0.0, float(getattr(record, "active_seconds", 0.0) or 0.0))
    active_started_at = getattr(record, "active_started_at", None)
    if status == "running" and active_started_at is not None:
        active_seconds += max(0.0, now - float(active_started_at))
    waiting_seconds = max(0.0, float(getattr(record, "waiting_seconds", 0.0) or 0.0))
    waiting_since = getattr(record, "waiting_since", None)
    if (
        status in {"waiting_for_approval", "waiting_for_input", "waiting_for_children"}
        and waiting_since is not None
    ):
        waiting_seconds += max(0.0, now - float(waiting_since))
    queued_seconds = max(0.0, float(getattr(record, "queued_seconds", 0.0) or 0.0))
    queued_since = getattr(record, "queued_since", None)
    if status == "queued" and queued_since is not None:
        queued_seconds += max(0.0, now - float(queued_since))
    # Agent runs can park and resume repeatedly. Expose their timing split so
    # the UI and audit trail can distinguish active work from explicit waits;
    # a standard run's summary carries none.
    runtime_timing = (
        {
            "total_seconds": elapsed,
            "active_seconds": round(active_seconds, 2),
            "waiting_seconds": round(waiting_seconds, 2),
            **({"queued_since": queued_since if queued_since is not None else record.created_at}
               if status == "queued" else {}),
            "queued_seconds": round(queued_seconds, 2),
            "segment_count": segment_count,
            "resume_count": max(0, segment_count - 1),
            "current_segment_id": getattr(record, "current_segment_id", None),
        }
        if kind != "standard"
        else None
    )
    return {
        "run_id": record.run_id,
        "status": status_value(record.status),
        "queue_position": queue_position,
        "question": record.question,
        "stack": record.stack_name,
        "workspace_id": record.workspace_id,
        "mode": record.mode,
        "agent_overrides": dict(record.agent_overrides),
        "created_at": record.created_at,
        "started_at": record.started_at,
        "finished_at": record.finished_at,
        "elapsed_seconds": elapsed,
        "snapshot": dict(record.snapshot),
        "error": dict(record.error) if record.error else None,
        "events_url": f"/v1/runs/{record.run_id}/events",
        "result_url": f"/v1/runs/{record.run_id}/result",
        "last_event_sequence": int(getattr(record, "event_seq", 0) or 0),
        **agent_tree,
        **({"timing": runtime_timing} if runtime_timing is not None else {}),
        **({"cancel_requested": True} if cancel_requested else {}),
        **({"access": access} if access is not None else {}),
    }


def run_list_summary(summary: dict[str, Any]) -> dict[str, Any]:
    """A run summary as the run list (``GET /v1/runs``) carries it: its snapshot without ``execution``.

    The execution part is the large part of an agent run's snapshot (mode, model, source policy, tool
    counters, limits), and a client gets it from the run's event stream, its replay and the single-run
    read. The rest of the snapshot stays in the list while surfaces read it there. Every other read keeps
    the whole snapshot: the single run, ``/children``, the decision routes and the runs of a session the
    agent builds its context from.
    """
    snapshot = summary.get("snapshot")
    if not isinstance(snapshot, dict) or "execution" not in snapshot:
        return summary
    return {
        **summary,
        "snapshot": {key: value for key, value in snapshot.items() if key != "execution"},
    }


ADMIN_CANCEL_REASON = "cancelled_by_admin"
"""The reason a run's cancel carries when an instance admin ended it because
this server cannot run its binding; its active children say
``parent_cancelled``."""

BINDING_ASKED_STATUS = "cancel_requested"
"""How the operator list of run bindings counts a running run whose cancel is
already requested: apart from the runs an admin cancel still ends, so it is not
offered, asked or audited a second time."""


def terminal_audit_outcome(status: str, reason: str | None) -> str:
    """The outcome of a run's terminal audit row.

    A completed run and a stop the user asked for did what was asked:
    ``success``. Every other end is a ``failure``; the action
    (``run.cancelled``) keeps a stop apart from a completion.
    """
    if status == "completed" or (
        status == "cancelled" and reason in USER_CANCEL_REASONS
    ):
        return "success"
    return "failure"


def binding_overview_payload(
    counts: Mapping[tuple[str, str, int], int],
    listed: list[tuple[str, str, str, int]],
    *,
    total: int,
) -> dict[str, Any]:
    """The operator list of run bindings in the shape both stores return.

    Args:
        counts: Open runs per ``(mode, status, workflow_contract)``.
        listed: The named runs as ``(run_id, mode, status, workflow_contract)``,
            already ordered and cut to the limit.
        total: How many runs matched before the cut.
    """
    return {
        "counts": [
            {"mode": mode, "status": status, "workflow_contract": contract, "runs": runs}
            for (mode, status, contract), runs in sorted(counts.items())
        ],
        "runs": [
            {"run_id": run_id, "mode": mode, "status": status, "workflow_contract": contract}
            for run_id, mode, status, contract in listed
        ],
        "runs_total": total,
        "truncated": total > len(listed),
    }


def run_elapsed_seconds(
    record: RunRecordView,
    *,
    now: float | None = None,
) -> float | None:
    """Project durable wall time without applying public visibility.

    Run workers need this value while the owned row is still executing. The
    calculation is shared with the public summary, but callers must obtain the
    record through their store's internal lifecycle read rather than routing a
    worker through the user-facing authorization surface.
    """

    if record.started_at is None:
        return None
    current = time.time() if now is None else float(now)
    end = record.finished_at if record.finished_at is not None else current
    return round(max(0.0, float(end) - float(record.started_at)), 2)


def stored_event(
    *,
    event_type: str,
    run_id: str,
    sequence: int,
    created_at: float,
    schema_version: int,
    segment_id: str | None,
    attempt: int | None,
    invocation_id: str | None,
    data: dict[str, Any],
) -> dict[str, Any]:
    """One row of a run's log as every read of either store delivers it: replay, JSON page, tail and ring.

    Beside its type, place and payload a row names the version of its payload model, the segment and the
    attempt that wrote it and the call it belongs to. Each of the last three is ``None`` where no segment
    wrote the row (a state transition, the user's own write) or the row is older than these fields. The
    delivery adds ``prev_sequence`` (:class:`FrameChain`).
    """
    return {
        "type": event_type,
        "run_id": run_id,
        "sequence": sequence,
        "created_at": created_at,
        "schema_version": schema_version,
        "segment_id": segment_id,
        "attempt": attempt,
        "invocation_id": invocation_id,
        "data": data,
    }


class FrameChain:
    """The ``prev_sequence`` of every frame one response delivers.

    Each frame names the sequence of the frame the same response delivered
    before it; the first frame of a response to ``after=N`` names ``N``, also
    when row ``N`` no longer exists. The chain belongs to the delivery and is
    never stored: a reader whose last sequence lies below a frame's
    ``prev_sequence`` has missed a frame of this delivery.
    """

    def __init__(self, after: int) -> None:
        self._last = after

    def link(self, event: dict[str, Any]) -> dict[str, Any]:
        """A copy of *event* carrying its ``prev_sequence``; the stored row stays untouched."""
        linked = {**event, "prev_sequence": self._last}
        self._last = event["sequence"]
        return linked


def child_progress_payload(
    catalog: RunEventCatalog,
    *,
    child_run_id: str,
    parent_task_id: str,
    run_status: str,
    event_type: str,
    payload: dict[str, Any],
    snapshot: Mapping[str, Any] | None = None,
    attempt: int | None = None,
    research_question: str | None = None,
) -> dict[str, Any]:
    """The row a child's event writes into its direct parent's log, with the fields its catalog entry names.

    The child's own stream stays the detailed record: of the event, the parent's row carries only what the
    entry's ``projected_fields`` name (``EventCatalog.parent_fields``), never a provider payload or the
    child's whole state. *snapshot* is the child's snapshot as it stands.

    The row names the child's place in the parent's tree: ``path`` (the runs from the parent's child down to
    the event's run, today the child alone), ``depth`` (1 for a child) and ``parent_invocation_id``, the
    parent's call that started the branch: the part of the task id before its first ``:`` (a delegation's
    task id is ``<invocation_id>:<index>``). Its ``attempt`` is the child task's.
    """
    clean = sanitize_event_payload(event_type, dict(payload))
    row: dict[str, Any] = {
        **catalog.parent_fields(event_type, clean, snapshot=dict(snapshot or {})),
        "task_id": parent_task_id,
        "child_run_id": child_run_id,
        "path": [child_run_id],
        "depth": 1,
        "parent_invocation_id": parent_task_id.split(":", 1)[0],
        "run_status": run_status,
        "event_type": event_type,
        "updated_at": time.time(),
    }
    if attempt is not None:
        row["attempt"] = max(1, int(attempt))
    # The admitted assignment can differ from the tool preview after an edit at approval.
    if event_type == RUN_STARTED_EVENT and research_question:
        row["research_question"] = research_question
    return sanitize_event_payload(CHILD_PROGRESS_EVENT, row)


def snapshot_with_budget(
    stored: Mapping[str, Any], snapshot: dict[str, Any],
) -> dict[str, Any]:
    """The workflow owns its snapshot, the account owns the budget within it."""
    if "budget" in stored:
        return {**snapshot, "budget": stored["budget"]}
    return snapshot


def snapshot_after_events(
    stored: Mapping[str, Any], sources: Sequence[tuple[PendingEvent, dict[str, Any] | None]],
) -> dict[str, Any] | None:
    """Combine the last workflow and budget changes in the same write."""
    snapshot = None
    budget = None
    for event, carried in sources:
        if event.event_type == BUDGET_UPDATED_EVENT:
            budget = event.payload
        elif carried is not None:
            snapshot = carried
    if budget is not None:
        return {**(stored if snapshot is None else snapshot), "budget": budget}
    return snapshot_with_budget(stored, snapshot) if snapshot is not None else None


def expand_run_event(
    event_type: str,
    payload: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[tuple[str, dict[str, Any]]]]:
    """Sanitize one event and read the run's snapshot it carries.

    Any payload whose ``snapshot`` value is a dict sets the run's stored
    snapshot; the event carries it itself, and no row of its own goes
    before it. A child's row in its parent's log carries the child's
    snapshot, never the parent's.

    Args:
        event_type: The event's type.
        payload: Raw event payload (sanitized here, never trusted).

    Returns:
        ``(new_snapshot, events)`` where ``new_snapshot`` is the dict
        to store on the run (``None`` when the payload carried no
        snapshot) and ``events`` the ``(type, clean_payload)`` rows to
        append: the event's own.
    """
    clean_payload = sanitize_event_payload(event_type, dict(payload))
    snapshot = clean_payload.get("snapshot")
    new_snapshot = dict(snapshot) if isinstance(snapshot, dict) and event_type != CHILD_PROGRESS_EVENT else None
    return new_snapshot, [(event_type, clean_payload)]


class ChildLink(NamedTuple):
    """What a child run needs to project its events into the log of its parent."""

    child_run_id: str
    parent_run_id: str
    parent_task_id: str
    logical_attempt: int
    work_profile: str | None
    research_question: str | None


def child_link_of(
    *,
    run_id: str,
    kind: str,
    parent_run_id: str | None,
    request_payload: dict[str, Any],
) -> ChildLink | None:
    """The link of an agent child to its parent task, read from its request body; ``None`` for any other run."""
    body = request_payload.get("body") or {}
    if not isinstance(body, dict):
        return None
    parent_task_id = str(body.get("parent_task_id") or "")
    if kind != "agent_child" or not parent_run_id or not parent_task_id:
        return None
    question = request_payload.get("question")
    return ChildLink(
        child_run_id=run_id,
        parent_run_id=parent_run_id,
        parent_task_id=parent_task_id,
        logical_attempt=int(body.get("parent_task_attempt", 0) or 0),
        work_profile=str(body.get("work_profile") or "") or None,
        research_question=(
            question if body.get("mode") == "research" and ":" not in parent_task_id and isinstance(question, str)
            else None
        ),
    )


def plan_child_progress(
    link: ChildLink,
    *,
    catalog: RunEventCatalog,
    status: str,
    attempt: int | None,
    snapshot: dict[str, Any],
    sources: Sequence[tuple[PendingEvent, dict[str, Any] | None]],
) -> list[tuple[dict[str, Any], PendingEvent]]:
    """The parent-bound projection of a bundle: at most one payload per source event, in order, each with its source.

    An event crosses where *catalog* says so; projected is only to the direct parent. *sources* pairs each
    event with the snapshot it carries (``None`` when none). Each payload is built with the snapshot of its
    own event: the one it carries, else the last one an earlier event of the bundle carried, else *snapshot*
    (the stored one). The companion row of a snapshot is never a source. The parent's row takes its source's
    queue time, segment, attempt and call.
    """
    planned: list[tuple[dict[str, Any], PendingEvent]] = []
    running = dict(snapshot)
    for event, carried in sources:
        if carried is not None:
            running = carried
        # The gate reads the child EVENT's payload and whether the child is a kernel role run.
        if not catalog.crosses_to_parent(event.event_type, event.payload, role_child=bool(link.work_profile)):
            continue
        planned.append(
            (
                child_progress_payload(
                    catalog,
                    child_run_id=link.child_run_id,
                    parent_task_id=link.parent_task_id,
                    run_status=status,
                    event_type=event.event_type,
                    payload=event.payload,
                    snapshot=running,
                    attempt=link.logical_attempt or attempt,
                    research_question=link.research_question,
                ),
                event,
            )
        )
    return planned


def format_sse_event(event: dict[str, Any]) -> str:
    """Render one run event as a Server-Sent Event frame."""
    event_type = str(event.get("type") or "message")
    data = json.dumps(event, ensure_ascii=False, default=str)
    return f"event: {event_type}\ndata: {data}\n\n"


def bridge_to_loop(method: Callable[..., Coroutine[Any, Any, _T]]) -> Callable[..., _T]:
    """The name sync code on a thread uses for an async store operation."""

    name = method.__name__

    @functools.wraps(method)
    def bridged(self: Any, *args: Any, **kwargs: Any) -> _T:
        return self._call(getattr(self, name)(*args, **kwargs))

    return bridged


def inline_on_loop(method: Callable[..., _T]) -> Callable[..., Coroutine[Any, Any, _T]]:
    """The name code on the loop uses for an operation of an in-memory store.

    Such a store has no I/O of its own to wait for, so the operation simply runs here,
    under its lock. Whoever holds that lock holds this loop too, so nothing holds it
    across work that takes long.
    """

    name = method.__name__

    @functools.wraps(method)
    async def inline(self: Any, *args: Any, **kwargs: Any) -> _T:
        return getattr(self, name)(*args, **kwargs)

    return inline


def on_transition_lane(method: Callable[..., _T]) -> Callable[..., Coroutine[Any, Any, _T]]:
    """The name code on the loop uses for a memory operation that runs its caller's callback."""

    name = method.__name__

    @functools.wraps(method)
    async def on_lane(self: Any, *args: Any, **kwargs: Any) -> _T:
        return await aio.run_legacy_segment(
            functools.partial(getattr(self, name), *args, **kwargs)
        )

    return on_lane


def finish_inline(coro: Coroutine[Any, Any, _T]) -> _T:
    """Run a coroutine of an in-memory store to its end right here, without a loop.

    It has nothing to wait for, so it never suspends. It stays on this thread and under
    this thread's lock; a hop to the loop would have to wait for that same lock.

    Raises:
        RuntimeError: The coroutine suspended after all, which only a loop could serve.
    """
    try:
        coro.send(None)
    except StopIteration as finished:
        return finished.value
    coro.close()
    raise RuntimeError("a coroutine of an in-memory store suspended; only a loop can serve that")
