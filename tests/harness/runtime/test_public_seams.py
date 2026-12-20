"""The public seams of LangChain, LangGraph and the OpenAI SDK the async kernel is going to stand on.

A small scripted model with ``bind_tools`` drives ``create_agent`` with the delta state
under ``astream``. Nothing of the kernel runs here: each test pins one library behaviour
its move to async relies on, so a library bump that changes the behaviour turns red here
first. The same holds for the ``messages`` stream mode a streamed answer travels on, and
for the OpenAI SDK's own stream on both HTTP stacks it takes. The provider chain under
``astream`` is not part of this file. The last tests pin how the kernel itself stands on
these seams: its own graph, its reducer, and the rule that a kernel thread takes input
only while it is empty.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import aclosing
from contextvars import ContextVar
from pathlib import Path
from typing import Annotated, Any, Required

import httpx
import httpx2
import pytest

pytest.importorskip("langchain")

from langchain.agents import AgentState, create_agent
from langchain.agents.middleware import AgentMiddleware, HumanInTheLoopMiddleware
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    AnyMessage,
    BaseMessage,
    HumanMessage,
    RemoveMessage,
    ToolMessage,
)
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.tools import tool
from langgraph.channels.delta import DeltaChannel
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.constants import TAG_NOSTREAM
from langgraph.graph.message import REMOVE_ALL_MESSAGES, add_messages
from langgraph.types import Command, interrupt
from openai import APIConnectionError, AsyncOpenAI
from pydantic import Field
from tests._process_loop import run_on_configured_loop
from inqtrix.agents.prompts import KERNEL_TODO_TEXTS

_LIMIT_SECONDS = 20.0
_ACTOR: ContextVar[str] = ContextVar("probe_actor", default="none")
_BUDGET: ContextVar[str] = ContextVar("probe_budget", default="none")


def messages_reducer(state: list[AnyMessage] | None, writes: list[Any]) -> list[AnyMessage]:
    """Batch reducer of the delta channel; folds the public ``add_messages``."""
    merged = list(state or [])
    for write in writes:
        merged = add_messages(merged, write)
    return merged


class DeltaState(AgentState):
    messages: Required[
        Annotated[list[AnyMessage], DeltaChannel(messages_reducer, snapshot_frequency=50)]
    ]


class ScriptedModel(BaseChatModel):
    """Answers each call with its next turn, streamed word by word when asked to."""

    turns: list[AIMessage]
    calls: list[list[BaseMessage]] = Field(default_factory=list)
    streamed: list[int] = Field(default_factory=list)
    """The calls, by their index, that LangChain served through ``_astream``."""

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> "ScriptedModel":
        return self

    def _next_turn(self, messages: list[BaseMessage]) -> AIMessage:
        self.calls.append(list(messages))
        return self.turns[len(self.calls) - 1]

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._next_turn(messages))])

    async def _agenerate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        return self._generate(messages)

    async def _astream(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> AsyncIterator[ChatGenerationChunk]:
        turn = self._next_turn(messages)
        self.streamed.append(len(self.calls) - 1)
        words = str(turn.content).split(" ") if turn.content else []
        for index, word in enumerate(words):
            piece = word if index == len(words) - 1 else f"{word} "
            yield ChatGenerationChunk(message=AIMessageChunk(content=piece))
        calls = [
            {"name": call["name"], "args": _json(call["args"]), "id": call["id"], "index": index, "type": "tool_call_chunk"}
            for index, call in enumerate(turn.tool_calls)
        ]
        if calls:
            yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=calls))


def _json(args: dict[str, Any]) -> str:
    import json

    return json.dumps(args)


def _call(name: str, call_id: str, **args: Any) -> dict[str, Any]:
    return {"name": name, "args": args, "id": call_id, "type": "tool_call"}


def _tool_turn(*calls: dict[str, Any]) -> AIMessage:
    return AIMessage(content="", tool_calls=list(calls))


def _agent(turns: list[AIMessage], tools: Sequence[Callable[..., Any]], *, middleware: Sequence[Any] = (), checkpointer: Any = None) -> Any:
    return create_agent(
        ScriptedModel(turns=turns),
        tools=list(tools),
        middleware=list(middleware),
        checkpointer=checkpointer if checkpointer is not None else InMemorySaver(),
        state_schema=DeltaState,
    )


def _config(thread: str = "seam") -> dict[str, Any]:
    return {"configurable": {"thread_id": thread}}


_QUESTION = {"messages": [HumanMessage(content="Frage")]}


async def _drain(graph: Any, payload: Any, config: dict[str, Any], **kwargs: Any) -> list[Any]:
    """Read a whole stream under ``aclosing``, as every consumer of the kernel will."""
    seen: list[Any] = []
    async with aclosing(graph.astream(payload, config, **kwargs)) as stream:
        async for chunk in stream:
            seen.append(chunk)
    return seen


async def _tool_replies(graph: Any, config: dict[str, Any]) -> list[tuple[str, str]]:
    snapshot = await graph.aget_state(config)
    return [
        (message.tool_call_id, str(message.content))
        for message in snapshot.values["messages"]
        if isinstance(message, ToolMessage)
    ]


def test_the_delta_state_wins_the_messages_channel() -> None:
    graph = _agent([AIMessage(content="fertig")], [])

    channel = graph.channels["messages"]

    assert isinstance(channel, DeltaChannel)
    assert channel.snapshot_frequency == 50


@pytest.mark.asyncio
async def test_astream_yields_updates_and_messages_together() -> None:
    @tool
    async def lookup() -> str:
        """Look up."""
        return "gefunden"

    graph = _agent([_tool_turn(_call("lookup", "c1")), AIMessage(content="Die Antwort")], [lookup])

    async with asyncio.timeout(_LIMIT_SECONDS):
        seen = await _drain(graph, _QUESTION, _config(), stream_mode=["updates", "messages"])

    nodes = [next(iter(chunk)) for mode, chunk in seen if mode == "updates"]
    assert nodes == ["model", "tools", "model"]
    words = [
        chunk[0].content
        for mode, chunk in seen
        if mode == "messages" and isinstance(chunk[0], AIMessageChunk) and chunk[0].content
    ]
    assert words == ["Die ", "Antwort"]


@pytest.mark.asyncio
async def test_parallel_tools_overlap_and_reply_in_call_order() -> None:
    """The first call finishes last; both only finish because they overlap."""
    first_started = asyncio.Event()
    second_done = asyncio.Event()

    @tool
    async def first() -> str:
        """Waits for the second call."""
        first_started.set()
        await second_done.wait()
        return "erster"

    @tool
    async def second() -> str:
        """Lets the first call go on."""
        await first_started.wait()
        second_done.set()
        return "zweiter"

    graph = _agent(
        [_tool_turn(_call("first", "c1"), _call("second", "c2")), AIMessage(content="fertig")],
        [first, second],
    )

    async with asyncio.timeout(_LIMIT_SECONDS):
        await _drain(graph, _QUESTION, _config(), stream_mode="updates")
        replies = await _tool_replies(graph, _config())

    assert replies == [("c1", "erster"), ("c2", "zweiter")]


@pytest.mark.asyncio
async def test_a_parked_tool_resumes_by_id_after_a_reload_without_rerunning_its_sibling() -> None:
    """Parks, loads a fresh graph on the same saver, resumes; the order stays the calls'."""
    runs = {"ask_user": 0, "lookup": 0}

    @tool
    async def ask_user(question: str) -> str:
        """Asks the person."""
        runs["ask_user"] += 1
        return interrupt({"kind": "ask_user", "question": question})

    @tool
    async def lookup() -> str:
        """Looks something up."""
        runs["lookup"] += 1
        return "gefunden"

    saver = InMemorySaver()
    turns = [
        _tool_turn(_call("ask_user", "c1", question="Welche?"), _call("lookup", "c2")),
        AIMessage(content="fertig"),
    ]
    graph = _agent(turns, [ask_user, lookup], checkpointer=saver)

    async with asyncio.timeout(_LIMIT_SECONDS):
        await _drain(graph, _QUESTION, _config(), stream_mode="updates")
        parked = await graph.aget_state(_config())
        assert [pending.value["kind"] for pending in parked.interrupts] == ["ask_user"]
        assert runs == {"ask_user": 1, "lookup": 1}

        reloaded = _agent(turns[1:], [ask_user, lookup], checkpointer=saver)
        await _drain(reloaded, Command(resume={parked.interrupts[0].id: "Diese"}), _config(), stream_mode="updates")
        replies = await _tool_replies(reloaded, _config())

    assert replies == [("c1", "Diese"), ("c2", "gefunden")]
    assert runs == {"ask_user": 2, "lookup": 1}


