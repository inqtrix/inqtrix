"""User-scoped, content-free cache invalidation stream."""

from __future__ import annotations

import json
import random
import time
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from inqtrix.auth.principal import Principal, resolve_live_principal
from inqtrix.auth.principal_generation import PrincipalChangedError
from inqtrix.services.request_parsing import error_response

if TYPE_CHECKING:
    import uuid

    from inqtrix.server.container import AppContainer
    from inqtrix.user_events import UserEventStore, UserInvalidation

_KEEPALIVE_SECONDS = 5.0
"""How often a quiet stream proves itself alive to the browser and to proxies."""

_CHECK_WINDOW_SECONDS = (45.0, 60.0)
"""When a quiet stream checks its credential and reads its page once. The upper
bound is how long a signed-out or expired session can keep a stream open; only
comments flow in that time. A window, so that tabs reconnecting together after a
restart do not stay in step."""


def _sse_frame(
    event: str,
    payload: dict[str, Any],
    *,
    event_id: int | None = None,
) -> str:
    """Serialize one named SSE frame without exposing domain content."""
    lines = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    lines.append(
        "data: "
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    )
    return "\n".join(lines) + "\n\n"


def _named(payload: dict[str, Any], stream: str | None) -> dict[str, Any]:
    """*payload* naming the subscription of a bundled stream it belongs to, when it has one."""
    return payload if stream is None else {**payload, "stream": stream}


def _invalidation_frame(event: "UserInvalidation", *, stream: str | None = None) -> str:
    payload: dict[str, Any] = {"scope": event.scope}
    if event.resource_type is not None:
        payload["resource_type"] = event.resource_type
    if event.resource_id is not None:
        payload["resource_id"] = event.resource_id
    return _sse_frame("invalidate", _named(payload, stream), event_id=event.id)


def ready_frame(user_id: "uuid.UUID", cursor: int, *, stream: str | None = None) -> str:
    """The first frame of a user's invalidations: whose they are, and the cursor they start after."""
    return _sse_frame("ready", _named({"user_id": str(user_id), "cursor": str(cursor)}, stream))


async def read_invalidation_frames(
    store: "UserEventStore",
    *,
    tenant_id: str,
    user_id: "uuid.UUID",
    cursor: int,
    stream: str | None = None,
) -> tuple[list[str], int]:
    """One page of the user's invalidations after *cursor* as frames, and the cursor after them.

    A cursor that no longer fits gives one ``reset`` frame and moves to the store's current cursor.
    With *stream* every frame names it, as the bundled event stream sends them.
    """
    page = await store.page_after(tenant_id=tenant_id, target_user_id=user_id, cursor=cursor)
    frames: list[str] = []
    if page.reset_required:
        frames.append(_sse_frame("reset", _named({}, stream)))
        cursor = page.current_cursor
    for event in page.events:
        frames.append(_invalidation_frame(event, stream=stream))
        cursor = event.id
    return frames, cursor


def next_check() -> float:
    """When a quiet stream reads its page again, on the monotonic clock; the user's own stream checks its
    credential then too. Only a read finds a cursor that no longer fits: the wake-up compares ids and stays
    silent when they became smaller."""
    return time.monotonic() + random.uniform(*_CHECK_WINDOW_SECONDS)


def build_router(container: "AppContainer") -> APIRouter:
    """Bind the single per-user invalidation stream."""
    store = container.user_event_store
    if store is None:
        raise RuntimeError("user-events router requires a wired event store")
    router = APIRouter()
    principal_dep = container.principal_dependency

    @router.get("/v1/user/events")
    async def user_event_stream(
        request: Request,
        principal: Principal = Depends(principal_dep),
    ):
        """Replay retained invalidations and tail new ones as SSE.

        A request without ``Last-Event-ID`` starts at the current cursor: the
        frontend performs a broad authoritative refetch on every connection,
        so replaying an arbitrary 24-hour history would add load without
        improving correctness. A reconnect carrying a cursor replays newer
        retained invalidations; an expired/foreign cursor receives ``reset``.
        """
        if principal.user_id is None:
            return error_response(404, "Not found", "not_found")
        raw_cursor = request.headers.get("last-event-id")
        if raw_cursor is None or not raw_cursor.strip():
            cursor = await store.current_cursor(tenant_id=principal.tenant_id)
        else:
            try:
                cursor = int(raw_cursor)
            except ValueError:
                return error_response(
                    400,
                    "Last-Event-ID must be a non-negative integer",
                    "invalid_request_error",
                )
            if cursor < 0:
                return error_response(
                    400,
                    "Last-Event-ID must be a non-negative integer",
                    "invalid_request_error",
                )

        expected_user_id = principal.user_id
        tenant_id = principal.tenant_id

        async def _still_authorized() -> bool:
            """Re-resolve credentials before each data frame and each quiet check."""
            try:
                current = await resolve_live_principal(principal_dep, request)
            except (HTTPException, PrincipalChangedError):
                return False
            return (
                current.user_id == expected_user_id
                and current.tenant_id == tenant_id
            )

        async def _events():
            nonlocal cursor
            if not await _still_authorized():
                return
            check_at = next_check()
            yield ready_frame(expected_user_id, cursor)
            read_page = True
            while True:
                if await request.is_disconnected():
                    return
                if read_page:
                    frames, cursor = await read_invalidation_frames(
                        store,
                        tenant_id=tenant_id,
                        user_id=expected_user_id,
                        cursor=cursor,
                    )
                    for frame in frames:
                        if not await _still_authorized():
                            return
                        yield frame
                read_page = await store.wait_for_change(
                    tenant_id=tenant_id,
                    target_user_id=expected_user_id,
                    cursor=cursor,
                    timeout=min(_KEEPALIVE_SECONDS, check_at - time.monotonic()),
                )
                if read_page:
                    continue
                if time.monotonic() >= check_at:
                    if not await _still_authorized():
                        return
                    check_at = next_check()
                    read_page = True
                yield ": keepalive\n\n"

        return StreamingResponse(
            _events(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-store",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return router
