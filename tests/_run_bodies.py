"""Synchronous run bodies for tests: on the transition lane, with the handle as such a body sees it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from inqtrix import aio


class LaneHandle:
    """A run handle for a body on the transition lane: its awaited lifecycle reaches the loop.

    Everything else (``emit``, ``cancel_event``, ``parked`` and the ids) is the handle's own.
    """

    def __init__(self, handle: Any) -> None:
        self._handle = handle

    def __getattr__(self, name: str) -> Any:
        return getattr(self._handle, name)

    def wait(self, *args: Any, **kwargs: Any) -> Any:
        return aio.call_from_thread(self._handle.wait(*args, **kwargs))

    def complete(self, *args: Any, **kwargs: Any) -> Any:
        return aio.call_from_thread(self._handle.complete(*args, **kwargs))

    def fail(self, *args: Any, **kwargs: Any) -> Any:
        return aio.call_from_thread(self._handle.fail(*args, **kwargs))

    def cancel(self, *args: Any, **kwargs: Any) -> Any:
        return aio.call_from_thread(self._handle.cancel(*args, **kwargs))

    def emit_answer(self, *args: Any, **kwargs: Any) -> Any:
        return aio.call_from_thread(self._handle.emit_answer(*args, **kwargs))

    def effective_principal(self, *args: Any, **kwargs: Any) -> Any:
        return aio.call_from_thread(self._handle.effective_principal(*args, **kwargs))

    def total_elapsed_seconds(self) -> float:
        return aio.call_from_thread(self._handle.total_elapsed_seconds())


def on_lane(body: Callable[[Any], Any]) -> Callable[[Any], Awaitable[None]]:
    """The run body that runs the synchronous *body* on the transition lane, as an engine runs."""

    async def work(handle: Any) -> None:
        await aio.run_legacy_segment(partial(body, LaneHandle(handle)))

    return work
