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
from inqtrix.harness.contracts.events import TOOL_ATTEMPT_EVENT

_SEGMENTS = itertools.count(1)

UNRESOLVED_OWNER = object()
"""An owner whose visibility could not be resolved: every read without a pinned ceiling is refused."""


async def _admitted() -> None:
    """A probe that admits every call."""


class _NoDocuments:
    """The artifact port of a test segment that writes no documents."""

    async def upsert(self, **kwargs: Any) -> Any:
        raise AssertionError("this test segment writes no documents")

    async def get(self, artifact_id: str) -> Any:
        raise AssertionError("this test segment reads no documents")

    async def list_for_session(self) -> tuple[Any, ...]:
        raise AssertionError("this test segment lists no documents")


class _NoEvents:
    """The event port of a test segment: it takes the attempt markers of the call path, no other event."""

    def __init__(self) -> None:
        self.attempts: list[dict[str, Any]] = []

    async def emit(self, event_type: str, data: Any) -> bool:
        if event_type != TOOL_ATTEMPT_EVENT:
            raise AssertionError("this test segment emits no event through its port")
        self.attempts.append(dict(data))
        return True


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
        provider_retry_observer: Callable[[dict[str, object]], None] | None = None,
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
                "provider_retry_observer": provider_retry_observer,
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

    def provider_retry_observer(self, ctx: ExecutionContext) -> Any:
        return self._value(ctx, "provider_retry_observer")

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


async def read_in_kernel_segment(ctx: ExecutionContext, call: Callable[[], Awaitable[Any]], *, principal: Any = None,
                                 visible_to: Any = None) -> Any:
    """Await *call* as if the kernel segment of *ctx* ran it, for a host that answers from that segment."""
    from inqtrix.agents.kernel.deps import KernelDeps, bound_kernel_deps, set_kernel_deps

    previous = bound_kernel_deps()
    set_kernel_deps(KernelDeps(
        run_id=ctx.run_id, control=None, platform=None, llm=None, model=None, reasoning_effort=None,
        timeout=1, execution=ctx, principal=principal, visible_to=visible_to,
    ))
    try:
        return await call()
    finally:
        set_kernel_deps(previous)
