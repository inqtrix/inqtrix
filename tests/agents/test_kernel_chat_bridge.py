"""Kernel chat bridge contract.

Secures: the LangChain -> OpenAI message translation (roles, tool-call
re-serialization, tool_call_id threading), the ChatTurn -> AIMessage
mapping including native tool calls, tool binding to OpenAI function
schemas, and the per-generation usage hook.
"""

from __future__ import annotations

import pytest

pytest.importorskip("langchain_core")

from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from inqtrix.agents.kernel.chat_bridge import (
    build_tool_chat_model,
    messages_to_openai,
)
from inqtrix.providers.base import ChatTurn, LLMProvider, ToolCallRequest
from tests._process_loop import run_on_configured_loop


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
    usage: list[tuple[int, int]] = []
    chat_model = build_tool_chat_model(
        provider.achat,
        usage_hook=lambda p, c: usage.append((p, c)),
    )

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
    assert usage == [(33, 5)]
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


def test_a_turn_counts_the_input_it_read_anew_and_keeps_the_whole_size():
    from types import SimpleNamespace

    from inqtrix.agents.kernel.chat_bridge import (
        counted_usage_of_message,
        turn_usage_metadata,
    )

    turn = SimpleNamespace(prompt_tokens=1000, completion_tokens=10, cache_read_tokens=950)

    usage = turn_usage_metadata(turn)

    # Compaction reads the size of what was sent; the limits read what was new.
    assert usage["input_tokens"] == 1000
    assert usage["total_tokens"] == 1010
    assert counted_usage_of_message(SimpleNamespace(usage_metadata=usage)) == (50, 10)


def test_a_message_without_cache_details_counts_in_full():
    from types import SimpleNamespace

    from inqtrix.agents.kernel.chat_bridge import (
        counted_usage_of_message,
        turn_usage_metadata,
    )

    turn = SimpleNamespace(prompt_tokens=40, completion_tokens=5, cache_read_tokens=None)

    usage = turn_usage_metadata(turn)

    assert "input_token_details" not in usage
    assert counted_usage_of_message(SimpleNamespace(usage_metadata=usage)) == (40, 5)
    assert counted_usage_of_message(SimpleNamespace(usage_metadata=None)) == (0, 0)


def test_a_resumed_run_recovers_its_count_from_the_messages_without_cache_reads():
    from types import SimpleNamespace

    from inqtrix.agents.kernel.algorithm import _checkpointed_usage
    from inqtrix.agents.kernel.chat_bridge import turn_usage_metadata

    turn = SimpleNamespace(prompt_tokens=1000, completion_tokens=10, cache_read_tokens=950)
    message = SimpleNamespace(usage_metadata=turn_usage_metadata(turn))

    usage = _checkpointed_usage(SimpleNamespace(values={"messages": [message, message]}))

    assert usage == {"prompt_tokens": 100, "completion_tokens": 20}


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
    from inqtrix.agents.kernel.algorithm import _kernel_chat
    from inqtrix.agents.kernel.deps import set_kernel_deps

    first = _ScriptedProvider([_text_turn("one"), _text_turn("three")])
    second = _ScriptedProvider([_text_turn("two")])
    answers = []
    try:
        for spi, run_id in ((first, "run_a"), (second, "run_b"), (first, "run_a")):
            set_kernel_deps(_run_deps(spi, run_id=run_id))
            answers.append(run_on_configured_loop(_kernel_chat([{"role": "user", "content": run_id}])).text)
    finally:
        set_kernel_deps(None)

    assert answers == ["one", "two", "three"]
    assert [call["messages"][0]["content"] for call in first.calls] == ["run_a", "run_a"]
    assert [call["messages"][0]["content"] for call in second.calls] == ["run_b"]


def test_a_stop_during_the_model_call_ends_the_request():
    """A run stopped while its model call runs ends that request at once, not when the provider answers.

    The stop cancels the task that awaits the call; the gateway hands the cancel on to the request.
    """
    import asyncio
    import time

    from inqtrix.agents.kernel.algorithm import _kernel_chat
    from inqtrix.agents.kernel.deps import set_kernel_deps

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
        call = asyncio.ensure_future(_kernel_chat([{"role": "user", "content": "Take your time."}]))
        await started.wait()
        stopped = time.monotonic()
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        await asyncio.wait_for(ended.wait(), 1)
        return time.monotonic() - stopped

    set_kernel_deps(_run_deps(Hanging([])))
    try:
        assert run_on_configured_loop(stop_during_the_call()) < 1, "the request ran on after the stop"
    finally:
        set_kernel_deps(None)


@pytest.mark.parametrize("guard", ["budget", "source"])
def test_the_model_boundary_stops_a_run_before_its_provider(guard: str) -> None:
    """A run that spent its token budget, or read a source it may no longer read, gets no
    further model call: the boundary stops it before the provider. Both checks stand on
    their own, apart from the stop of a run, which cancels the task that awaits the call."""
    from inqtrix.agents.kernel.algorithm import _kernel_chat
    from inqtrix.agents.kernel.deps import set_kernel_deps
    from inqtrix.exceptions import AgentTokenBudgetExceeded
    from inqtrix.harness.contracts.errors import AuthorizationRevoked, OperationError

    class _Revoked:
        async def validate_receipt(self, context, receipt):
            raise OperationError.domain("context.not_found", "Source unavailable")

    provider = _ScriptedProvider([_text_turn("Kommt nicht.")])
    deps = _run_deps(provider)
    if guard == "budget":
        deps.token_budget = 10
        deps.prior_usage = {"prompt_tokens": 8, "completion_tokens": 4}
        stopped_by: type[Exception] = AgentTokenBudgetExceeded
    else:
        deps.source_service = _Revoked()
        deps.remember_source_receipt({"owner_origin_run_ids": ["run_earlier"]})
        stopped_by = AuthorizationRevoked
    set_kernel_deps(deps)
    try:
        with pytest.raises(stopped_by):
            run_on_configured_loop(_kernel_chat([{"role": "user", "content": "Weiter."}]))
    finally:
        set_kernel_deps(None)

    assert provider.calls == []
