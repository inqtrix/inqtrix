"""The transition lane for workflow engines whose bodies are still synchronous."""

from __future__ import annotations

from functools import partial
from typing import Any

from inqtrix import aio


class LegacyLaneRunner:
    """A workflow runner over a synchronous engine: ``run`` waits ``run_sync`` on the transition lane.

    The engine's thread gets a copy of the caller's context (span, log context, the
    process loop), so it reaches the loop through ``call_from_thread`` as before. An
    engine that runs on the loop implements ``async def run`` itself instead.
    """

    def run_sync(self, request: Any, *, runtime: Any, context: Any) -> Any:
        """The engine's synchronous body; a subclass implements it."""
        raise NotImplementedError

    async def run(self, request: Any, *, runtime: Any, context: Any) -> Any:
        """Run :meth:`run_sync` on the transition lane and return its result."""
        return await aio.run_legacy_segment(
            partial(self.run_sync, request, runtime=runtime, context=context)
        )
