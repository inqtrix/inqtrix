"""A segment streams its graph's updates and messages; the reader follows the updates, the writer the text.

Every update of the stream reaches the segment's observer as it comes, and no part of the
messages stream does. Streaming the messages changes neither the durable events of a segment
nor its checkpoint. A model call the runtime makes for itself inside the model node, a
compaction's summary, stays off the provider's stream and out of the messages stream, where
it would read as the turn's answer.

The segment's answer writer gets the text of the root's model turns and nothing else: no thinking,
no tool call, no model call of a tool. Each model run of a turn is one attempt of the turn's
message, named by the turn's step; a turn ends, with how it ended, before its tool calls start.
A turn that writes a document shows it in the turn's progress, never by the tool's name.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterator, Coroutine, Sequence
from contextlib import aclosing
from typing import Any

import pytest

pytest.importorskip("langchain")

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGenerationChunk
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import interrupt

from inqtrix.agents.prompts import KERNEL_TODO_TEXTS
from inqtrix.harness.contracts.events import (
    CONTEXT_COMPACTED_EVENT,
    TODO_UPDATED_EVENT,
    TOOL_FINISHED_EVENT,
    TOOL_STARTED_EVENT,
)
from inqtrix.harness.runtime.graph_build import build_kernel_agent
from inqtrix.harness.runtime.segment import stream_segment
from inqtrix.harness.runtime.stream import observe_update
from tests._process_loop import run_on_configured_loop
from tests._segments import kernel_phases
from tests.agents.test_harness_kernel_contract import _tool_call_turn
from tests.harness.runtime.test_compaction import _messages, _summary_args, _summary_turn, _text_turn, _World
from tests.harness.runtime.test_public_seams import ScriptedModel, _call, _tool_turn

_LIMIT_SECONDS = 20.0


class _Recorded:
    """A graph whose stream the test reads along: every part it yields, unchanged.

    With *modes* the graph streams in these modes instead of the ones it is asked for.
    """

    def __init__(self, graph: Any, *, modes: Sequence[str] | None = None) -> None:
        self.graph = graph
        self.modes = modes
        self.parts: list[Any] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.graph, name)

    def astream(self, graph_input: Any, **kwargs: Any) -> Any:
        if self.modes is not None:
            kwargs["stream_mode"] = list(self.modes)

        async def parts() -> Any:
            async with aclosing(self.graph.astream(graph_input, **kwargs)) as stream:
                async for part in stream:
                    self.parts.append(part)
                    yield part

        return parts()

    def streamed(self, mode: str) -> list[Any]:
        """The payloads of the parts in *mode*, in their order; a part without its mode is in none."""
        return [part[1] for part in self.parts if isinstance(part, tuple) and part[0] == mode]

    def texts(self) -> list[str]:
        """The texts of the AI messages and chunks the messages stream carried, in their order."""
        return [
            str(message.content)
            for message, _metadata in self.streamed("messages")
            if isinstance(message, AIMessage) and message.content
        ]


def _run(coro: Coroutine[Any, Any, Any]) -> Any:
    """Await *coro* on a loop a worker's loop is configured like, bounded in time."""

    async def bounded() -> Any:
        async with asyncio.timeout(_LIMIT_SECONDS):
            return await coro

    return run_on_configured_loop(bounded())


def _config(thread: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread}, "recursion_limit": 50}


def _kernel_graph(model: Any) -> Any:
    """The kernel's graph on *model*, with its compaction keeping the newest message."""
    return build_kernel_agent(
        model,
        tools=[],
        system_prompt="Test.",
        checkpointer=InMemorySaver(),
        context_keep_messages=1,
        todo_texts=KERNEL_TODO_TEXTS,
    )


async def _unread(update: dict[str, Any]) -> list[Any]:
    return []


