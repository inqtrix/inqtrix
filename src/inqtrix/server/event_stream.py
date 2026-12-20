"""The live part of the run and indexing event streams, written once for both.

After its replay a stream waits for its viewer's frames from the store's tail (``runs/event_tail.py``):
no thread waits for them. Every frame passes the stream's frame gate first, stored, progress and answer
frames alike, and a quiet stream sends a keepalive comment through the same gate, so a revocation ends a
flowing stream within a quarter of a second, at the first frame after it, and a quiet one at its next
keepalive. The stream ends after its last event, after the gap of stored events of a viewer that fell
behind, when the tail stops, or when the client is gone; a live gap ends nothing. Every send has a time
limit: a client that stops reading ends its own stream and holds up nobody.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Collection

from fastapi import Request
from fastapi.responses import StreamingResponse
from starlette.types import Message, Receive, Scope, Send

from inqtrix.runs.event_tail import TailSubscription, ends_stream
from inqtrix.runs.shared import format_sse_event

log = logging.getLogger(__name__)

KEEPALIVE_SECONDS = 5.0
"""A quiet stream sends a keepalive comment this often, each one through the frame gate."""

DISCONNECT_CHECK_SECONDS = 0.5
"""How long a live stream waits for its next frame before it looks whether its client is gone."""

SEND_TIMEOUT_SECONDS = 10.0
"""How long one frame may wait for its client to take it; a viewer that stops reading ends there."""


class _ViewerStalled(Exception):
    """A frame waited longer than its send limit for the client to take it."""


class TimedStreamingResponse(StreamingResponse):
    """A stream whose every send has a time limit, so a viewer that stops reading holds up nobody.

    The generator waits in its ``yield`` while the frame goes out, so the limit sits around the send.
    A stalled viewer's stream ends there; its generator is closed at once, and *on_end* runs however the
    response ended, also when its generator never started.
    """

    def __init__(self, *args: object, on_end: Callable[[], None] | None = None, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self._on_end = on_end

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def timed_send(message: Message) -> None:
            try:
                await asyncio.wait_for(send(message), SEND_TIMEOUT_SECONDS)
            except TimeoutError:
                raise _ViewerStalled from None

        try:
            await super().__call__(scope, receive, timed_send)
        except _ViewerStalled:
            log.warning(
                "An event stream ended: its client took no frame for %.0f s.", SEND_TIMEOUT_SECONDS
            )
        finally:
            close = getattr(self.body_iterator, "aclose", None)
            if close is not None:
                await close()
            if self._on_end is not None:
                self._on_end()


def event_stream_response(frames: AsyncIterator[str], *, on_end: Callable[[], None]) -> TimedStreamingResponse:
    """The SSE response over *frames*: every send within its limit, and *on_end* however the response ended."""
    return TimedStreamingResponse(
        frames,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
        on_end=on_end,
    )


async def live_frames(
    subscription: TailSubscription,
    request: Request,
    authorized: Callable[[], Awaitable[bool]],
    last_types: Collection[str],
) -> AsyncIterator[str]:
    """The live frames of *subscription* as SSE text, each one only while *authorized* allows it.

    Ends after a frame whose type is in *last_types* or after the gap of stored events, when the tail
    stopped, when the client is gone, or when the gate refuses.
    """
    loop = asyncio.get_running_loop()
    next_heartbeat = loop.time() + KEEPALIVE_SECONDS
    while True:
        if await request.is_disconnected():
            return
        # The store's tail hands this viewer its frames on the loop: no thread waits for them.
        frame = await subscription.next_frame(DISCONNECT_CHECK_SECONDS)
        if frame is None:
            if subscription.ended:
                return
            if loop.time() >= next_heartbeat:
                if not await authorized():
                    return
                # SSE comments keep proxy/client readers active without creating a second event
                # vocabulary or consuming sequence numbers.
                yield ": keepalive\n\n"
                next_heartbeat = loop.time() + KEEPALIVE_SECONDS
            continue
        if not await authorized():
            return
        yield format_sse_event(frame)
        next_heartbeat = loop.time() + KEEPALIVE_SECONDS
        if frame["type"] in last_types or ends_stream(frame):
            return
