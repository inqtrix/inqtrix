"""Kernel chat bridge contract.

Secures: the LangChain -> OpenAI message translation (roles, tool-call
re-serialization, tool_call_id threading), the ChatTurn -> AIMessage
mapping including native tool calls, tool binding to OpenAI function
schemas, and the per-generation usage hook.

A streamed turn takes the same steps as the block path and gives the same
message: its text as it arrives, its calls under ids new to the thread, its
usage booked once and the provider's state in its last part, a refused input
as the capacity error and refused arguments as the error the recovery
repairs. Leaving the stream closes the provider's.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest

pytest.importorskip("langchain_core")

from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from inqtrix.harness.contracts.model import PROVIDER_STATE_KWARG
from inqtrix.harness.runtime.model_bridge import build_tool_chat_model, messages_to_openai
from inqtrix.providers.base import ChatTurn, LLMProvider, ToolCallRequest
from tests._process_loop import run_on_configured_loop
from tests.providers._stream_contract import MODEL, PROVIDER, call_part, finish, state_block, text, usage


class _ScriptedProvider(LLMProvider):
    """Provider double recording chat() calls and replaying scripted turns."""

    def __init__(self, turns: list[ChatTurn]) -> None:
        self._turns = list(turns)
        self.calls: list[dict] = []

    def complete(self, prompt, **kwargs):  # type: ignore[override]
        raise AssertionError("kernel bridge must use chat(), not complete()")

    def is_available(self) -> bool:
        return True

    def supports_tool_calls(self, *, model=None) -> bool:
        return True

    def chat(self, messages, *, tools=None, model=None, **kwargs):  # type: ignore[override]
        self.calls.append(
            {
                "messages": list(messages),
                "tools": tools,
                "model": model,
                "kwargs": dict(kwargs),
            }
        )
        return self._turns.pop(0)

    async def achat(self, messages, **kwargs):  # type: ignore[override]
        """The awaited turn the bridge sends: :meth:`chat`, with the keywords a sync twin passes on."""
        return self.chat(messages, **{name: value for name, value in kwargs.items() if value is not None})


def _text_turn(text: str) -> ChatTurn:
    return ChatTurn(
        text=text,
        tool_calls=(),
        finish_reason="stop",
        model="gpt-test",
        prompt_tokens=21,
        completion_tokens=9,
        raw=None,
    )


def _tool_turn() -> ChatTurn:
    return ChatTurn(
        text="",
        tool_calls=(
            ToolCallRequest(
                id="call_web1",
                name="web_instant",
                arguments={"query": "EU AI Act Fristen"},
            ),
        ),
        finish_reason="tool_calls",
        model="gpt-test",
        prompt_tokens=33,
        completion_tokens=5,
        raw=None,
    )


def test_messages_to_openai_maps_all_roles():
    payload = messages_to_openai(
        [
            SystemMessage(content="Du bist der Kernel."),
            HumanMessage(content="Frage."),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_1",
                        "name": "web_instant",
                        "args": {"query": "x"},
                        "type": "tool_call",
                    }
                ],
            ),
            ToolMessage(content="Ergebnis.", tool_call_id="call_1"),
            AIMessage(content="Fertig."),
        ]
    )
    assert payload[0] == {"role": "system", "content": "Du bist der Kernel."}
    assert payload[1] == {"role": "user", "content": "Frage."}
    assistant = payload[2]
    assert assistant["role"] == "assistant"
    assert assistant["content"] is None
    assert assistant["tool_calls"] == [
        {
            "id": "call_1",
            "type": "function",
            "function": {
                "name": "web_instant",
                "arguments": '{"query": "x"}',
            },
        }
    ]
    assert payload[3] == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": "Ergebnis.",
    }
    assert payload[4] == {"role": "assistant", "content": "Fertig."}


def test_invoke_maps_tool_calls_and_reports_usage():
    provider = _ScriptedProvider([_tool_turn()])
    chat_model = build_tool_chat_model(provider.achat)

    result = run_on_configured_loop(chat_model.ainvoke([HumanMessage(content="Recherchiere.")]))

    assert isinstance(result, AIMessage)
    assert result.tool_calls == [
        {
            "id": "call_web1",
            "name": "web_instant",
            "args": {"query": "EU AI Act Fristen"},
            "type": "tool_call",
        }
    ]
    assert result.response_metadata["finish_reason"] == "tool_calls"
    assert result.usage_metadata == {"input_tokens": 33, "output_tokens": 5, "total_tokens": 38}
    # The route of the run's gateway picks the model; the bridge names none.
    assert provider.calls[0]["model"] is None


def test_bind_tools_converts_to_openai_schema_and_forwards():
    def web_instant(query: str) -> str:
        """Fuehrt eine schnelle Websuche aus."""
        return query

    provider = _ScriptedProvider([_text_turn("Antwort.")])
    bound = build_tool_chat_model(provider.achat).bind_tools([web_instant])

    result = run_on_configured_loop(bound.ainvoke([HumanMessage(content="Hi")]))

    assert result.content == "Antwort."
    assert result.tool_calls == []
    tools = provider.calls[0]["tools"]
    assert tools is not None and len(tools) == 1
    assert tools[0]["type"] == "function"
    assert tools[0]["function"]["name"] == "web_instant"
    assert "query" in tools[0]["function"]["parameters"]["properties"]


def test_unbound_invoke_sends_no_tools():
    provider = _ScriptedProvider([_text_turn("Hallo.")])
    run_on_configured_loop(build_tool_chat_model(provider.achat).ainvoke([HumanMessage(content="Hi")]))
    assert provider.calls[0]["tools"] is None


def _web_instant(query: str) -> str:
    """Fuehrt eine schnelle Websuche aus."""
    return query


@pytest.mark.parametrize("bound", ["any", "required"])
def test_an_obligation_to_call_a_tool_reaches_the_provider(bound):
    """A typed role result binds ``tool_choice="any"`` (the framework's
    ToolStrategy). The provider must receive that obligation in its own
    vocabulary; without it a role may end with prose instead of its
    typed result."""
    provider = _ScriptedProvider([_tool_turn()])
    bound_model = build_tool_chat_model(provider.achat).bind_tools(
        [_web_instant], tool_choice=bound
    )

    run_on_configured_loop(bound_model.ainvoke([HumanMessage(content="Prüfe.")]))

    assert provider.calls[0]["kwargs"]["tool_choice"] == "required"


def test_a_binding_without_an_obligation_sends_none():
    """The conversational kernel binds no ``tool_choice``: its turns stay
    free to answer in text, so nothing is sent."""
    provider = _ScriptedProvider([_text_turn("Antwort."), _text_turn("Hallo.")])
    model = build_tool_chat_model(provider.achat)

    run_on_configured_loop(model.bind_tools([_web_instant], tool_choice=None).ainvoke([HumanMessage(content="Hi")]))
    run_on_configured_loop(model.bind_tools([_web_instant]).ainvoke([HumanMessage(content="Hi")]))

    assert [call["kwargs"].get("tool_choice", "absent") for call in provider.calls] == [
        "absent",
        "absent",
    ]


def test_an_unknown_tool_choice_is_refused_before_the_provider_call():
    """A binding the bridge cannot express is refused, never dropped."""
    provider = _ScriptedProvider([_text_turn("Antwort.")])
    bound_model = build_tool_chat_model(provider.achat).bind_tools(
        [_web_instant],
        tool_choice={"type": "function", "function": {"name": "web_instant"}},
    )

    with pytest.raises(ValueError, match="tool_choice"):
        run_on_configured_loop(bound_model.ainvoke([HumanMessage(content="Hi")]))
    assert provider.calls == []


def test_a_turn_keeps_the_whole_size_and_the_cache_share():
    from types import SimpleNamespace

    from inqtrix.harness.runtime.model_bridge import turn_usage_metadata

    turn = SimpleNamespace(prompt_tokens=1000, completion_tokens=10, cache_read_tokens=950)

    usage = turn_usage_metadata(turn)

    # Compaction reads the full size including the cache share.
    assert usage["input_tokens"] == 1000
    assert usage["total_tokens"] == 1010
    assert usage["input_token_details"] == {"cache_read": 950}


def test_a_message_without_cache_details_counts_in_full():
    from types import SimpleNamespace

    from inqtrix.harness.runtime.model_bridge import turn_usage_metadata

    turn = SimpleNamespace(prompt_tokens=40, completion_tokens=5, cache_read_tokens=None)

    usage = turn_usage_metadata(turn)

    assert "input_token_details" not in usage
    assert usage == {"input_tokens": 40, "output_tokens": 5, "total_tokens": 45}


def test_a_structured_response_counts_the_input_read_anew():
    from types import SimpleNamespace

    from inqtrix.providers.gateway import _usage

    response = SimpleNamespace(prompt_tokens=1000, completion_tokens=10, cache_read_tokens=950)

    assert _usage(response) == {"prompt_tokens": 50, "completion_tokens": 10}


def _run_deps(spi, *, run_id: str = "run_bridge"):
    """A run's deps with the gateway and route ``_build_deps`` gives it, over *spi*."""
    from inqtrix.agents.kernel.deps import KernelDeps
    from inqtrix.providers.gateway import ModelGateway
    from inqtrix.settings import AgentPlatformSettings

    deps = KernelDeps(
        run_id=run_id, control=None, platform=AgentPlatformSettings(), llm=spi, model=None,
        reasoning_effort=None, timeout=20,
    )
    deps.model_gateway = ModelGateway(spi, models=None, platform=deps.platform, timeout_seconds=deps.timeout)
    deps.model_route = deps.model_gateway.route("agent_kernel")
    return deps


