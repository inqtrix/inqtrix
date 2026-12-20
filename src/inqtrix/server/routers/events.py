"""One event stream per browser (``GET /v1/events/stream``): the user's invalidations, runs and indexing jobs.

The request names every subscription with the cursor it resumes after,
``?runs=<run_id>:<after>,…&jobs=<job_id>:<after>,…&user_after=<cursor>``, at most
:data:`MAX_SUBSCRIPTIONS` of them; an empty ``user_after`` starts at the newest invalidation, as
``/v1/user/events`` does without ``Last-Event-ID``. The server keeps no register of subscriptions: a client
whose set changes connects anew from its cursors, to whichever API process.

Each subscription is served as its own stream is (``/v1/runs/{id}/events``,
``/v1/knowledge/indexing-jobs/{id}/events``, ``/v1/user/events``): checked for the requesting user with the
same reads, replayed after its cursor, then fed live from its store's tail or from the user's wake. Every
frame names its subscription in ``stream`` (``run:<id>``, ``job:<id>``, ``user``) and is otherwise that
stream's frame. A subscription its user may not see, also one that stops being visible, gets one
``inqtrix.stream.unavailable`` frame and ends; the others go on.

One frame gate serves the response: every frame passes it, stored, progress and answer frames alike, and so
does the keepalive of a quiet stream, so a revocation ends the whole response within a quarter of a second,
at the first frame after it, or at its next keepalive. The end of a run or a job ends its subscription. A gap
of stored events ends the response, and the client reconnects with all its cursors; so does a tail that
stopped. A live gap ends nothing: it stops the live text of one attempt for this viewer. A response with no
subscription left ends. Each subscription waits on its tail's queue or on the user's wake as a task on the
loop: no thread, and no read of its own.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Coroutine
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from inqtrix.auth.principal import COOKIE_SESSION_MODES, Principal, UserContext
from inqtrix.auth.principal_generation import PrincipalChangedError
from inqtrix.exceptions import RunNotFound
from inqtrix.harness.contracts.events import STREAM_UNAVAILABLE_EVENT
from inqtrix.runs.event_tail import TailSubscription, ends_stream
from inqtrix.runs.indexing_records import TERMINAL_INDEXING_EVENTS, IndexingJobNotFound
from inqtrix.runs.shared import format_sse_event
from inqtrix.server import event_stream
from inqtrix.server.routers import user_events
from inqtrix.server.routers.indexing import authorized_job
from inqtrix.server.routers.runs import MAX_EVENT_SEQUENCE, TERMINAL_EVENTS, event_sequence, live_marker
from inqtrix.server.stream_authorization import live_user_context, viewer_frame_gate
from inqtrix.services.request_parsing import error_response, workspace_id_from_request

if TYPE_CHECKING:
    import uuid

    from inqtrix.auth.permissions import AuthorizationService
    from inqtrix.server.container import AppContainer
    from inqtrix.user_events import UserEventStore

log = logging.getLogger(__name__)

MAX_SUBSCRIPTIONS = 64
"""The most subscriptions one stream names, the user's invalidations counted; a request with more answers 400."""

_UNAVAILABLE = object()
"""A subscription's word that its user may not see it."""

_ENDED = object()
"""A subscription's word that its run or job had ended when its replay was read."""

_Merged = asyncio.Queue[tuple["_Feed", Any]]
"""Where every subscription hands on its frames, one at a time, in the order they come."""


@dataclass(eq=False)
class _Feed:
    """One subscription of a bundled stream: what its frames name, and where they come from."""

    stream: str
    """What its frames name in ``stream``: ``run:<id>``, ``job:<id>`` or ``user``."""
    source: Callable[[_Merged], Coroutine[Any, Any, None]] | None = None
    """Hands on its frames; it runs as a task on the loop."""
    visible: Callable[[UserContext | None], Awaitable[object]] | None = None
    """The read of its own stream that raises once its user may no longer see it; ``None`` for the user's own."""
    tail: TailSubscription | None = None
    last_types: Collection[str] = ()
    """The types of its last frame: the end of its run or job."""
    checked: int = -1
    """The decision of the gate its visibility was last read again at."""
    open: bool = True
    pump: asyncio.Task[None] | None = None

    def frame(self, item: dict[str, Any] | str) -> str:
        """*item* as this subscription sends it; the user's frames come rendered."""
        return item if isinstance(item, str) else format_sse_event({**item, "stream": self.stream})

    def close(self) -> None:
        """End this subscription: its task stops and it leaves its tail."""
        self.open = False
        if self.pump is not None:
            self.pump.cancel()
        if self.tail is not None:
            self.tail.close()


