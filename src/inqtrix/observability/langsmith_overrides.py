"""LangSmith's bookkeeping around the agent framework's hooks, kept on the calling thread.

LangChain's ``create_agent`` wraps every ``awrap_model_call`` and ``awrap_tool_call`` in
LangSmith's ``traceable``. Its async wrapper hands the start and the end of its run record to
the loop's default executor at every call. Inqtrix traces with OpenTelemetry: with LangSmith
tracing off, both steps only touch memory and run in place, so a model call or a tool call
takes no executor thread. Where LangSmith tracing is on, its own way stays.
"""

from __future__ import annotations

from typing import Any


def keep_trace_bookkeeping_in_place() -> None:
    """Set LangSmith's runtime override for the process, before the kernel's graphs run.

    The composition root calls it where it sets up the kernel; the setting holds for the process.
    LangSmith comes with ``langchain-core`` (the ``agent`` extra), so it is imported only here.
    """
    import langsmith
    from langsmith.utils import tracing_is_enabled

    async def in_place(default: Any, ctx: Any, func: Any, /, *args: Any, **kwargs: Any) -> Any:
        if ctx.run(tracing_is_enabled):
            return await default(ctx, func, *args, **kwargs)
        return ctx.run(func, *args, **kwargs)

    langsmith.set_runtime_overrides(aio_to_thread=in_place)