def test_one_bridge_serves_each_run_from_the_provider_of_its_bundle():
    """The compiled graph is shared across runs and stacks; each call reaches its own run's provider."""
    from inqtrix.agents.kernel.algorithm import kernel_chat

    first = _ScriptedProvider([_text_turn("one"), _text_turn("three")])
    second = _ScriptedProvider([_text_turn("two")])
    answers = []
    for spi, run_id in ((first, "run_a"), (second, "run_b"), (first, "run_a")):
        segment_of = _run_deps(spi, run_id=run_id).segment_context
        answers.append(run_on_configured_loop(
            kernel_chat([{"role": "user", "content": run_id}], segment_of=segment_of)
        ).text)

    assert answers == ["one", "two", "three"]
    assert [call["messages"][0]["content"] for call in first.calls] == ["run_a", "run_a"]
    assert [call["messages"][0]["content"] for call in second.calls] == ["run_b"]


def test_a_stop_during_the_model_call_ends_the_request():
    """A run stopped while its model call runs ends that request at once, not when the provider answers.

    The stop cancels the task that awaits the call; the gateway hands the cancel on to the request.
    """
    import asyncio
    import time

    from inqtrix.agents.kernel.algorithm import kernel_chat

    started, ended = asyncio.Event(), asyncio.Event()

    class Hanging(_ScriptedProvider):
        async def achat(self, messages, **kwargs):  # type: ignore[override]
            started.set()
            try:
                await asyncio.sleep(3)
            finally:
                ended.set()
            return _text_turn("Too late.")

    async def stop_during_the_call() -> float:
        call = asyncio.ensure_future(
            kernel_chat([{"role": "user", "content": "Take your time."}], segment_of=hanging.segment_context)
        )
        reached = asyncio.ensure_future(started.wait())
        await asyncio.wait({call, reached}, timeout=5, return_when=asyncio.FIRST_COMPLETED)
        if call.done():
            # A call that ends before it reaches its provider fails the test with its own error, never hangs it.
            reached.cancel()
            call.result()
        assert started.is_set(), "the call never reached its provider"
        stopped = time.monotonic()
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        await asyncio.wait_for(ended.wait(), 1)
        return time.monotonic() - stopped

    hanging = _run_deps(Hanging([]))
    assert run_on_configured_loop(stop_during_the_call()) < 1, "the request ran on after the stop"


