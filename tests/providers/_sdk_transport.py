"""Mock transports for the OpenAI SDK clients, on the SDK's own HTTP stack.

Since openai 3.x the SDK runs on ``httpx2``; it still takes an ``httpx`` client,
but only through a path its migration guide calls temporary, so a test on that
path does not exercise the stack production uses. These helpers hand the SDK an
``httpx2`` client whose mock transport calls the test's handler. Handlers stay
as they are: they read the request (both stacks share its interface) and may
answer with an ``httpx.Response``, which is copied into an ``httpx2.Response``.
Our own adapters (Anthropic, the reranker) keep ``httpx`` and its mock.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

import httpx
import httpx2


def _as_httpx2(response: Any) -> httpx2.Response:
    if isinstance(response, httpx2.Response):
        return response
    if isinstance(response, httpx.Response):
        return httpx2.Response(
            response.status_code,
            headers=list(response.headers.multi_items()),
            content=response.content,
        )
    raise TypeError(f"a mock handler answered with {type(response)!r}")


def sdk_async_transport(handler: Callable[[Any], Any]) -> httpx2.MockTransport:
    """An ``httpx2`` mock transport for an async SDK client, served by *handler* (sync or async)."""

    async def serve(request: httpx2.Request) -> httpx2.Response:
        answer = handler(request)
        if inspect.isawaitable(answer):
            answer = await answer
        return _as_httpx2(answer)

    return httpx2.MockTransport(serve)


def sdk_async_client(handler: Callable[[Any], Any]) -> httpx2.AsyncClient:
    """An ``httpx2.AsyncClient`` for an SDK client, served by *handler* (sync or async)."""
    return httpx2.AsyncClient(transport=sdk_async_transport(handler))


def sdk_client(handler: Callable[[Any], Any]) -> httpx2.Client:
    """An ``httpx2.Client`` for a sync SDK client, served by *handler*."""

    def serve(request: httpx2.Request) -> httpx2.Response:
        return _as_httpx2(handler(request))

    return httpx2.Client(transport=httpx2.MockTransport(serve))