@pytest.mark.asyncio
async def test_two_parked_tools_each_get_their_own_answer() -> None:
    @tool
    async def ask_user(question: str) -> str:
        """Asks the person."""
        return interrupt({"question": question})

    graph = _agent(
        [
            _tool_turn(_call("ask_user", "c1", question="links"), _call("ask_user", "c2", question="rechts")),
            AIMessage(content="fertig"),
        ],
        [ask_user],
    )

    async with asyncio.timeout(_LIMIT_SECONDS):
        await _drain(graph, _QUESTION, _config(), stream_mode="updates")
        parked = await graph.aget_state(_config())
        answers = {pending.id: f"Antwort {pending.value['question']}" for pending in parked.interrupts}
        assert len(answers) == 2
        await _drain(graph, Command(resume=answers), _config(), stream_mode="updates")
        replies = await _tool_replies(graph, _config())

    assert replies == [("c1", "Antwort links"), ("c2", "Antwort rechts")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("decision", "ran", "reply_is_error"),
    [("approve", ["Text"], False), ("reject", [], True)],
)
async def test_a_gated_call_runs_only_after_its_approval(decision: str, ran: list[str], reply_is_error: bool) -> None:
    published: list[str] = []

    @tool
    async def publish(text: str) -> str:
        """Publishes."""
        published.append(text)
        return "veröffentlicht"

    graph = _agent(
        [_tool_turn(_call("publish", "c1", text="Text")), AIMessage(content="fertig")],
        [publish],
        middleware=[HumanInTheLoopMiddleware(interrupt_on={"publish": True})],
    )

    async with asyncio.timeout(_LIMIT_SECONDS):
        await _drain(graph, _QUESTION, _config(), stream_mode="updates")
        parked = await graph.aget_state(_config())
        assert published == []
        assert parked.interrupts[0].value["action_requests"][0]["name"] == "publish"
        await _drain(
            graph,
            Command(resume={parked.interrupts[0].id: {"decisions": [{"type": decision}]}}),
            _config(),
            stream_mode="updates",
        )
        snapshot = await graph.aget_state(_config())

    assert published == ran
    reply = next(message for message in snapshot.values["messages"] if isinstance(message, ToolMessage))
    assert (reply.status == "error") is reply_is_error
    assert snapshot.interrupts == ()