def test_the_model_boundary_stops_a_revoked_source_before_the_provider() -> None:
    from inqtrix.agents.kernel.algorithm import kernel_chat
    from inqtrix.harness.contracts.errors import AuthorizationRevoked, OperationError

    class _Revoked:
        async def validate_receipt(self, context, receipt):
            raise OperationError.domain("context.not_found", "Source unavailable")

    provider = _ScriptedProvider([_text_turn("Kommt nicht.")])
    deps = _run_deps(provider)
    deps.source_service = _Revoked()
    deps.remember_source_receipt({"owner_origin_run_ids": ["run_earlier"]})
    with pytest.raises(AuthorizationRevoked):
        run_on_configured_loop(kernel_chat([{"role": "user", "content": "Weiter."}], segment_of=deps.segment_context))

    assert provider.calls == []


# -- the stream of a turn ------------------------------------------------- #


WAIT = "wait"
"""A part of a scripted stream: the provider says nothing more until the stream is left."""


class _Streams:
    """The provider stream of each model turn as a test scripts it: a call yields the parts of its turn.

    A part that is an exception breaks the stream there; :data:`WAIT` holds it. It counts the streams it
    closed, however they ended, and the first part each stream handed on.
    """

    def __init__(self, *turns: Sequence[Any]) -> None:
        self.turns = [list(turn) for turn in turns]
        self.calls: list[dict[str, Any]] = []
        self.closed = 0
        self.handed = asyncio.Event()

    async def __call__(self, messages: Any, *, tools: Any = None, tool_choice: Any = None) -> AsyncIterator[Any]:
        self.calls.append({"messages": messages, "tools": tools, "tool_choice": tool_choice})
        parts = self.turns.pop(0)
        try:
            for part in parts:
                if isinstance(part, BaseException):
                    raise part
                if part == WAIT:
                    await asyncio.Event().wait()
                yield part
                self.handed.set()
        finally:
            self.closed += 1


