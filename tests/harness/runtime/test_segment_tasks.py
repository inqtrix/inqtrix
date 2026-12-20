"""Kernel segments are tasks on the process loop: a waiting segment holds no thread.

The model call and the tool body of a segment run on the loop's thread, and a segment
hands nothing to the loop's default executor. No kernel code there crosses a synchronous
bridge: such a crossing is refused on the loop's thread, and the run would fail. Segments
that share the loop and the compiled graph each see their own run, and a segment task
starts with a fresh context, whoever starts it.
"""

from __future__ import annotations

import asyncio
import functools
import re
import threading
import time
from contextvars import ContextVar
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("langchain")

from pydantic import BaseModel, Field

from inqtrix import aio
from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.providers.base import ChatTurn, ToolCallRequest
from tests._catalog import answering_plugin, declared_catalog, kernel_tools, replace_plugin
from tests.agents.test_kernel_read_tools_policy import (
    RecordingSearch,
    ScriptedToolLLM,
    _text_turn,
    make_client,
    wait_status,
)

_HANG_SECONDS = 30.0
_PROBE: ContextVar[str] = ContextVar("test_segment_tasks_probe", default="unset")


class _GatedModel(ScriptedToolLLM):
    """An awaited model: the first turn of each run waits at one gate, then searches its run's file."""

    def __init__(self) -> None:
        super().__init__([])
        self.threads: list[int] = []
        self.waiting = 0
        self.gate = threading.Event()

    def chat(self, messages: Any, *, tools: Any = None, **kwargs: Any) -> Any:
        raise AssertionError("the kernel awaits the model's async face")

    async def achat(self, messages: Any, **kwargs: Any) -> Any:
        self.threads.append(threading.get_ident())
        if any(message.get("role") == "tool" for message in messages):
            return _text_turn("Antwort.")
        self.waiting += 1
        while not self.gate.is_set():
            await asyncio.sleep(0.01)
        # The file the run's question names: the search of each run carries its own.
        asked = " ".join(str(message.get("content")) for message in messages if message.get("role") == "user")
        (folder,) = set(re.findall(r"Akte \d+", asked))
        return _turn(ToolCallRequest(id="call_k1", name="search_project_knowledge", arguments={"query": folder}))

    def wait_for(self, count: int) -> None:
        deadline = time.monotonic() + _HANG_SECONDS
        while self.waiting < count:
            assert time.monotonic() < deadline, f"{self.waiting} of {count} segments reached the model"
            time.sleep(0.02)


def _turn(*calls: ToolCallRequest) -> ChatTurn:
    return ChatTurn(
        text="", tool_calls=calls, finish_reason="tool_calls", model="high-model",
        prompt_tokens=10, completion_tokens=5, raw=None,
    )


def _recorded_knowledge_search(
    monkeypatch: pytest.MonkeyPatch, delays: dict[str, float] | None = None,
) -> list[tuple[int, str, str]]:
    """Install a knowledge search whose body records its thread, its run and its query as it ends.

    A query named in *delays* takes that many seconds.
    """

    class _Input(BaseModel):
        query: str
        collection_ids: list[str] = Field(default_factory=list)
        top_k: int = 8

    class _Output(BaseModel):
        query: str
        hits: list[dict] = Field(default_factory=list)

    searches: list[tuple[int, str, str]] = []

    async def _handler(payload: BaseModel, context: ExecutionContext) -> BaseModel:
        query = payload.query  # type: ignore[attr-defined]
        await asyncio.sleep((delays or {}).get(query, 0.0))
        searches.append((threading.get_ident(), context.run_id, query))
        return _Output(query=query)

    replace_plugin(monkeypatch, answering_plugin(
        "knowledge", {"knowledge.search": _handler}, models={"knowledge.search": (_Input, _Output)},
    ))
    return searches