@pytest.mark.asyncio
async def test_an_approval_and_a_question_park_one_after_the_other() -> None:
    published: list[str] = []

    @tool
    async def publish(text: str) -> str:
        """Publishes."""
        published.append(text)
        return "veröffentlicht"

    @tool
    async def ask_user(question: str) -> str:
        """Asks the person."""
        return interrupt({"kind": "ask_user", "question": question})

    graph = _agent(
        [
            _tool_turn(_call("publish", "c1", text="Text")),
            _tool_turn(_call("ask_user", "c2", question="Welche?")),
            AIMessage(content="fertig"),
        ],
        [publish, ask_user],
        middleware=[HumanInTheLoopMiddleware(interrupt_on={"publish": True})],
    )

    async with asyncio.timeout(_LIMIT_SECONDS):
        await _drain(graph, _QUESTION, _config(), stream_mode="updates")
        gate = (await graph.aget_state(_config())).interrupts[0]
        await _drain(
            graph,
            Command(resume={gate.id: {"decisions": [{"type": "approve"}]}}),
            _config(),
            stream_mode="updates",
        )
        question = (await graph.aget_state(_config())).interrupts[0]
        assert question.value["kind"] == "ask_user"
        assert question.id != gate.id
        await _drain(graph, Command(resume={question.id: "Diese"}), _config(), stream_mode="updates")
        replies = await _tool_replies(graph, _config())

    assert published == ["Text"]
    assert replies == [("c1", "veröffentlicht"), ("c2", "Diese")]


