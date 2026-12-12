"""Run a coroutine, or a compiled kernel graph, the way a process owner runs its loop."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any, TypeVar

from inqtrix import aio

T = TypeVar("T")


def run_on_configured_loop(coro: Coroutine[Any, Any, T], *, legacy_segment_workers: int = 16) -> T:
    """``asyncio.run`` with the lanes a worker's or an API's loop has."""

    async def main() -> T:
        loop = asyncio.get_running_loop()
        aio.configure_loop(
            loop,
            blocking_workers=16,
            provider_workers=16,
            legacy_segment_workers=legacy_segment_workers,
            watch=False,
        )
        try:
            return await coro
        finally:
            aio.close_loop(loop)

    return asyncio.run(main())


class AwaitedRunnable:
    """A runnable of the kernel (its compiled graph, a tool, the bridge's model) that a synchronous test drives as a run does.

    ``invoke`` and ``stream`` run ``ainvoke`` and ``astream``; ``stream`` returns the updates once the
    graph stops. Everything else is the runnable's own.
    """

    def __init__(self, runnable: Any) -> None:
        self.runnable = runnable

    def __getattr__(self, name: str) -> Any:
        return getattr(self.runnable, name)

    def invoke(self, graph_input: Any, config: Any = None, **kwargs: Any) -> Any:
        return run_on_configured_loop(self.runnable.ainvoke(graph_input, config, **kwargs))

    def stream(self, graph_input: Any, config: Any = None, **kwargs: Any) -> list[Any]:
        async def updates() -> list[Any]:
            return [update async for update in self.runnable.astream(graph_input, config, **kwargs)]

        return run_on_configured_loop(updates())