_STATE = {"type": "thinking", "thinking": "Zölle prüfen", "signature": "sig-1"}


def _block_turn() -> ChatTurn:
    """The turn of :func:`_streamed_parts` as the block path returns it."""
    return ChatTurn(
        text="Die Antwort [W1].",
        tool_calls=(ToolCallRequest(id="call_web1", name="web_instant", arguments={"query": "Zölle"}),),
        finish_reason="tool_calls",
        model=MODEL,
        prompt_tokens=33,
        completion_tokens=5,
        cache_read_tokens=3,
        provider_state={"provider": PROVIDER, "model": MODEL, "content": [_STATE]},
    )


def _streamed_parts() -> list[Any]:
    """The same turn in parts: a thinking block between two text parts, the arguments over three parts."""
    return [
        text("Die "),
        state_block(_STATE),
        text("Antwort [W1]."),
        call_part("call_web1", '{"que', name="web_instant"),
        call_part("call_web1", 'ry": "Zö'),
        call_part("call_web1", 'lle"}'),
        usage(33, 5, cache_read_tokens=3),
        finish("tool_calls"),
    ]


def _shape(message: Any) -> dict[str, Any]:
    """What a turn's message carries for the run: text, calls, finish, model, usage and the provider's state."""
    return {
        "content": message.content,
        "tool_calls": message.tool_calls,
        "finish_reason": message.response_metadata.get("finish_reason"),
        "model_name": message.response_metadata.get("model_name"),
        "usage": message.usage_metadata,
        "state": message.additional_kwargs.get(PROVIDER_STATE_KWARG),
    }