@pytest.mark.asyncio
async def test_cancelling_the_task_reaches_the_tool_during_its_await() -> None:
    started = asyncio.Event()
    outcome: list[str] = []

    @tool
    async def wait_long() -> str:
        """Waits."""
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            outcome.append("cancelled")
            raise
        return "nie"

    graph = _agent([_tool_turn(_call("wait_long", "c1")), AIMessage(content="fertig")], [wait_long])

    async with asyncio.timeout(_LIMIT_SECONDS):
        task = asyncio.create_task(_drain(graph, _QUESTION, _config(), stream_mode="updates"))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert outcome == ["cancelled"]


@pytest.mark.asyncio
async def test_closing_the_stream_ends_a_tool_while_the_consumer_waits_outside_it() -> None:
    """The consumer holds an event, the tool still runs; leaving ``aclosing`` must end it."""
    outcome: list[str] = []
    release = asyncio.Event()

    @tool
    async def quick() -> str:
        """Returns at once, so the stream yields while the other call runs."""
        return "schnell"

    @tool
    async def wait_long() -> str:
        """Waits."""
        try:
            await release.wait()
        except asyncio.CancelledError:
            outcome.append("cancelled")
            raise
        outcome.append("finished")
        return "spät"

    graph = _agent(
        [_tool_turn(_call("quick", "c1"), _call("wait_long", "c2")), AIMessage(content="fertig")],
        [quick, wait_long],
    )

    async with asyncio.timeout(_LIMIT_SECONDS):
        try:
            async with aclosing(graph.astream(_QUESTION, _config(), stream_mode="updates")) as stream:
                async for chunk in stream:
                    if "tools" in chunk:
                        await asyncio.sleep(0.05)
                        assert outcome == []
                        break
            await asyncio.sleep(0)
            assert outcome == ["cancelled"]
        finally:
            release.set()


@pytest.mark.asyncio
async def test_parallel_tools_keep_their_own_context_and_see_the_callers() -> None:
    _BUDGET.set("budget-des-laufs")
    both_bound = asyncio.Barrier(2)

    async def _work(actor: str) -> str:
        _ACTOR.set(actor)
        await both_bound.wait()
        return f"{_ACTOR.get()}/{_BUDGET.get()}"

    @tool
    async def left() -> str:
        """Binds its actor."""
        return await _work("links")

    @tool
    async def right() -> str:
        """Binds its actor."""
        return await _work("rechts")

    graph = _agent(
        [_tool_turn(_call("left", "c1"), _call("right", "c2")), AIMessage(content="fertig")],
        [left, right],
    )

    async with asyncio.timeout(_LIMIT_SECONDS):
        await _drain(graph, _QUESTION, _config(), stream_mode="updates")
        replies = await _tool_replies(graph, _config())

    assert replies == [("c1", "links/budget-des-laufs"), ("c2", "rechts/budget-des-laufs")]
    assert _ACTOR.get() == "none"


@pytest.mark.asyncio
async def test_a_sync_tool_runs_in_the_default_executor_with_the_callers_context() -> None:
    _BUDGET.set("budget-des-laufs")
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="seam-pool")
    asyncio.get_running_loop().set_default_executor(pool)

    @tool
    def blocking() -> str:
        """Runs on a thread."""
        return f"{threading.current_thread().name.rsplit('_', 1)[0]}/{_BUDGET.get()}"

    graph = _agent([_tool_turn(_call("blocking", "c1")), AIMessage(content="fertig")], [blocking])

    try:
        async with asyncio.timeout(_LIMIT_SECONDS):
            await _drain(graph, _QUESTION, _config(), stream_mode="updates")
            replies = await _tool_replies(graph, _config())
    finally:
        pool.shutdown(wait=False)

    assert replies == [("c1", "seam-pool/budget-des-laufs")]


# -- the messages stream a streamed answer travels on ------------------------ #


class StreamCut(ConnectionError):
    """The provider's stream broke off in the middle of a reply."""


