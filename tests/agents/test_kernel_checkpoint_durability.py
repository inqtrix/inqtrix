"""Kernel checkpoints are durable before the next step starts.

The kernel runs its graph with LangGraph's ``durability="sync"``: the
checkpoint of a superstep is stored before the next superstep begins.
A tool step therefore always finds the model step that requested it in
the stored state, and the loop cannot run ahead of LangGraph's background
checkpoint chain. Under the default ``"async"`` mode a run with many fast
supersteps can starve that chain's own thread pool and never finish.

The same order closes the crash window of a canvas write: when the process
ends right after the write committed, the resumed run finds the stored
tool call, replays it under the same id and writes no second document.
"""

from __future__ import annotations

import asyncio
import dataclasses
import threading
from typing import Any

import pytest

pytest.importorskip("langchain")

from langgraph.checkpoint.memory import InMemorySaver

from inqtrix.runs.checkpointing import checkpoint_serializer
from inqtrix.search_result import GroundedSearchResult, GroundedSource

from inqtrix.providers.base import ChatTurn, LLMProvider, ToolCallRequest
from inqtrix.settings import ModelSettings

from tests.agents.test_kernel_canvas_tools import make_client as make_canvas_client
from tests.agents.test_kernel_prompt_events import (
    ScriptedToolLLM,
    _text_turn,
    _web_turn,
    make_client,
    wait_status,
)
from inqtrix import aio

# Upper bound of the held checkpoint write. With the correct order the tool
# cannot start before the write, so every passing run waits this long once.
HOLD_SECONDS = 3.0