def _bound(model: Any) -> Any:
    return model.bind_tools([_web_instant])


def test_a_stream_gives_the_message_the_block_path_gives() -> None:
    block = run_on_configured_loop(
        _bound(build_tool_chat_model(_ScriptedProvider([_block_turn()]).achat))
        .ainvoke([HumanMessage(content="Prüfe die Zölle.")])
    )
    streams = _Streams(_streamed_parts())
    streamed = run_on_configured_loop(
        _bound(build_tool_chat_model(_ScriptedProvider([]).achat, stream=streams))
        .ainvoke([HumanMessage(content="Prüfe die Zölle.")], stream=True)
    )

    assert _shape(streamed) == _shape(block)
    assert streamed.usage_metadata["input_token_details"] == {"cache_read": 3}
    assert streams.calls[0]["messages"] == [{"role": "user", "content": "Prüfe die Zölle."}]


def test_the_stream_keeps_usage_and_state_in_the_last_chunk() -> None:
    model = build_tool_chat_model(_ScriptedProvider([]).achat, stream=_Streams(_streamed_parts()))

    async def chunks() -> list[Any]:
        return [chunk async for chunk in _bound(model).astream([HumanMessage(content="Prüfe die Zölle.")])]

    parts = run_on_configured_loop(chunks())

    assert parts[-1].usage_metadata["total_tokens"] == 38
    assert [bool(part.usage_metadata) for part in parts] == [False] * (len(parts) - 1) + [True]
    assert [PROVIDER_STATE_KWARG in part.additional_kwargs for part in parts] == [False] * (len(parts) - 1) + [True]
    assert [part.text for part in parts[:-1] if part.text] == ["Die ", "Antwort [W1]."]


def test_the_stream_assigns_unique_call_ids_like_the_block_path() -> None:
    history = [
        HumanMessage(content="Prüfe die Zölle."),
        AIMessage(content="", tool_calls=[{"id": "call_web1", "name": "web_instant", "args": {"query": "a"}}]),
        ToolMessage(content="Ergebnis.", tool_call_id="call_web1"),
    ]
    block = run_on_configured_loop(_bound(build_tool_chat_model(_ScriptedProvider([_block_turn()]).achat)).ainvoke(history))
    streamed = run_on_configured_loop(
        _bound(build_tool_chat_model(_ScriptedProvider([]).achat, stream=_Streams(_streamed_parts()))).ainvoke(
            history, stream=True
        )
    )

    assert [call["id"] for call in streamed.tool_calls] == [call["id"] for call in block.tool_calls] == ["call_web1_1"]


def test_a_context_overflow_in_the_stream_is_the_capacity_error() -> None:
    from langchain_core.exceptions import ContextOverflowError

    from inqtrix.harness.contracts.errors import AgentModelCapacityError, ModelCapacityReason

    model = build_tool_chat_model(
        _ScriptedProvider([]).achat,
        stream=_Streams([text("Die "), ContextOverflowError("input too long")]),
    )

    with pytest.raises(AgentModelCapacityError) as raised:
        run_on_configured_loop(model.ainvoke([HumanMessage(content="Prüfe.")], stream=True))

    assert raised.value.reason is ModelCapacityReason.CONTEXT_WINDOW


def test_invalid_tool_arguments_in_the_stream_are_the_recoverable_error() -> None:
    """The refused turn was generated all the same: its usage is booked once, with the calls as written."""
    from inqtrix.harness.contracts.errors import AgentToolArgumentsError

    model = build_tool_chat_model(
        _ScriptedProvider([]).achat,
        stream=_Streams(
            [text("Ich suche."), call_part("call_1", '{"query": ', name="web_instant"), usage(40, 6, cache_read_tokens=10), finish("tool_calls")]
        ),
    )

    with pytest.raises(AgentToolArgumentsError) as raised:
        run_on_configured_loop(_bound(model).ainvoke([HumanMessage(content="Prüfe.")], stream=True))

    assert raised.value.turn.input_tokens == 40 and raised.value.turn.output_tokens == 6
    assert raised.value.raw_tool_calls[0]["function"]["arguments"] == '{"query": '