class CutModel(ScriptedModel):
    """Streams the first two words of its turn, then breaks off."""

    async def _astream(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> AsyncIterator[ChatGenerationChunk]:
        first, second, *_rest = str(self._next_turn(messages).content).split(" ")
        yield ChatGenerationChunk(message=AIMessageChunk(content=f"{first} "))
        yield ChatGenerationChunk(message=AIMessageChunk(content=f"{second} "))
        raise StreamCut("the provider's stream broke off")


class HostCall(AgentMiddleware):
    """Calls the turn's model once for the host inside the model node, as a compaction does."""

    def __init__(self, **call: Any) -> None:
        super().__init__()
        self.call = call
        self.model: Any = None

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        self.model = request.model
        await request.model.ainvoke([HumanMessage(content="Fasse zusammen")], **self.call)
        return await handler(request)


def _texts(seen: list[Any]) -> list[str]:
    """The texts of the AI messages the messages stream carried, in their order."""
    return [
        str(payload[0].content)
        for mode, payload in seen
        if mode == "messages" and isinstance(payload[0], AIMessage) and payload[0].content
    ]


@pytest.mark.asyncio
async def test_stream_false_keeps_a_call_off_astream_while_the_messages_stream_runs() -> None:
    """With the messages stream on, LangChain streams every call of the run; ``stream=False`` exempts one."""
    host = HostCall(stream=False)
    graph = _agent([AIMessage(content="Kurzfassung"), AIMessage(content="Die Antwort")], [], middleware=[host])

    async with asyncio.timeout(_LIMIT_SECONDS):
        await _drain(graph, _QUESTION, _config(), stream_mode=["updates", "messages"])

    assert host.model.streamed == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("call", "streamed"),
    [({}, [0, 1]), ({"stream": False}, [1])],
    ids=["streamed", "in_one_block"],
)
async def test_a_call_tagged_nostream_reaches_the_messages_stream_neither_as_chunk_nor_as_message(
    call: dict[str, Any], streamed: list[int]
) -> None:
    """The tag keeps the call out of the stream, not off ``_astream``; that takes ``stream=False``."""
    host = HostCall(config={"tags": [TAG_NOSTREAM]}, **call)
    graph = _agent([AIMessage(content="Kurzfassung"), AIMessage(content="Die Antwort")], [], middleware=[host])

    async with asyncio.timeout(_LIMIT_SECONDS):
        seen = await _drain(graph, _QUESTION, _config(), stream_mode=["updates", "messages"])

    assert _texts(seen) == ["Die ", "Antwort"]
    assert host.model.streamed == streamed


@pytest.mark.asyncio
async def test_a_stream_cut_after_two_chunks_leaves_both_in_the_messages_stream_and_no_final_message() -> None:
    graph = create_agent(
        CutModel(turns=[AIMessage(content="Die Antwort steht")]),
        tools=[],
        checkpointer=InMemorySaver(),
        state_schema=DeltaState,
    )
    seen: list[Any] = []

    async with asyncio.timeout(_LIMIT_SECONDS):
        with pytest.raises(StreamCut):
            async with aclosing(graph.astream(_QUESTION, _config(), stream_mode=["updates", "messages"])) as stream:
                async for part in stream:
                    seen.append(part)

    assert [(mode, type(payload[0])) for mode, payload in seen] == [("messages", AIMessageChunk)] * 2
    assert _texts(seen) == ["Die ", "Antwort "]


@pytest.mark.asyncio
async def test_every_messages_tuple_of_a_model_turn_comes_before_its_updates_tuple() -> None:
    @tool
    async def lookup() -> str:
        """Look up."""
        return "gefunden"

    graph = _agent([_tool_turn(_call("lookup", "c1")), AIMessage(content="Die Antwort")], [lookup])

    async with asyncio.timeout(_LIMIT_SECONDS):
        seen = await _drain(graph, _QUESTION, _config(), stream_mode=["updates", "messages"])

    turns: dict[int, list[int]] = {}
    updates: list[int] = []
    for index, (mode, payload) in enumerate(seen):
        if mode == "messages" and payload[1]["langgraph_node"] == "model":
            turns.setdefault(payload[1]["langgraph_step"], []).append(index)
        elif mode == "updates" and "model" in payload:
            updates.append(index)
    assert len(turns) == len(updates) == 2
    previous = -1
    for (_step, indices), update in zip(sorted(turns.items()), updates):
        assert previous < min(indices) and max(indices) < update
        previous = update