def test_updates_reach_the_observer_when_messages_stream_too() -> None:
    """Every update reaches the observer as it comes, the interrupt the segment stops at included."""

    @tool
    async def lookup() -> str:
        """Look up."""
        return "gefunden"

    @tool
    async def ask() -> str:
        """Ask the user."""
        return str(interrupt({"question": "Welche?"}))

    graph = _Recorded(
        create_agent(
            ScriptedModel(turns=[_tool_turn(_call("lookup", "c1")), _tool_turn(_call("ask", "c2"))]),
            tools=[lookup, ask],
            checkpointer=InMemorySaver(),
        )
    )
    observed: list[Any] = []

    async def observe(update: dict[str, Any]) -> list[Any]:
        observed.append(update)
        return list(update.get("__interrupt__", ()))

    interrupts = _run(
        stream_segment(
            graph, {"messages": [("user", "Frage")]}, config=_config("seam"), context=None, observe=observe,
            durability="sync",
        )
    )

    assert graph.streamed("messages"), "the segment's graph streamed no messages"
    assert observed == graph.streamed("updates")
    assert [next(iter(update)) for update in observed] == ["model", "tools", "model", "__interrupt__"]
    assert [parked.value for parked in interrupts] == [{"question": "Welche?"}]


def test_compaction_never_reaches_the_messages_stream() -> None:
    """The summary streams from no provider and is no message of the turn; the turn's answer is."""
    world = _World("runS", [])
    model = ScriptedModel(turns=[_tool_turn(_call("CompactionSummary", "summary", **_summary_args("Kurzfassung der Vorgeschichte"))), AIMessage(content="Die Antwort")])
    graph = _Recorded(_kernel_graph(model))

    _run(
        stream_segment(
            graph, {"messages": _messages("S1")}, config=_config("runS"), context=world.deps.segment_context(),
            observe=_unread, durability="sync",
        )
    )

    assert world.compacted(), "the turn did not compact"
    assert graph.texts() == ["Die ", "Antwort"]
    assert model.streamed == [1]


def _without_message_ids(values: dict[str, Any]) -> dict[str, Any]:
    """A checkpoint's values with the ids of its messages blanked, which LangChain and LangGraph draw at random."""
    return {
        key: [
            item.model_copy(update={"id": None}) if isinstance(item, BaseMessage) else item for item in value
        ]
        if isinstance(value, list)
        else value
        for key, value in values.items()
    }


def _segment(modes: Sequence[str] | None) -> tuple[list[tuple[str, dict[str, Any]]], dict[str, Any], _Recorded]:
    """One segment of the same scripted run, streamed in *modes* (``None``: as the segment streams).

    It compacts its history, writes its to-do list with a call, and answers. Returns the durable
    events the segment sent, its checkpoint's values and the graph it streamed.
    """
    world = _World(
        "runB",
        [
            _summary_turn("Summary one."),
            _tool_call_turn("c2", "write_todos", {"todos": [{"content": "Prüfen", "status": "in_progress"}]}),
            _text_turn("Die Antwort."),
        ],
    )
    world.deps.phases = kernel_phases()
    graph = _Recorded(_kernel_graph(world.model), modes=modes)
    context = world.deps.segment_context()

    async def segment() -> dict[str, Any]:
        await stream_segment(
            graph, {"messages": _messages("B1")}, config=_config("runB"), context=context,
            observe=lambda update: observe_update(context, update, dict, {}, result_calls=frozenset()),
            durability="sync",
        )
        return (await graph.aget_state(_config("runB"))).values

    values = _run(segment())
    return world.events, values, graph


def test_streaming_the_messages_changes_neither_the_events_nor_the_checkpoint() -> None:
    events, values, graph = _segment(None)
    alone_events, alone_values, alone = _segment(("updates",))

    assert graph.streamed("messages") and not alone.streamed("messages")
    assert {kind for kind, _payload in events} >= {
        TOOL_STARTED_EVENT, TOOL_FINISHED_EVENT, TODO_UPDATED_EVENT, CONTEXT_COMPACTED_EVENT,
    }
    assert events == alone_events
    assert _without_message_ids(values) == _without_message_ids(alone_values)


# -- the answer writer follows the root's model turns ------------------------ #