def _default_executor_uses(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record what the process loop hands to its default executor, by the name of the work."""
    loop = aio.default_loop()
    assert loop is not None
    handed = loop.run_in_executor
    uses: list[str] = []

    def recording(executor: Any, func: Any, *args: Any) -> Any:
        if executor is None:
            work = func
            while isinstance(work, functools.partial):
                # A context's run of a function (``asyncio.to_thread``) names the function.
                work = work.args[0] if getattr(work.func, "__name__", "") == "run" and work.args else work.func
            uses.append(getattr(work, "__qualname__", repr(work)))
        return handed(executor, func, *args)

    monkeypatch.setattr(loop, "run_in_executor", recording)
    return uses


def _thread_names() -> list[str]:
    return sorted(thread.name for thread in threading.enumerate())


def _thread_of_the_process_loop() -> int:
    loop = aio.default_loop()
    assert loop is not None

    async def ident() -> int:
        return threading.get_ident()

    return asyncio.run_coroutine_threadsafe(ident(), loop).result(_HANG_SECONDS)


def _submitted(client: Any, question: str) -> str:
    response = client.post("/v1/runs", json={"question": question, "mode": "agent_kernel", "autonomy": "autonomous"})
    assert response.status_code == 202, response.text
    return response.json()["run_id"]


def test_fifty_waiting_segments_hold_no_more_threads_than_five(monkeypatch: pytest.MonkeyPatch) -> None:
    """Five segments wait in their model call, then fifty: the process has the same threads
    either way. Every model call and every tool body ran on the loop's thread, and the
    loop's default executor took no work of the runs. Each tool body saw the run of its
    own segment, though all fifty share one compiled graph."""
    searches = _recorded_knowledge_search(monkeypatch)
    executor_uses = _default_executor_uses(monkeypatch)
    model = _GatedModel()
    client = make_client(model, RecordingSearch())

    with client:
        runs = [_submitted(client, f"Was steht in Akte {number}?") for number in range(5)]
        model.wait_for(5)
        with_five = _thread_names()
        runs += [_submitted(client, f"Was steht in Akte {number}?") for number in range(5, 50)]
        model.wait_for(50)
        with_fifty = _thread_names()
        model.gate.set()
        for run_id in runs:
            wait_status(client, run_id, {"completed"}, timeout=_HANG_SECONDS)

    loop_thread = _thread_of_the_process_loop()
    assert executor_uses == []
    assert with_fifty == with_five
    assert (len(model.threads), set(model.threads)) == (100, {loop_thread})
    assert {thread for thread, _run, _query in searches} == {loop_thread}
    assert sorted((run, query) for _thread, run, query in searches) == sorted(
        (run_id, f"Akte {number}") for number, run_id in enumerate(runs)
    )


def test_two_calls_of_one_turn_overlap_and_reach_the_model_in_call_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first call of a turn takes longer than the second, and both run at once: the second
    ends first. The model reads the results in the order of its calls all the same."""
    searches = _recorded_knowledge_search(monkeypatch, delays={"langsam": 0.3})
    llm = ScriptedToolLLM([
        _turn(
            ToolCallRequest(id="call_slow", name="search_project_knowledge", arguments={"query": "langsam"}),
            ToolCallRequest(id="call_fast", name="search_project_knowledge", arguments={"query": "schnell"}),
        ),
        _text_turn("Antwort."),
    ])
    client = make_client(llm, RecordingSearch())
    with client:
        run_id = _submitted(client, "Was steht in den Unterlagen?")
        wait_status(client, run_id, {"completed"})
    replies = [message.get("tool_call_id") for message in llm.chat_calls[-1]["messages"] if message.get("role") == "tool"]

    assert [query for _thread, _run, query in searches] == ["schnell", "langsam"]
    assert replies == ["call_slow", "call_fast"]


@pytest.mark.asyncio
async def test_a_segment_task_starts_with_a_fresh_context_from_the_loop_and_from_another_thread(
    configured_test_loop: None,
) -> None:
    """What the starter bound, on the loop or on another thread, stays out of the segment."""
    del configured_test_loop
    seen: list[str] = []
    tasks: set[asyncio.Task[Any]] = set()

    async def segment() -> None:
        seen.append(_PROBE.get())

    def from_another_thread() -> None:
        _PROBE.set("bound on another thread")
        aio.start_task(segment, tasks, name="segment-started-from-a-thread")

    _PROBE.set("bound on the loop")
    aio.start_task(segment, tasks, name="segment-started-on-the-loop")
    await asyncio.to_thread(from_another_thread)
    async with asyncio.timeout(_HANG_SECONDS):
        while len(seen) < 2:
            await asyncio.sleep(0.01)

    assert seen == ["unset", "unset"]


@pytest.mark.asyncio
async def test_a_worker_segment_starts_with_a_fresh_context(configured_test_loop: None) -> None:
    """What the worker's claim loop bound stays out of the segment it starts."""
    del configured_test_loop
    from inqtrix.harness.contracts.segments import CancelSignal
    from inqtrix.worker.loop import BaseWorkerLoop, _ActiveJob

    seen: list[str] = []

    class _Probing(BaseWorkerLoop):
        def _entity_id(self, job: Any) -> str:
            return job.run_id

        async def _execute_segment(self, job: Any, claimed: Any, cancel_event: Any) -> bool:
            seen.append(_PROBE.get())
            return True

    worker = _Probing(
        store=SimpleNamespace(worker_id="worker-test"), queue=None, concurrency=1, max_attempts=1,
        heartbeat_seconds=60.0, claim_idle_seconds=60.0,
    )
    job = SimpleNamespace(run_id="run_probe", message_id="1-0")
    entry = _ActiveJob(job=job, cancel_event=CancelSignal())
    _PROBE.set("bound by the claim loop")
    worker._start_segment(job, None, entry)
    assert entry.segment is not None
    await asyncio.wait_for(entry.segment, _HANG_SECONDS)

    assert seen == ["unset"]


def test_every_tool_of_the_kernel_runs_as_a_coroutine() -> None:
    """Without a coroutine the graph would run a tool's body in the default executor."""
    tools = kernel_tools(declared_catalog())

    # The kernel's own tools and the ones generated from the plugins' operations.
    assert {"ask_user", "write_canvas", "search_project_knowledge", "web_instant"} <= {tool.name for tool in tools}
    assert [tool.name for tool in tools if getattr(tool, "coroutine", None) is None] == []