async def _hold_until(event: threading.Event) -> None:
    """Wait until *event* is set, at most ``HOLD_SECONDS``.

    The graph awaits its checkpoint writes on the process loop; the hold waits there without blocking it.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + HOLD_SECONDS
    while not event.is_set() and loop.time() < deadline:
        await asyncio.sleep(0.02)


class HeldCheckpointSaver(InMemorySaver):
    """Holds the first checkpoint stored after the model requested a tool.

    The hold ends when the tool body releases it, or after
    ``HOLD_SECONDS``, so neither the correct order nor its regression can
    hang the run.
    """

    def __init__(self, *, serde: Any = None) -> None:
        super().__init__(serde=serde)
        self._lock = threading.Lock()
        self._armed = False
        self._held = False
        self.release = threading.Event()
        self.held_checkpoint_stored = threading.Event()

    def put_writes(self, config, writes, task_id, task_path=""):
        for channel, value in writes:
            messages = value if isinstance(value, list) else [value]
            if channel == "messages" and any(
                getattr(message, "tool_calls", None) for message in messages
            ):
                with self._lock:
                    if not self._held:
                        self._armed = True
        return super().put_writes(config, writes, task_id, task_path)

    async def aput(self, config, checkpoint, metadata, new_versions):
        with self._lock:
            hold = self._armed and not self._held
            if hold:
                self._armed = False
                self._held = True
        if hold:
            await _hold_until(self.release)
        stored = await super().aput(config, checkpoint, metadata, new_versions)
        if hold:
            self.held_checkpoint_stored.set()
        return stored


class CheckpointProbingSearch:
    """Web search whose body records whether the held checkpoint is stored."""

    def __init__(self, saver: HeldCheckpointSaver) -> None:
        self._saver = saver
        self.saw_model_step_stored: bool | None = None

    def is_available(self) -> bool:
        return True

    def search(self, query: str, **kwargs: Any) -> GroundedSearchResult:
        if self.saw_model_step_stored is None:
            self.saw_model_step_stored = self._saver.held_checkpoint_stored.is_set()
        self._saver.release.set()
        return GroundedSearchResult(
            answer=f"Web zu {query}",
            sources=[
                GroundedSource(url="https://example.com", title="Q", snippet="s")
            ],
        )


def submit(client) -> str:
    response = client.post(
        "/v1/runs",
        json={
            "question": "Was gilt hier?",
            "mode": "agent_kernel",
            "autonomy": "autonomous",
        },
    )
    assert response.status_code == 202, response.text
    return response.json()["run_id"]


def test_tool_step_starts_after_the_model_step_checkpoint_is_stored(monkeypatch):
    saver = HeldCheckpointSaver(serde=checkpoint_serializer())
    # The kernel builds its volatile saver on first use from this name,
    # always with its own serializer.
    monkeypatch.setattr(
        "langgraph.checkpoint.memory.InMemorySaver", lambda *, serde: saver
    )
    search = CheckpointProbingSearch(saver)
    llm = ScriptedToolLLM([_web_turn(), _text_turn("Fertig.")])
    client = make_client(llm, search=search)
    with client:
        summary = wait_status(
            client,
            submit(client),
            {"completed", "failed", "waiting_for_input"},
            timeout=HOLD_SECONDS + 10.0,
        )
    assert summary["status"] == "completed", summary
    # Anchor: the web tool really ran inside this run.
    assert search.saw_model_step_stored is not None
    # The checkpoint holding the model's tool call was stored before the
    # tool body started.
    assert search.saw_model_step_stored is True


def test_kernel_streams_its_graph_with_sync_durability(monkeypatch):
    from inqtrix.harness.runtime.graph_build import KernelGraphs

    seen: list[Any] = []
    compile_graph = KernelGraphs.graph

    def spying_graph(self, *args, **kwargs):
        graph = compile_graph(self, *args, **kwargs)

        class StreamSpy:
            def __getattr__(self, name: str) -> Any:
                return getattr(graph, name)

            def astream(self, *stream_args, **stream_kwargs):
                seen.append(stream_kwargs.get("durability"))
                return graph.astream(*stream_args, **stream_kwargs)

        return StreamSpy()

    monkeypatch.setattr(KernelGraphs, "graph", spying_graph)
    llm = ScriptedToolLLM([_text_turn("Fertig.")])
    client = make_client(llm)
    with client:
        summary = wait_status(
            client, submit(client), {"completed", "failed", "waiting_for_input"}
        )
    assert summary["status"] == "completed", summary
    assert seen == ["sync"]


class SimulatedProcessExit(BaseException):
    """The process ends here: nothing after the raise runs in it."""


class ProcessEndSaver(InMemorySaver):
    """A checkpoint store that keeps only what was stored before the process ended.

    It holds the writes of the model step that requested a tool (the
    message with the tool call id) until the canvas write committed, or for
    ``HOLD_SECONDS``. A write that is still held, or that begins after the
    end, is lost, as it is when the process dies. With ``durability="sync"``
    the step after the model waits for these writes; under ``"async"`` it
    starts at once, and the end takes them along.
    """

    def __init__(self, *, serde: Any = None) -> None:
        super().__init__(serde=serde)
        self._lock = threading.Lock()
        self._held = False
        self.committed = threading.Event()
        self.ended = False

    async def aput_writes(self, config, writes, task_id, task_path=""):
        if self.ended:
            return None
        hold = False
        for channel, value in writes:
            messages = value if isinstance(value, list) else [value]
            if channel == "messages" and any(
                getattr(message, "tool_calls", None) for message in messages
            ):
                with self._lock:
                    if not self._held:
                        self._held = hold = True
        if hold:
            await _hold_until(self.committed)
            if self.ended:
                return None
        return await super().aput_writes(config, writes, task_id, task_path)

    async def aput(self, config, checkpoint, metadata, new_versions):
        if self.ended:
            return config
        return await super().aput(config, checkpoint, metadata, new_versions)


class CanvasThenAnswerLLM(LLMProvider):
    """Writes one canvas document per fresh turn, answers after a tool result.

    Every call that does not follow a tool result asks for a new document
    under a new tool call id, as a model asked the same turn again would.
    """

    def __init__(self) -> None:
        self.models = ModelSettings(
            reasoning_model="base-model",
            tier_high_model="high-model",
            tier_mid_model="mid-model",
            tier_fast_model="fast-model",
        )
        self.canvas_calls = 0

    def complete(self, prompt: str, **kwargs: Any) -> Any:
        raise AssertionError("kernel must use chat()")

    def is_available(self) -> bool:
        return True

    def supports_tool_calls(self, *, model: str | None = None) -> bool:
        return True

    def chat(self, messages: Any, *, tools: Any = None, **kwargs: Any) -> ChatTurn:
        last = list(messages)[-1] if messages else {}
        if isinstance(last, dict) and last.get("role") == "tool":
            return ChatTurn(
                text="Der Entwurf steht im Canvas.", tool_calls=(), finish_reason="stop",
                model="high-model", prompt_tokens=10, completion_tokens=5, raw=None,
            )
        self.canvas_calls += 1
        return ChatTurn(
            text="",
            tool_calls=(ToolCallRequest(
                id=f"call_canvas_{self.canvas_calls}",
                name="write_canvas",
                arguments={"title": "Entwurf", "content_markdown": "# Entwurf\n\nText."},
            ),),
            finish_reason="tool_calls", model="high-model",
            prompt_tokens=10, completion_tokens=5, raw=None,
        )


def test_a_crash_right_after_the_canvas_commit_writes_no_second_document(monkeypatch):
    from inqtrix.agents.kernel.algorithm import KernelAgentAlgorithm

    saver = ProcessEndSaver(serde=checkpoint_serializer())
    monkeypatch.setattr(
        "langgraph.checkpoint.memory.InMemorySaver", lambda *, serde: saver
    )
    llm = CanvasThenAnswerLLM()
    client = make_canvas_client(llm)
    store = client.container.agent_control_service.store
    commit = store.upsert_artifact

    async def commit_then_end(*args: Any, **kwargs: Any) -> Any:
        record = await commit(*args, **kwargs)
        if not saver.committed.is_set():
            # The write is committed; the process ends before anything else.
            first["account"] = client.container.run_store.budget_accounts[first["context"].run_id]
            saver.ended = True
            saver.committed.set()
            raise SimulatedProcessExit()
        return record

    monkeypatch.setattr(store, "upsert_artifact", commit_then_end)
    run_kernel = KernelAgentAlgorithm.run
    first: dict[str, Any] = {}

    async def run_once(self, request, *, runtime, context):
        first.update(algorithm=self, request=request, runtime=runtime, context=context)
        try:
            return await run_kernel(self, request, runtime=runtime, context=context)
        except SimulatedProcessExit:
            first["ended"] = True
            # A process that ended runs no end of its segment: its checkpoint stays.
            context.segment.closing.close_thread = None
            raise RuntimeError("the process ended") from None

    monkeypatch.setattr(KernelAgentAlgorithm, "run", run_once)

    def documents() -> list[Any]:
        return asyncio.run(store.list_session_artifacts("sess-canvas"))

    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Entwirf eine E-Mail.",
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "session_id": "sess-canvas",
            },
        )
        assert response.status_code == 202, response.text
        wait_status(client, response.json()["run_id"], {"failed", "completed"})
        # Anchor: the first segment ended right after its one commit.
        assert first.get("ended") is True
        assert len(documents()) == 1
        assert llm.canvas_calls == 1

        # The process starts again with what its store kept and resumes the run.
        saver.ended = False
        from inqtrix.harness.contracts.segments import SegmentBinding

        prior = first["context"].segment
        binding = SegmentBinding(
            segment_id=prior.segment_id, attempt=prior.attempt + 1, fence_attempt=prior.fence_attempt,
            authority=prior.authority, note_loaded_skills=prior.note_loaded_skills, progress_route=prior.progress_route,
        )
        context = dataclasses.replace(
            first["context"], event_sink=lambda *_: None, aevent_sink=None,
            cancel_token=threading.Event(), segment=binding,
        )

        async def resume():
            from inqtrix.harness import AccountGuard, InMemoryBudgetLedger
            from inqtrix.harness.contracts.budget import bind_budget_guard

            # Restart from the account at process exit, before the test server closed the failed request.
            ledger = InMemoryBudgetLedger({context.run_id: first["account"]})
            guard = await AccountGuard.start(ledger, context.run_id, binding.segment_id, binding.attempt)
            try:
                with bind_budget_guard(guard, subject=context.principal):
                    return await run_kernel(first["algorithm"], first["request"], runtime=first["runtime"], context=context)
            finally:
                await guard.fold()
                if binding.closing.events is not None:
                    await binding.closing.events.aclose()
                if binding.closing.progress is not None:
                    await binding.closing.progress(True)

        result = aio.call_from_thread(resume())
        assert binding.closing.events is not prior.closing.events

    assert result.answer == "Der Entwurf steht im Canvas."
    # The model was not asked the crashed turn again, and the replayed write
    # under the stored tool call id found its document.
    assert llm.canvas_calls == 1
    assert len(documents()) == 1

