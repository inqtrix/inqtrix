"""The kernel hands each segment its own context: to the graph it streams, fresh and resumed alike.

The graph is compiled once and shared by every run, so nothing a segment reads may sit in the
graph or in the process: its route, its ports and its own state travel as the run's context with
each stream call (``context_schema``), also when an answered approval resumes the segment.
"""

from __future__ import annotations

import pickle
from typing import Any

import pytest

pytest.importorskip("langchain")

from inqtrix.harness.contracts.model import ModelRoute  # noqa: E402
from inqtrix.harness.contracts.segments import RuntimeTexts, SegmentContext, SegmentCounters, SegmentLimits  # noqa: E402


def test_a_segment_context_is_never_pickled():
    context = SegmentContext(
        execution=None,
        route=ModelRoute(purpose="agent_kernel", model="m"),
        limits=SegmentLimits(tool_call_limit=1, max_concurrency=1, tool_caps={}),
        counters=SegmentCounters(),
        phases=None,
        texts=RuntimeTexts(
            archive_reader="", archive_pointer=print, evidence_pairs=lambda _: (), skill_loaders=frozenset()
        ),
        spans=None,
        product=1,
        narrate=print,
    )

    with pytest.raises(TypeError, match="never serialized"):
        pickle.dumps(context)


def test_each_segment_streams_its_graph_with_its_own_context(monkeypatch):
    from inqtrix.harness.runtime.graph_build import KernelGraphs
    from tests.agents.test_kernel_read_tools_policy import (
        RecordingSearch,
        ScriptedToolLLM,
        _pending_tool_approval,
        _submit,
        _text_turn,
        _tool_turn,
        make_client,
        wait_status,
    )

    seen: list[Any] = []
    widths: list[int] = []
    compile_graph = KernelGraphs.graph

    def spying_graph(self, *args, **kwargs):
        graph = compile_graph(self, *args, **kwargs)

        class StreamSpy:
            def __getattr__(self, name: str) -> Any:
                return getattr(graph, name)

            def astream(self, *stream_args, **stream_kwargs):
                seen.append(stream_kwargs.get("context"))
                widths.append(stream_kwargs["config"].get("max_concurrency"))
                return graph.astream(*stream_args, **stream_kwargs)

        return StreamSpy()

    monkeypatch.setattr(KernelGraphs, "graph", spying_graph)
    llm = ScriptedToolLLM(
        [_tool_turn("call_web", "web_instant", {"query": "Neue Regeln"}), _text_turn("Fertig.")]
    )
    client = make_client(llm, RecordingSearch())
    with client:
        run_id = _submit(client, autonomy="strict")
        wait_status(client, run_id, {"waiting_for_approval"})
        approval = _pending_tool_approval(client, run_id)
        decided = client.post(f"/v1/runs/{run_id}/approvals/{approval['approval_id']}", json={"decision": "approve"})
        assert decided.status_code == 200, decided.text
        wait_status(client, run_id, {"completed"})

    assert len(seen) == 2, seen
    assert widths == [4, 4]
    fresh, resumed = seen
    for context in (fresh, resumed):
        assert isinstance(context, SegmentContext)
        assert context.product.run_id == run_id
        assert context.route is context.product.model_route
        assert context.execution is context.product.execution
        assert context.narrate == context.product.narrate
    assert fresh.product is not resumed.product


@pytest.mark.parametrize(("tier", "expected"), [("standard", 4), ("gruendlich", 6)])
def test_tool_calls_overlap_up_to_the_published_width(tier, expected):
    import asyncio

    from langchain_core.tools import tool

    from inqtrix.agents.presets import TIER_PRESETS
    from inqtrix.harness.runtime.model_bridge import build_tool_chat_model
    from inqtrix.providers.base import ToolCallRequest
    from tests.agents.test_harness_kernel_contract import (
        _kernel, _user_input, _ScriptedProvider, _text_turn, _tool_call_batch_turn,
    )

    full = asyncio.Event()
    entered = set()
    active = peak = 0

    @tool
    async def parallel_read(index: int) -> str:
        """Read one independent item."""
        nonlocal active, peak
        entered.add(index)
        active += 1
        peak = max(active, peak)
        if active == expected:
            # Keep the first group in flight while any other runnable calls start.
            asyncio.get_running_loop().call_later(0.05, full.set)
        try:
            # Release the first group only once it has actually overlapped.
            await asyncio.wait_for(full.wait(), timeout=3)
            return str(index)
        finally:
            active -= 1

    provider = _ScriptedProvider([
        _tool_call_batch_turn(*(
            ToolCallRequest(id=f"read_{index}", name="parallel_read", arguments={"index": index})
            for index in range(6)
        )),
        _text_turn("Completed."),
    ])
    graph = _kernel(build_tool_chat_model(provider.achat), tools=[parallel_read], system_prompt="Read.")
    state = graph.invoke(_user_input("Read."), config={"max_concurrency": TIER_PRESETS[tier].max_concurrency})
    assert entered == set(range(6))
    assert [message.status for message in state["messages"] if message.type == "tool"] == ["success"] * 6
    assert peak == expected
