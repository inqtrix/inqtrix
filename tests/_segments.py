"""Segment contexts for tests that call capabilities outside a kernel segment.

:class:`SegmentsHost` stands in for the host: every context it opens carries its
own subjects, which the host hands back for exactly that context. A test builds its
catalogs with one host and opens one context per caller it plays.
"""

from __future__ import annotations

import itertools
import threading
from collections.abc import Awaitable, Callable
from typing import Any

from inqtrix.harness import KeyedLocks
from inqtrix.harness.contracts.context import ExecutionContext, ScopePins
from inqtrix.harness.contracts.events import TOOL_ATTEMPT_EVENT, EmittedEvent, EventOutcome

_SEGMENTS = itertools.count(1)

UNRESOLVED_OWNER = object()
"""An owner whose visibility could not be resolved: every read without a pinned ceiling is refused."""


async def _admitted() -> None:
    """A probe that admits every call."""


class _NoDocuments:
    """The artifact port of a test segment that writes no documents."""

    async def upsert(self, **kwargs: Any) -> Any:
        raise AssertionError("this test segment writes no documents")

    async def get(self, artifact_id: str, *, require_revision: int | None = None) -> Any:
        raise AssertionError("this test segment reads no documents")

    async def list_for_session(self) -> tuple[Any, ...]:
        raise AssertionError("this test segment lists no documents")


class _NoEvents:
    """The event port of a test segment: it takes the attempt markers of the call path, no other event."""

    def __init__(self) -> None:
        self.attempts: list[dict[str, Any]] = []

    def emit(self, event_type: str, data: Any) -> EmittedEvent:
        if event_type != TOOL_ATTEMPT_EVENT:
            raise AssertionError("this test segment emits no event through its port")
        self.attempts.append(dict(data))
        ticket = EmittedEvent()
        ticket.outcome = EventOutcome.LANDED
        return ticket

    async def flush(self) -> list[EventOutcome]:
        return []


def as_probe(check: Callable[[], None] | None) -> Callable[[], Awaitable[None]]:
    """The awaited probe of a sync *check*; ``None`` admits every call."""
    if check is None:
        return _admitted

    async def probe() -> None:
        check()

    return probe


class SegmentsHost:
    """A host whose every context carries the subjects it was opened with."""

    def __init__(self) -> None:
        self._values: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def open(
        self,
        *,
        principal: Any = None,
        visible_to: Any = None,
        owner_visible_to: Any = None,
        search_provider: Any = None,
        run_id: str = "",
        session_id: str | None = None,
        knowledge_collection_ids: frozenset[str] | None = None,
        target_document_id: str | None = None,
        workspace_id: str | None = None,
        skill_revisions: dict[str, int] | None = None,
        authority_check: Callable[[], Awaitable[None]] | None = None,
        artifacts: Any = None,
        events: Any = None,
        cancellation: Any = None,
    ) -> ExecutionContext:
        """A fresh segment context; the host answers its subjects."""
        segment_id = f"seg_test_{next(_SEGMENTS)}"
        with self._lock:
            self._values[segment_id] = {
                "principal": principal,
                "visible_to": visible_to,
                "owner_visible_to": owner_visible_to,
                "search_provider": search_provider,
            }
        user_id = getattr(principal, "user_id", None)
        return ExecutionContext(
            tenant_id=getattr(principal, "tenant_id", None) or "default",
            actor_user_id=str(user_id) if user_id is not None else None,
            owner_user_id=str(user_id) if user_id is not None else None,
            actor_scopes=frozenset(getattr(principal, "scopes", ()) or ()),
            run_id=run_id,
            session_id=session_id,
            segment_id=segment_id,
            attempt=1,
            stack_name="default",
            pins=ScopePins(
                knowledge_collection_ids=knowledge_collection_ids,
                skill_revisions=skill_revisions or {},
                target_document_id=target_document_id,
                workspace_id=workspace_id,
            ),
            cancellation=cancellation or threading.Event(),
            authority_check=authority_check or _admitted,
            artifacts=artifacts or _NoDocuments(),
            events=events or _NoEvents(),
            locks=KeyedLocks(),
            host=self,
        )

    def _value(self, ctx: ExecutionContext, name: str) -> Any:
        with self._lock:
            values = self._values.get(ctx.segment_id)
        if values is None:
            raise RuntimeError(f"No test segment is bound to the context of segment {ctx.segment_id}.")
        return values[name]

    def principal(self, ctx: ExecutionContext) -> Any:
        return self._value(ctx, "principal")

    def visible_to(self, ctx: ExecutionContext) -> Any:
        return self._value(ctx, "visible_to")

    def subjects(self, ctx: ExecutionContext) -> tuple[Any, ...] | None:
        owner = self._value(ctx, "owner_visible_to")
        if owner is UNRESOLVED_OWNER:
            return None
        actor = self._value(ctx, "visible_to")
        return (actor,) if owner is None else (actor, owner)

    def search_provider(self, ctx: ExecutionContext) -> Any:
        return self._value(ctx, "search_provider")

    def reopen(self, ctx: ExecutionContext, **changes: Any) -> ExecutionContext:
        """A fresh context like *ctx*, with *changes* to its subjects, its run or its pins."""
        with self._lock:
            values = dict(self._values[ctx.segment_id])
        fields: dict[str, Any] = {
            **values,
            "run_id": ctx.run_id,
            "session_id": ctx.session_id,
            "knowledge_collection_ids": ctx.pins.knowledge_collection_ids,
            "target_document_id": ctx.pins.target_document_id,
            "workspace_id": ctx.pins.workspace_id,
            "skill_revisions": dict(ctx.pins.skill_revisions),
            "authority_check": ctx.authority_check,
            "artifacts": ctx.artifacts,
            "events": ctx.events,
            "cancellation": ctx.cancellation,
        }
        fields.update(changes)
        return self.open(**fields)