@pytest.mark.asyncio
async def test_the_chunks_of_a_reply_share_its_id_and_the_reply_does_not_go_out_again() -> None:
    graph = _agent([AIMessage(content="Die Antwort")], [])

    async with asyncio.timeout(_LIMIT_SECONDS):
        seen = await _drain(graph, _QUESTION, _config(), stream_mode=["updates", "messages"])
        reply = (await graph.aget_state(_config())).values["messages"][-1]

    sent = [payload[0] for mode, payload in seen if mode == "messages"]
    assert sent and all(isinstance(message, AIMessageChunk) for message in sent)
    assert {message.id for message in sent} == {reply.id}
    assert "".join(str(message.content) for message in sent) == reply.content == "Die Antwort"


# -- the OpenAI SDK's stream on both HTTP stacks it takes -------------------- #

_CHAT_CHUNK = {
    "id": "c1",
    "object": "chat.completion.chunk",
    "created": 0,
    "model": "m",
    "choices": [{"index": 0, "delta": {"content": "Die "}, "finish_reason": None}],
}
_TEXT_DELTA = {
    "type": "response.output_text.delta",
    "item_id": "m1",
    "output_index": 0,
    "content_index": 0,
    "delta": "Die ",
    "sequence_number": 1,
}
_FIRST_EVENT = {"chat": _CHAT_CHUNK, "responses": _TEXT_DELTA}
_STACKS = pytest.mark.parametrize("stack", [httpx2, httpx], ids=["httpx2", "httpx"])


def _event(data: dict[str, Any] | str) -> bytes:
    return f"data: {data if isinstance(data, str) else _json(data)}\n\n".encode()


def _body(stack: Any, parts: Sequence[bytes | Exception | None], closed: asyncio.Event) -> Any:
    """A streamed body on *stack*: bytes go out, an exception breaks the transport, ``None`` stalls it.

    *closed* is set once the client closes the body.
    """

    class Body(stack.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for part in parts:
                if part is None:
                    await asyncio.Event().wait()
                elif isinstance(part, Exception):
                    raise part
                else:
                    yield part

        async def aclose(self) -> None:
            closed.set()

    return Body()


def _sdk_client(stack: Any, body: Any) -> AsyncOpenAI:
    """An SDK client on *stack* (``httpx2`` or ``httpx``) whose answer streams *body*."""

    def answer(request: Any) -> Any:
        return stack.Response(200, headers={"content-type": "text/event-stream"}, stream=body)

    return AsyncOpenAI(
        api_key="k",
        base_url="https://provider.invalid/v1",
        max_retries=0,
        http_client=stack.AsyncClient(transport=stack.MockTransport(answer)),
    )


async def _open_stream(client: AsyncOpenAI, api: str) -> Any:
    if api == "chat":
        return await client.chat.completions.create(
            model="m", messages=[{"role": "user", "content": "Frage"}], stream=True
        )
    return await client.responses.create(model="m", input="Frage", stream=True)


@pytest.mark.asyncio
@_STACKS
async def test_leaving_an_sdk_stream_early_closes_its_body_on_either_http_stack(stack: Any) -> None:
    closed = asyncio.Event()

    async with asyncio.timeout(_LIMIT_SECONDS), _sdk_client(stack, _body(stack, [_event(_CHAT_CHUNK), None], closed)) as client:
        stream = await _open_stream(client, "chat")
        async with stream:
            async for chunk in stream:
                assert chunk.choices[0].delta.content == "Die "
                break
        assert closed.is_set()


@pytest.mark.asyncio
@_STACKS
async def test_cancelling_the_consumer_closes_the_sdk_stream_on_either_http_stack(stack: Any) -> None:
    closed = asyncio.Event()
    first = asyncio.Event()

    async with asyncio.timeout(_LIMIT_SECONDS), _sdk_client(stack, _body(stack, [_event(_CHAT_CHUNK), None], closed)) as client:

        async def consume() -> None:
            async with await _open_stream(client, "chat") as stream:
                async for _chunk in stream:
                    first.set()

        consumer = asyncio.create_task(consume())
        await first.wait()
        consumer.cancel()
        await asyncio.wait({consumer})
        assert consumer.cancelled() and closed.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("api", "end"),
    [("chat", []), ("chat", [_event("[DONE]")]), ("responses", [])],
    ids=["chat", "chat_done", "responses"],
)
async def test_an_sdk_stream_that_ends_before_its_final_event_raises_nothing(api: str, end: list[bytes]) -> None:
    """No ``finish_reason``, no ``response.completed``: the SDK has no error of its own for that."""
    body = _body(httpx2, [_event(_FIRST_EVENT[api]), *end], asyncio.Event())

    async with asyncio.timeout(_LIMIT_SECONDS), _sdk_client(httpx2, body) as client:
        async with await _open_stream(client, api) as stream:
            received = [event async for event in stream]

    assert len(received) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("api", ["chat", "responses"])