class _Gate:
    """The frame gate of one bundled stream: the viewer's gate for every frame, then the frame's subscription.

    The viewer's gate is that of every event stream (``server/stream_authorization.py``). Each time it reads
    the live credential anew, each subscription is read again for the new user context before its next
    frame goes out, with the read its own stream makes; in between, a subscription that passed stays passed.
    """

    def __init__(
        self,
        permissions: "AuthorizationService",
        principal: Principal,
        admitted: UserContext | None,
        live_context: Callable[[], Awaitable[UserContext | None]],
    ) -> None:
        self._live_context = live_context
        self._context = admitted
        self._decisions = 0
        self._viewer = viewer_frame_gate(permissions, principal, self._viewer_holds)

    async def _viewer_holds(self) -> bool:
        try:
            self._context = await self._live_context()
        except (HTTPException, PrincipalChangedError):
            return False
        self._decisions += 1
        return True

    async def allowed(self) -> bool:
        """Whether the viewer may still get frames; ``False`` ends the stream."""
        return await self._viewer.allowed()

    async def still_visible(self, feed: _Feed) -> bool:
        """Whether the viewer may still see *feed*, as of the gate's last decision."""
        if feed.visible is None or feed.checked == self._decisions:
            return True
        try:
            await feed.visible(self._context)
        except (RunNotFound, IndexingJobNotFound):
            return False
        feed.checked = self._decisions
        return True


def _named_cursors(values: list[str], kind: str) -> dict[str, int]:
    """The subscriptions of one kind, ``<id>:<after>`` items separated by commas.

    Raises:
        ValueError: An item without its id or a cursor that is no sequence number, or an id named twice.
    """
    cursors: dict[str, int] = {}
    for item in ",".join(values).split(","):
        if not item:
            continue
        name, _colon, raw = item.rpartition(":")
        after = event_sequence(raw) if name else None
        if after is None:
            raise ValueError(
                f"Each {kind} subscription is <id>:<after>, with <after> a sequence number from 0 to"
                f" {MAX_EVENT_SEQUENCE}."
            )
        if name in cursors:
            raise ValueError(f"A {kind} subscription is named twice.")
        cursors[name] = after
    return cursors


def _user_cursor(raw: str) -> int | None:
    """The cursor the user's invalidations resume after; ``None`` for an empty value, the newest one.

    Raises:
        ValueError: A value that is no sequence number.
    """
    if not raw:
        return None
    cursor = event_sequence(raw)
    if cursor is None:
        raise ValueError(f"user_after is empty or a sequence number from 0 to {MAX_EVENT_SEQUENCE}.")
    return cursor


async def _unavailable(feed: _Feed, merged: _Merged) -> None:
    await merged.put((feed, _UNAVAILABLE))


async def _pump_tail(
    feed: _Feed, tail: TailSubscription, marker: dict[str, object] | None, merged: _Merged
) -> None:
    """Hand on a run's or a job's replay, then *marker* (a run's), then the live frames until the end or a gap of
    stored events."""
    for event in tail.replay:
        await merged.put((feed, tail.link(event)))
    if tail.terminal:
        await merged.put((feed, _ENDED))
        return
    if marker is not None:
        await merged.put((feed, marker))
    while True:
        frame = await tail.next_frame(None)
        await merged.put((feed, frame))
        if frame is None or ends_stream(frame) or frame["type"] in feed.last_types:
            return


async def _pump_user(
    feed: _Feed, store: "UserEventStore", tenant_id: str, user_id: "uuid.UUID", cursor: int, merged: _Merged
) -> None:
    """Hand on the ready frame, then each page of the user's invalidations as their wake announces it."""
    await merged.put((feed, user_events.ready_frame(user_id, cursor, stream=feed.stream)))
    read_page, read_at = True, user_events.next_check()
    try:
        while True:
            if read_page:
                frames, cursor = await user_events.read_invalidation_frames(
                    store, tenant_id=tenant_id, user_id=user_id, cursor=cursor, stream=feed.stream
                )
                for frame in frames:
                    await merged.put((feed, frame))
            wait = max(0.0, read_at - time.monotonic())
            read_page = await store.wait_for_change(tenant_id=tenant_id, target_user_id=user_id, cursor=cursor, timeout=wait)
            if not read_page and time.monotonic() >= read_at:
                read_page, read_at = True, user_events.next_check()
    except Exception:  # noqa: BLE001 - the response ends, and the client reconnects with all its cursors
        log.warning("Reading the invalidations of a bundled event stream failed; the stream ends.", exc_info=True)
        await merged.put((feed, None))