def lend_subjects(deps: Any) -> None:
    """Hand the subjects a test host holds for *deps*' context to deps that name none.

    The kernel's segment opener hands a segment's subjects to its deps, and the kernel's host
    answers from them; a test that opens its segment with a test host gets the same.
    """
    from inqtrix.agents.run_access import OWNER_UNRESOLVED, SAME_AS_ACTOR

    ctx = deps.execution
    host = getattr(ctx, "host", None)
    if not isinstance(host, SegmentsHost):
        return
    with host._lock:
        values = dict(host._values[ctx.segment_id])
    for name in ("principal", "visible_to", "search_provider"):
        if getattr(deps, name, None) is None:
            setattr(deps, name, values[name])
    owner = values["owner_visible_to"]
    if getattr(deps, "owner_visible_to", SAME_AS_ACTOR) is SAME_AS_ACTOR and owner is not None:
        deps.owner_visible_to = OWNER_UNRESOLVED if owner is UNRESOLVED_OWNER else owner


def kernel_phases(rows: list[Any] | None = None) -> Any:
    """The phases of a kernel run outside a segment: their rows go to *rows*, by default nowhere."""
    from contextlib import nullcontext

    from inqtrix.agents.kernel.algorithm import KERNEL_PHASES
    from inqtrix.harness import EventPhaseReporter, phase_progress

    return EventPhaseReporter(
        KERNEL_PHASES,
        emit=rows.append if rows is not None else (lambda row: None),
        progress=phase_progress(None),
        span=lambda phase_id, purpose: nullcontext(),
    )


def stream_context(
    aemit: Callable[[str, dict[str, Any]], Awaitable[None]],
    *,
    counters: Any = None,
    coverage: Any = None,
    preview: Any = None,
    phases: Any = None,
    progress: Any = None,
) -> Any:
    """The context the stream of a segment's graph reads, over stand-ins of the product.

    Its counters (fresh by default), the product's event channel *aemit*, the run a tool row's
    preview reads (*preview*, by default a run that knows no titles), the ledger a new
    result's coverage goes to (*coverage*, fresh by default), the run's phases (*phases*, by
    default the kernel's, whose rows go nowhere) and the segment's progress publisher
    (*progress*, by default none).
    """
    from types import SimpleNamespace

    from inqtrix.agents.context_sources import SourceCoverageLedger
    from inqtrix.harness.contracts.operations import PreviewContext
    from inqtrix.harness.contracts.segments import SegmentCounters

    ledger = coverage if coverage is not None else SourceCoverageLedger()
    run = preview if preview is not None else PreviewContext(run_id="run", language="de", title_of=lambda item_id: "")
    product = SimpleNamespace(aemit=aemit, preview_context=lambda: run, absorb_coverage=ledger.absorb_many)
    return SimpleNamespace(
        execution=SimpleNamespace(progress=progress),
        counters=counters if counters is not None else SegmentCounters(),
        product=product,
        phases=phases if phases is not None else kernel_phases(),
    )