class _Outlet:
    """The host's side of the live answer stream: every frame in order, and each bundle in *timeline* when given."""

    def __init__(self, timeline: list[Any] | None = None) -> None:
        self.frames: list[Any] = []
        self.timeline = timeline

    async def send(self, frames: Sequence[Any], begins: bool) -> None:
        self.frames.extend(frames)
        if self.timeline is not None:
            self.timeline.append(("answer.frames", "".join(frame.delta for frame in frames)))

    async def durable_sequence(self) -> int:
        return 0

    def text(self) -> str:
        return "".join(frame.delta for frame in self.frames)

    def messages(self) -> dict[tuple[str, int], str]:
        """The text of each attempt of each message, in the order the attempts began."""
        texts: dict[tuple[str, int], str] = {}
        for frame in self.frames:
            key = (frame.message.message_id, frame.message.attempt)
            texts[key] = texts.get(key, "") + frame.delta
        return texts


def _with_writer(world: _World, outlet: _Outlet, **options: Any) -> Any:
    """The world's segment context with an answer writer over *outlet*, as the kernel gives a conversation one."""
    from inqtrix.harness.answer_stream import AnswerStreamWriter

    world.deps.answer_writer = AnswerStreamWriter(
        outlet, hold_back=world.deps.hold_back, guard=world.deps.guard_reader_text, **options
    )
    return world.deps.segment_context()


def _graph(model: Any, tools: Sequence[Any] = (), *, compaction: bool = False) -> Any:
    """The kernel's graph on *model* with *tools*; with *compaction* it keeps the newest message."""
    return build_kernel_agent(
        model,
        tools=list(tools),
        system_prompt="Test.",
        checkpointer=InMemorySaver(),
        context_keep_messages=1 if compaction else None,
        todo_texts=KERNEL_TODO_TEXTS,
    )


class _BlockModel(ScriptedModel):
    """Streams each turn as the bridge does: an empty part first, then text, a thinking block as a part of its own,
    the calls last."""

    async def _astream(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> AsyncIterator[ChatGenerationChunk]:
        turn = self._next_turn(messages)
        self.streamed.append(len(self.calls) - 1)
        yield ChatGenerationChunk(message=AIMessageChunk(content=""))
        if isinstance(turn.content, list):
            for block in turn.content:
                yield ChatGenerationChunk(message=AIMessageChunk(content=[block]))
        elif turn.content:
            yield ChatGenerationChunk(message=AIMessageChunk(content=str(turn.content)))
        if turn.tool_calls:
            calls = [
                {"name": call["name"], "args": "{}", "id": call["id"], "index": index, "type": "tool_call_chunk"}
                for index, call in enumerate(turn.tool_calls)
            ]
            yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=calls))