async def _bundled_frames(feeds: list[_Feed], gate: _Gate, request: Request) -> AsyncIterator[str]:
    """The frames of every subscription in the order they come, each through the gate (see the module)."""
    loop = asyncio.get_running_loop()
    merged: _Merged = asyncio.Queue(maxsize=1)
    for feed in feeds:
        if feed.source is not None:
            feed.pump = loop.create_task(feed.source(merged), name=f"inqtrix-bundled-stream-{feed.stream}")
    next_keepalive = loop.time() + event_stream.KEEPALIVE_SECONDS
    try:
        while any(feed.open for feed in feeds):
            if await request.is_disconnected():
                return
            try:
                async with asyncio.timeout(event_stream.DISCONNECT_CHECK_SECONDS):
                    feed, item = await merged.get()
            except TimeoutError:
                if loop.time() >= next_keepalive:
                    if not await gate.allowed():  # the keepalive passes the gate too
                        return
                    yield ": keepalive\n\n"
                    next_keepalive = loop.time() + event_stream.KEEPALIVE_SECONDS
                continue
            if not feed.open:
                continue
            if item is None:
                # Its tail stopped or its read failed: the client reconnects with all its cursors.
                return
            if item is _ENDED:
                feed.close()
                continue
            elif not await gate.allowed():
                return
            elif item is _UNAVAILABLE or not await gate.still_visible(feed):
                yield format_sse_event({"type": STREAM_UNAVAILABLE_EVENT, "stream": feed.stream})
                feed.close()
            else:
                yield feed.frame(item)
                if isinstance(item, dict) and ends_stream(item):
                    return
                if isinstance(item, dict) and item.get("type") in feed.last_types:
                    feed.close()
            next_keepalive = loop.time() + event_stream.KEEPALIVE_SECONDS
    finally:
        for feed in feeds:
            feed.close()
        pumps = [feed.pump for feed in feeds if feed.pump is not None]
        if pumps:
            await asyncio.wait(pumps)


def build_router(container: "AppContainer") -> APIRouter:
    """Bind the bundled event stream against the container."""
    router = APIRouter()
    run_store = container.run_store
    principal_dep = container.principal_dependency
    user_context_dep = container.user_context_dependency
    permissions = container.permission_service
    # The user's invalidations come where their own stream (``/v1/user/events``) exists.
    invalidations = container.user_event_store if container.auth_provider.mode in COOKIE_SESSION_MODES else None
    knowledge = container.knowledge_service
    indexing = container.indexing_service
    jobs = indexing.job_store if indexing is not None and knowledge is not None else None

    async def _user_feed(principal: Principal, after: int | None) -> _Feed:
        feed = _Feed("user")
        feed.source = partial(_unavailable, feed)
        if invalidations is None or principal.user_id is None:
            return feed
        if after is None:
            after = await invalidations.current_cursor(tenant_id=principal.tenant_id)
        feed.source = partial(_pump_user, feed, invalidations, principal.tenant_id, principal.user_id, after)
        return feed

    async def _run_feed(run_id: str, after: int, workspace_id: str | None, visible_to: UserContext | None) -> _Feed:
        feed = _Feed(
            f"run:{run_id}",
            visible=lambda context: run_store.aget(run_id, workspace_id=workspace_id, visible_to=context),
            last_types=TERMINAL_EVENTS,
        )
        feed.source = partial(_unavailable, feed)
        try:
            feed.tail = await run_store.asubscribe(run_id, workspace_id=workspace_id, visible_to=visible_to, after=after)
        except RunNotFound:
            return feed
        feed.source = partial(_pump_tail, feed, feed.tail, live_marker(run_id))
        return feed

    async def _job_feed(job_id: str, after: int, visible_to: UserContext | None) -> _Feed:
        feed = _Feed(f"job:{job_id}", last_types=TERMINAL_INDEXING_EVENTS)
        feed.source = partial(_unavailable, feed)
        if jobs is None:
            return feed
        feed.visible = lambda context: authorized_job(jobs, knowledge, job_id, visible_to=context)
        try:
            await authorized_job(jobs, knowledge, job_id, visible_to=visible_to)
            feed.tail = await jobs.asubscribe(job_id, after_sequence=after)
        except IndexingJobNotFound:
            return feed
        feed.source = partial(_pump_tail, feed, feed.tail, None)
        return feed

    @router.get("/v1/events/stream")
    async def bundled_event_stream(
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """Stream the named runs, indexing jobs and the user's invalidations as one SSE response."""
        wants_user = "user_after" in req.query_params
        try:
            runs = _named_cursors(req.query_params.getlist("runs"), "run")
            job_cursors = _named_cursors(req.query_params.getlist("jobs"), "job")
            user_after = _user_cursor(req.query_params.get("user_after", ""))
        except ValueError as exc:
            return error_response(400, str(exc), "invalid_request_error")
        if not 0 < len(runs) + len(job_cursors) + int(wants_user) <= MAX_SUBSCRIPTIONS:
            return error_response(
                400, f"A stream names from 1 to {MAX_SUBSCRIPTIONS} subscriptions.", "invalid_request_error"
            )
        try:
            workspace_id = workspace_id_from_request(req)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        feeds: list[_Feed] = []
        try:
            if wants_user:
                feeds.append(await _user_feed(principal, user_after))
            for run_id, after in runs.items():
                feeds.append(await _run_feed(run_id, after, workspace_id, visible_to))
            for job_id, after in job_cursors.items():
                feeds.append(await _job_feed(job_id, after, visible_to))
        except BaseException:
            for feed in feeds:
                feed.close()
            raise
        gate = _Gate(
            permissions, principal, visible_to, partial(live_user_context, principal_dep, req, principal, permissions)
        )

        def _close_all() -> None:
            for feed in feeds:
                feed.close()

        return event_stream.event_stream_response(_bundled_frames(feeds, gate, req), on_end=_close_all)

    return router