async def test_an_sdk_stream_whose_transport_breaks_raises_the_connection_error(api: str) -> None:
    cut = httpx2.RemoteProtocolError("peer closed connection without sending complete message body")
    body = _body(httpx2, [_event(_FIRST_EVENT[api]), cut], asyncio.Event())

    async with asyncio.timeout(_LIMIT_SECONDS), _sdk_client(httpx2, body) as client:
        async with await _open_stream(client, api) as stream:
            with pytest.raises(APIConnectionError) as raised:
                async for _received in stream:
                    pass

    assert type(raised.value) is APIConnectionError
    assert raised.value.__cause__ is cut


# -- the kernel's own footing on these seams --------------------------------- #

_AGENT_PACKAGE = "deepagents"
"""The agent package the kernel was built on before it moved to ``create_agent``."""


def test_the_former_agent_package_stays_out_of_the_dependencies_and_the_lock() -> None:
    root = Path(__file__).resolve().parents[3]

    assert _AGENT_PACKAGE not in (root / "pyproject.toml").read_text(encoding="utf-8")
    assert f'name = "{_AGENT_PACKAGE}"' not in (root / "uv.lock").read_text(encoding="utf-8")


def test_the_kernel_graph_holds_its_own_delta_state_with_the_public_reducer() -> None:
    from inqtrix.harness.runtime.graph_build import build_kernel_agent
    from inqtrix.harness.runtime.model_bridge import build_tool_chat_model
    from inqtrix.harness.runtime.state import MESSAGES_SNAPSHOT_FREQUENCY, messages_reducer
    from tests.agents.test_harness_kernel_contract import _ScriptedProvider

    graph = build_kernel_agent(
        build_tool_chat_model(_ScriptedProvider([])),
        tools=[],
        system_prompt="Test.",
        tool_budget=True,
        context_keep_messages=4,
        todo_texts=KERNEL_TODO_TEXTS,
    )
    channel = graph.channels["messages"]

    assert isinstance(channel, DeltaChannel)
    assert channel.snapshot_frequency == MESSAGES_SNAPSHOT_FREQUENCY == 50
    assert channel.reducer is messages_reducer


def test_the_kernel_reducer_keeps_the_semantics_of_add_messages() -> None:
    """Merge by id and a full reset, the case LangGraph's private delta reducer misses."""
    from inqtrix.harness.runtime.state import messages_reducer

    first = HumanMessage(content="alt", id="m1")
    edited = HumanMessage(content="neu", id="m1")
    fresh = HumanMessage(content="frisch", id="m2")

    assert messages_reducer([first], [[edited]]) == [edited]
    assert messages_reducer([first], [[RemoveMessage(id=REMOVE_ALL_MESSAGES), fresh]]) == [fresh]


def test_a_kernel_thread_takes_input_only_while_it_is_empty() -> None:
    """Nothing writes into a running thread, so no dangling tool call needs repair."""
    from inqtrix.harness.runtime.interrupts import parked_interrupt
    from inqtrix.harness.runtime.segment import segment_input
    from inqtrix.harness.contracts.segments import CheckpointView

    async def first_input():
        raise AssertionError("a thread that ran takes no first input")

    async def answer(parked):
        return {"kind": parked.kind}

    def choose(view):
        return run_on_configured_loop(
            segment_input(view, run_id="run", control=None, run_store=None, first_input=first_input, resume_value=answer)
        )

    started = CheckpointView(values={"messages": [HumanMessage(content="Frage")]})
    parked = CheckpointView(values=started.values, interrupts=(parked_interrupt("interrupt_1", {"kind": "children"}),))

    assert choose(started) is None
    resumed = choose(parked)
    assert isinstance(resumed, Command) and resumed.resume == {"kind": "children"}