class _BreakingModel(ScriptedModel):
    """Its first stream breaks after its first words, as a provider's stream that broke after a part reached the run."""

    async def _astream(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> AsyncIterator[ChatGenerationChunk]:
        from inqtrix.harness.contracts.errors import StreamInterrupted

        if not self.calls:
            self._next_turn(messages)
            yield ChatGenerationChunk(message=AIMessageChunk(content="Alt "))
            raise StreamInterrupted("Scripted call broke after its answer began.", original=ConnectionError("reset"))
        async for chunk in super()._astream(messages, stop, run_manager, **kwargs):
            yield chunk


def test_the_writer_gets_the_answers_text_and_neither_the_summary_nor_the_thinking() -> None:
    world = _World("runThinking", [])
    model = _BlockModel(
        turns=[
            _tool_turn(_call("CompactionSummary", "summary", **_summary_args("Kurzfassung der Vorgeschichte"))),
            AIMessage(
                content=[
                    {"type": "reasoning", "reasoning": "Ich überlege im Stillen."},
                    {"type": "text", "text": "Die Antwort."},
                ]
            ),
        ]
    )
    outlet = _Outlet()
    context = _with_writer(world, outlet, max_bytes=1)

    _run(
        stream_segment(
            _graph(model, compaction=True), {"messages": _messages("think")}, config=_config("runThinking"),
            context=context,
            observe=_unread, durability="sync",
        )
    )

    assert world.compacted(), "the turn did not compact"
    assert outlet.text() == "Die Antwort."
    assert {frame.message.attempt for frame in outlet.frames} == {1}
    assert outlet.frames[-1].turn_outcome == "answer"


def test_the_writer_gets_no_tool_call_and_no_model_call_of_a_tool() -> None:
    inner = ScriptedModel(turns=[AIMessage(content="Ein Werkzeug spricht")])

    @tool
    async def lookup() -> str:
        """Look up."""
        reply = await inner.ainvoke([HumanMessage(content="Fasse zusammen")])
        return str(reply.content)

    world = _World("runToolCall", [])
    model = _BlockModel(turns=[_tool_turn(_call("lookup", "c1")), AIMessage(content="Fertig.")])
    outlet = _Outlet()
    context = _with_writer(world, outlet, max_bytes=1)

    _run(
        stream_segment(
            _graph(model, [lookup]), {"messages": [HumanMessage(content="Frage")]}, config=_config("runToolCall"),
            context=context, observe=_unread, durability="sync",
        )
    )

    assert inner.streamed == [0], "the tool's model call did not stream"
    assert outlet.text() == "Fertig."
    assert "lookup" not in str([frame.model_dump() for frame in outlet.frames])


def test_a_part_outside_the_roots_model_node_never_reaches_the_writer() -> None:
    from inqtrix.harness.contracts.events import MessageRef
    from inqtrix.harness.runtime.stream import AnswerMapping

    calls: list[Any] = []

    class Writer:
        async def begin(self, message: Any) -> None:
            calls.append(("begin", message))

        def stream_answer_text(self, text: str) -> None:
            calls.append(("text", text))

        async def end_turn(self, outcome: str) -> None:
            calls.append(("end", outcome))

        def close(self) -> None:
            calls.append(("close",))

    mapping = AnswerMapping(Writer(), run_id="run_00000000abcdef", segment_id="seg_00000000abcdef_2", claim_attempt=1)
    root = {"langgraph_node": "model", "langgraph_step": 3, "langgraph_checkpoint_ns": "model:t1"}
    outside = [
        (AIMessageChunk(content="ohne Kennung", id=None), root),
        (AIMessageChunk(content="aus einem Werkzeug", id="lc_run--a"), {**root, "langgraph_node": "tools", "langgraph_checkpoint_ns": "tools:t1"}),
        (AIMessageChunk(content="aus einem Untergraphen", id="lc_run--b"), {**root, "langgraph_checkpoint_ns": "tools:t1|model:t2"}),
        (AIMessage(content="eine ganze Nachricht", id="lc_run--c"), root),
        (AIMessageChunk(content="", id="lc_run--d"), root),
        (
            AIMessageChunk(
                content="", id="lc_run--d", tool_call_chunks=[{"name": "lookup", "args": "{}", "id": "c1", "index": 0}]
            ),
            root,
        ),
    ]

    async def feed() -> None:
        for chunk, metadata in outside:
            await mapping.message(chunk, metadata)
        assert calls == [], "a part outside the root's model turn reached the writer"
        await mapping.message(AIMessageChunk(content="Die Antwort.", id="lc_run--e"), {**root, "langgraph_step": 4})

    _run(feed())

    assert calls == [("begin", MessageRef(message_id="msg_000000abcdef_2_4", attempt=1)), ("text", "Die Antwort.")]


def test_a_retry_in_the_same_step_is_the_next_attempt_and_the_next_turn_a_new_message() -> None:
    @tool
    async def lookup() -> str:
        """Look up."""
        return "gefunden"

    world = _World("runRetry", [])
    model = _BreakingModel(
        turns=[
            AIMessage(content="gebrochen"),
            AIMessage(content="Ich suche.", tool_calls=[_call("lookup", "c1")]),
            AIMessage(content="Die Antwort."),
        ]
    )
    graph = _Recorded(_graph(model, [lookup]))
    outlet = _Outlet()
    context = _with_writer(world, outlet, max_bytes=1)

    async def segment() -> dict[str, Any]:
        await stream_segment(
            graph, {"messages": [HumanMessage(content="Frage")]}, config=_config("runRetry"), context=context,
            observe=_unread, durability="sync",
        )
        return (await graph.aget_state(_config("runRetry"))).values

    values = _run(segment())

    texts = outlet.messages()
    (broken, retried, answer) = list(texts)
    assert [texts[key] for key in texts] == ["Alt ", "Ich suche.", "Die Antwort."]
    assert broken[0] == retried[0] != answer[0]
    assert (broken[1], retried[1], answer[1]) == (1, 2, 1)
    assert all(message_id.startswith("msg_") for message_id, _attempt in texts)
    assert "Alt" not in str([message.content for message in values["messages"]])


class _DyingModel(ScriptedModel):
    """Its first stream stops after its first words and never goes on, as the model call of a worker that died."""

    async def _astream(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> AsyncIterator[ChatGenerationChunk]:
        if not self.calls:
            self._next_turn(messages)
            yield ChatGenerationChunk(message=AIMessageChunk(content="Der erste "))
            await asyncio.Event().wait()
        async for chunk in super()._astream(messages, stop, run_manager, **kwargs):
            yield chunk


def test_a_turn_that_runs_again_after_a_takeover_is_a_later_attempt_of_its_message() -> None:
    """Another worker took the run over while its model wrote: the segment runs again under the next claim attempt,
    and its graph runs the turn of the same step anew from the checkpoint. That turn is the same message, and its
    attempt is later than every attempt the execution before wrote, so its frames take their place."""
    world = _World("runTakeover", [])
    model = _DyingModel(turns=[AIMessage(content="Der erste Versuch"), AIMessage(content="Die Antwort.")])
    graph = _graph(model)
    died, took_over = _Outlet(), _Outlet()

    async def two_executions() -> None:
        context = _with_writer(world, died, max_bytes=1)
        dying = asyncio.ensure_future(
            stream_segment(
                graph, {"messages": [HumanMessage(content="Frage")]}, config=_config("runTakeover"), context=context,
                observe=_unread, durability="sync",
            )
        )
        while not died.frames:
            await asyncio.sleep(0.01)
        dying.cancel()
        with pytest.raises(asyncio.CancelledError):
            await dying
        world.deps.execution = dataclasses.replace(world.deps.execution, attempt=world.deps.execution.attempt + 1)
        context = _with_writer(world, took_over, max_bytes=1)
        await stream_segment(
            graph, None, config=_config("runTakeover"), context=context, observe=_unread, durability="sync"
        )

    _run(two_executions())

    (earlier,) = died.messages()
    (later,) = took_over.messages()
    assert took_over.text() == "Die Antwort."
    assert later[0] == earlier[0], "the turn of the same step became another message"
    assert later[1] > earlier[1], f"attempt {later[1]} after the takeover is no later attempt than {earlier[1]}"


def test_every_attempt_of_an_execution_stays_below_the_first_of_the_next() -> None:
    """One step's model runs in one execution, as many as the provider's attempt budget allows, number attempts below
    the first one the next execution of the segment numbers, also after several takeovers."""
    from inqtrix.harness.contracts.events import message_attempt
    from inqtrix.providers.base import MAX_PROVIDER_ATTEMPTS

    numbered = [message_attempt(claim, run) for claim in (1, 2, 3) for run in range(1, MAX_PROVIDER_ATTEMPTS + 1)]

    assert numbered == sorted(set(numbered)), f"the attempts of three executions do not grow: {numbered}"
    assert message_attempt(1, 1) == 1, "the first model run of a run's first execution is no longer attempt 1"


def test_a_turns_text_goes_out_before_its_tool_starts() -> None:
    @tool
    async def lookup() -> str:
        """Look up."""
        return "gefunden"

    world = _World("runToolOrder", [])
    world.deps.phases = kernel_phases()
    model = ScriptedModel(
        turns=[AIMessage(content="Ich suche erst.", tool_calls=[_call("lookup", "c1")]), AIMessage(content="Fertig.")]
    )
    outlet = _Outlet(world.events)
    context = _with_writer(world, outlet, interval=30.0)

    _run(
        stream_segment(
            _graph(model, [lookup]), {"messages": [HumanMessage(content="Frage")]}, config=_config("runToolOrder"),
            context=context, observe=lambda update: observe_update(context, update, dict, {}, result_calls=frozenset()),
            durability="sync",
        )
    )

    kinds = [kind for kind, _payload in world.events]
    first = kinds.index("answer.frames")
    assert first < kinds.index(TOOL_STARTED_EVENT)
    assert world.events[first][1] == "Ich suche erst."
    assert [(frame.delta, frame.turn_outcome) for frame in outlet.frames] == [
        ("Ich suche erst.", "tool_call"), ("Fertig.", "answer"),
    ]


@pytest.mark.parametrize(
    ("outlet", "role", "writes"),
    [(True, False, True), (True, True, False), (False, False, False)],
    ids=["conversation", "role", "no_outlet"],
)
def test_only_a_conversation_with_an_outlet_gets_an_answer_writer(outlet: bool, role: bool, writes: bool) -> None:
    """A role's turns end in a typed result that nobody reads as an answer; a segment without an outlet sends nothing."""
    from inqtrix.agents.kernel.algorithm import answer_writer

    world = _World("runWriter", [])

    writer = answer_writer(world.deps, _Outlet() if outlet else None, role=role)

    assert (writer is not None) is writes


def test_a_conversations_answer_reaches_the_outlet_its_host_opened_the_segment_with(monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole way of a run: the kernel's turn streams through the run's gateway and the bridge, the segment's
    stream hands its text to the writer, and the frames reach the outlet the host opened the segment with."""
    from inqtrix.services.execution_context import SegmentOpener
    from tests.agents.test_kernel_read_tools_policy import (
        RecordingSearch,
        ScriptedToolLLM,
        _submit,
        _text_turn,
        make_client,
        wait_status,
    )

    outlet = _Outlet()
    opened_with = SegmentOpener.aopen

    async def aopen(self: SegmentOpener, context: Any, request: Any) -> Any:
        return dataclasses.replace(await opened_with(self, context, request), answer=outlet)

    monkeypatch.setattr(SegmentOpener, "aopen", aopen)
    client = make_client(ScriptedToolLLM([_text_turn("Direkt erledigt.")]), RecordingSearch())
    with client:
        run_id = _submit(client, autonomy="autonomous")
        wait_status(client, run_id, {"completed"})

    assert outlet.text() == "Direkt erledigt."
    assert outlet.frames[-1].turn_outcome == "answer"
    assert outlet.frames[0].message.message_id.startswith(f"msg_{run_id[-12:]}_")


@pytest.mark.parametrize(("tool_name", "shown"), [("write_canvas", True), ("read_canvas", False)])
def test_a_turn_that_writes_a_document_shows_it_without_the_tools_name(tool_name: str, shown: bool) -> None:
    """The turn's progress says the model writes a document, known by the tool's presentation; a turn that reads one
    with the same glyph says nothing of the kind, and neither the tool's name nor its arguments leave."""
    from inqtrix.harness import document_tools
    from inqtrix.harness.runtime.middleware.model_turn import MODEL_TURN_SCOPE_ID, WRITING_DOCUMENT_STAGE
    from inqtrix.harness.runtime.model_bridge import build_tool_chat_model
    from tests._catalog import declared_catalog
    from tests.harness.progress_probe import probe_publisher
    from tests.providers._stream_contract import call_part, finish, text, usage

    @tool(tool_name)
    async def document(title: str) -> str:
        """Write or read one document."""
        return "ok"

    turns = [
        [call_part("c1", "", name=tool_name), call_part("c1", '{"title": "Zollbericht"}'), usage(9, 4), finish("tool_calls")],
        [text("Fertig."), usage(9, 2), finish()],
    ]

    async def stream(messages: Any, *, tools: Any = None, tool_choice: Any = None) -> AsyncIterator[Any]:
        for delta in turns.pop(0):
            yield delta

    world = _World("runDocument", [])
    publisher, _clock, sent = probe_publisher()
    world.deps.execution = dataclasses.replace(world.deps.execution, progress=publisher)
    outlet = _Outlet()
    context = _with_writer(world, outlet)
    model = build_tool_chat_model(world.provider.achat, stream=stream, document_tools=document_tools(declared_catalog()))

    async def segment() -> None:
        publisher.start()
        try:
            await stream_segment(
                _graph(model, [document]), {"messages": [HumanMessage(content="Schreibe den Bericht.")]},
                config=_config("runDocument"), context=context, observe=_unread, durability="sync",
            )
        finally:
            await publisher.aclose()

    _run(segment())

    stages = [frame.stage for frame in sent.frames if frame.scope_id == MODEL_TURN_SCOPE_ID]
    assert (WRITING_DOCUMENT_STAGE in stages) is shown
    assert outlet.text() == "Fertig."
    published = str([frame.model_dump() for frame in [*sent.frames, *outlet.frames]])
    assert tool_name not in published and "Zollbericht" not in published
