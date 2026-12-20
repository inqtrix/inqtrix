"""Run a coroutine, or a compiled kernel graph, the way a process owner runs its loop."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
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


async def within_graph(context: Any, call: Callable[[], Awaitable[T]]) -> T:
    """Await *call* as the node of a graph run with *context*, as a kernel graph awaits its model turn.

    What the kernel reads of its segment at a model call comes from the graph's context
    (``Runtime.context``); a call outside a graph has none.
    """
    from typing import TypedDict

    from langgraph.graph import END, START, StateGraph

    class _State(TypedDict, total=False):
        result: Any

    async def node(state: _State) -> _State:
        return {"result": await call()}

    graph = StateGraph(_State, context_schema=type(context))
    graph.add_node("call", node)
    graph.add_edge(START, "call")
    graph.add_edge("call", END)
    return (await graph.compile().ainvoke({}, context=context))["result"]


def with_runtime(call: dict[str, Any], context: Any) -> dict[str, Any]:
    """A tool call outside a graph, carrying the runtime a graph would hand it, with its segment's *context*."""
    from langchain.tools import ToolRuntime

    runtime = ToolRuntime(
        state={}, context=context, config={}, stream_writer=None, tool_call_id=call.get("id"), store=None
    )
    return {**call, "args": {**(call.get("args") or {}), "runtime": runtime}}


def test_segment(**fields: Any) -> Any:
    """Kernel deps for a graph a test runs outside a run: bound to a segment, with a route and the catalog's names.

    A run hands its graph the segment's context at every call; a test graph gets the same, built
    from these deps (``deps.segment_context``).
    """
    from inqtrix.agents.kernel.deps import KernelDeps
    from inqtrix.constants import REASONING_TIMEOUT
    from inqtrix.harness.contracts.model import ModelRoute
    from inqtrix.settings import AgentPlatformSettings
    from tests._catalog import declared_tool_names, kernel_segment

    deps = KernelDeps(
        run_id=fields.pop("run_id", "run_test_graph"), control=None, platform=AgentPlatformSettings(), llm=None,
        model=None,
        reasoning_effort=None, timeout=REASONING_TIMEOUT, tool_names=declared_tool_names(), **fields,
    )
    deps.model_route = ModelRoute(purpose="agent_kernel", model="test-model", timeout_seconds=REASONING_TIMEOUT)
    kernel_segment(deps)
    return deps


def limited(tool_call_limit: int) -> Any:
    """The context of a test graph whose calls are held to *tool_call_limit*: built at every call, as a run does."""
    return test_segment(tool_call_limit=tool_call_limit).segment_context


class AwaitedRunnable:
    """A runnable of the kernel (its compiled graph, a tool, the bridge's model) that a synchronous test drives as a run does.

    ``invoke`` and ``stream`` run ``ainvoke`` and ``astream``; ``stream`` returns the updates once the
    graph stops. Everything else is the runnable's own. A graph of the kernel reads its segment's
    context from each call, as a run hands it over: *context* builds it at every call.
    """

    def __init__(self, runnable: Any, *, context: Any = None, tool_context: Any = None) -> None:
        self.runnable = runnable
        self._context = context
        self._tool_context = tool_context

    def __getattr__(self, name: str) -> Any:
        return getattr(self.runnable, name)

    def _call_kwargs(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        if self._context is None or "context" in kwargs:
            return kwargs
        return {**kwargs, "context": self._context()}

    @property
    def coroutine(self) -> Any:
        """The tool's coroutine, called as a graph would: with the runtime of the segment, unless the call brings one."""
        raw = self.runnable.coroutine
        if self._tool_context is None:
            return raw

        async def call(*args: Any, **kwargs: Any) -> Any:
            if "runtime" not in kwargs:
                from types import SimpleNamespace

                kwargs["runtime"] = SimpleNamespace(context=self._tool_context())
            return await raw(*args, **kwargs)

        return call

    def _input(self, graph_input: Any) -> Any:
        """A tool call outside a graph carries the runtime a graph would hand it, with *tool_context* at the call."""
        if self._tool_context is None or not (isinstance(graph_input, dict) and graph_input.get("type") == "tool_call"):
            return graph_input
        return with_runtime(graph_input, self._tool_context())

    async def ainvoke(self, graph_input: Any, config: Any = None, **kwargs: Any) -> Any:
        return await self.runnable.ainvoke(self._input(graph_input), config, **self._call_kwargs(kwargs))

    def invoke(self, graph_input: Any, config: Any = None, **kwargs: Any) -> Any:
        return run_on_configured_loop(self.ainvoke(graph_input, config, **kwargs))

    def stream(self, graph_input: Any, config: Any = None, **kwargs: Any) -> list[Any]:
        call_kwargs = self._call_kwargs(kwargs)

        async def updates() -> list[Any]:
            return [update async for update in self.runnable.astream(graph_input, config, **call_kwargs)]

        return run_on_configured_loop(updates())