def test_a_cancel_between_two_chunks_closes_the_provider_stream() -> None:
    """The bridge holds the provider's stream under ``aclosing``: leaving the bridge's stream between two parts
    closes the provider's in the same step, never later by the collector."""
    streams = _Streams([text("Die "), WAIT])
    model = build_tool_chat_model(_ScriptedProvider([]).achat, stream=streams)

    async def leave_after_the_first_part() -> int:
        stream = model._astream([HumanMessage(content="Prüfe.")])
        first = await anext(stream)
        assert first.message.text == "Die "
        await stream.aclose()
        return streams.closed

    assert run_on_configured_loop(leave_after_the_first_part()) == 1


def test_after_a_break_the_message_holds_only_the_text_of_the_new_attempt() -> None:
    """A stream that broke after its first words is not sent again within its model run: the run ends as broken,
    the recovery runs the turn once more as a new model run, and the thread's message holds only the new text."""
    from langchain_core.messages import HumanMessage as Human
    from langgraph.checkpoint.memory import InMemorySaver

    from inqtrix.agents.prompts import KERNEL_TODO_TEXTS
    from inqtrix.harness.contracts.errors import StreamInterrupted
    from inqtrix.harness.runtime.graph_build import build_kernel_agent
    from inqtrix.harness.runtime.segment import stream_segment
    from tests.harness.runtime.test_compaction import _World

    world = _World("runBridgeBreak", [])
    streams = _Streams(
        [text("Alt "), StreamInterrupted("Scripted call broke after its answer began.", original=ConnectionError("reset"))],
        [text("Neu."), usage(12, 3), finish()],
    )
    graph = build_kernel_agent(
        build_tool_chat_model(world.provider.achat, stream=streams),
        tools=[], system_prompt="Test.", checkpointer=InMemorySaver(), todo_texts=KERNEL_TODO_TEXTS,
    )
    config = {"configurable": {"thread_id": "runBridgeBreak"}, "recursion_limit": 20}

    async def unread(update: Any) -> list[Any]:
        return []

    async def segment() -> list[Any]:
        await stream_segment(
            graph, {"messages": [Human(content="Frage")]}, config=config, context=world.deps.segment_context(),
            observe=unread, durability="sync",
        )
        return (await graph.aget_state(config)).values["messages"]

    messages = run_on_configured_loop(segment())

    assert [message.content for message in messages if message.type == "ai"] == ["Neu."]
    assert len(streams.calls) == 2


@pytest.mark.usefixtures("standalone_provider_calls")
def test_a_plugins_model_call_streams_through_the_gateway_with_usage() -> None:
    from inqtrix.agents.kernel.segment_ports import KernelModelPort
    from inqtrix.harness.contracts.model import ModelRequest
    from tests.providers._stream_contract import Request, ScriptedStreamProvider, assemble

    provider = ScriptedStreamProvider(Request(deltas=(text("Ja."), usage(20, 4, cache_read_tokens=5), finish())))
    deps = _run_deps(provider)
    events: list[tuple[str, dict[str, Any]]] = []

    async def aemit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))

    deps.aevent_sink = aemit
    port = KernelModelPort(deps)
    request = ModelRequest(route=port.route("agent_kernel"), messages=[{"role": "user", "content": "Passt das?"}])

    reply = run_on_configured_loop(assemble(port.stream(request)))

    assert reply.text == "Ja."
    assert (reply.input_tokens, reply.cache_read_tokens, reply.output_tokens) == (20, 5, 4)
    assert [kind for kind, _payload in events] == ["inqtrix.node.model_resolution"]
