"""Contract tests for the kernel seam on LangChain's agent loop.

These tests ARE the upgrade gate of the agent framework: they freeze the
exact behavior the kernel runtime depends on — a tool surface of Inqtrix
tools and the planner only, the HITL interrupt payload and resume-decision
shapes, and park/resume across a REBUILT agent (a parked run resumes in
another worker process with a fresh compiled graph over the shared
checkpointer). A framework bump that changes any of these must fail here
before it can reach production.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("langchain")

from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from inqtrix.harness.runtime.graph_build import build_kernel_agent
from inqtrix.harness.runtime.model_bridge import build_tool_chat_model
from inqtrix.harness.runtime.middleware.tool_budget import (
    KernelToolBudgetExceeded,
    KernelToolBudgetMiddleware,
)
from inqtrix.providers.base import ChatTurn, LLMProvider, ToolCallRequest
from tests._process_loop import AwaitedRunnable, limited, run_on_configured_loop
from inqtrix.agents.prompts import KERNEL_TODO_TEXTS


class _ScriptedProvider(LLMProvider):
    """Replays scripted ChatTurns; records every chat() call."""

    def __init__(self, turns: list[ChatTurn]) -> None:
        self._turns = list(turns)
        self.calls: list[dict] = []

    def complete(self, prompt, **kwargs):  # type: ignore[override]
        raise AssertionError("kernel path must use chat(), not complete()")

    def is_available(self) -> bool:
        return True

    def supports_tool_calls(self, *, model=None) -> bool:
        return True

    def chat(self, messages, *, tools=None, model=None, **kwargs):  # type: ignore[override]
        self.calls.append({"messages": list(messages), "tools": tools})
        if not self._turns:
            raise AssertionError("scripted provider ran out of turns")
        return self._turns.pop(0)

    async def achat(self, messages, **kwargs):  # type: ignore[override]
        """The awaited call of the kernel: :meth:`chat` on the loop, with the keywords a sync twin passes on."""
        return self.chat(messages, **{name: value for name, value in kwargs.items() if value is not None})


def _text_turn(text: str) -> ChatTurn:
    return ChatTurn(
        text=text,
        tool_calls=(),
        finish_reason="stop",
        model="scripted",
        prompt_tokens=1,
        completion_tokens=1,
        raw=None,
    )


def _tool_call_turn(call_id: str, name: str, arguments: dict) -> ChatTurn:
    return ChatTurn(
        text="",
        tool_calls=(
            ToolCallRequest(id=call_id, name=name, arguments=arguments),
        ),
        finish_reason="tool_calls",
        model="scripted",
        prompt_tokens=1,
        completion_tokens=1,
        raw=None,
    )


def _tool_call_batch_turn(*calls: ToolCallRequest) -> ChatTurn:
    return ChatTurn(
        text="",
        tool_calls=tuple(calls),
        finish_reason="tool_calls",
        model="scripted",
        prompt_tokens=1,
        completion_tokens=1,
        raw=None,
    )


@tool
def echo_tool(text: str) -> str:
    """Gibt den Text zurueck."""
    return f"echo: {text}"


def _user_input(question: str) -> dict:
    return {"messages": [{"role": "user", "content": question}]}


def _kernel(*args, tool_call_limit: int | None = None, **kwargs) -> AwaitedRunnable:
    """The kernel's compiled graph, driven awaited as a run drives it.

    With *tool_call_limit* the graph holds its calls to that run-wide limit, which every call
    hands it as the segment's context, as a run does.
    """
    if tool_call_limit is None:
        return AwaitedRunnable(build_kernel_agent(*args, **kwargs, todo_texts=KERNEL_TODO_TEXTS), context=limited(0))
    return AwaitedRunnable(build_kernel_agent(*args, tool_budget=True, **kwargs, todo_texts=KERNEL_TODO_TEXTS), context=limited(tool_call_limit))


class _NoSegment:
    """The host of a graph that runs without a segment: no skill is pinned, so every turn hook passes."""

    def context(self):
        from types import SimpleNamespace

        return SimpleNamespace(skills=None, pins=SimpleNamespace(skill_revisions={}))


def _declared_turn_middleware() -> list:
    """The nodes the composition root adds before every model turn, from every declared plugin's hook."""
    from inqtrix.agents.prompts import HARNESS_NOTE_PREFIX
    from inqtrix.harness.runtime.middleware.turn_hooks import build_turn_middleware
    from tests._catalog import declared_catalog

    return build_turn_middleware(declared_catalog(), lambda segment: _NoSegment(), note_prefix=HARNESS_NOTE_PREFIX)


def test_an_approval_costs_the_run_no_super_steps(monkeypatch):
    """Approval resumes the same checkpoint and adds no model work."""
    import time

    from inqtrix.agents.kernel.algorithm import KernelAgentAlgorithm
    from tests.agents.test_kernel_prompt_events import ScriptedToolLLM, make_client, wait_status

    ended_at: list[int] = []
    close = KernelAgentAlgorithm._close_thread

    async def measured_close(self, deps, state_config, *, role):
        ended_at.append((await self._thread_state(deps, state_config)).step)
        await close(self, deps, state_config, role=role)

    monkeypatch.setattr(KernelAgentAlgorithm, "_close_thread", measured_close)

    def run(autonomy: str) -> None:
        search = ToolCallRequest(id="c_search", name="web_instant", arguments={"query": "aktuelle Quelle"})
        llm = ScriptedToolLLM(
            [
                ChatTurn(text="", tool_calls=(search,), finish_reason="tool_calls", model="high-model",
                         prompt_tokens=10, completion_tokens=5, raw=None),
                ChatTurn(text="Mit Quelle beantwortet.", tool_calls=(), finish_reason="stop", model="high-model",
                         prompt_tokens=10, completion_tokens=5, raw=None),
            ]
        )
        client = make_client(llm)
        ended = len(ended_at)
        with client:
            run_id = client.post(
                "/v1/runs",
                json={"question": "Suche bitte die aktuelle Quelle.", "mode": "agent_kernel", "autonomy": autonomy},
            ).json()["run_id"]
            if autonomy == "strict":
                wait_status(client, run_id, {"waiting_for_approval"})
                (approval,) = client.get(f"/v1/runs/{run_id}/approvals").json()["data"]
                decided = client.post(
                    f"/v1/runs/{run_id}/approvals/{approval['approval_id']}", json={"decision": "approve"}
                )
                assert decided.status_code == 200, decided.text
            wait_status(client, run_id, {"completed"})
            deadline = time.monotonic() + 10
            while len(ended_at) == ended:
                assert time.monotonic() < deadline, "the run's thread never ended"
                time.sleep(0.01)

    run("autonomous")
    run("strict")
    plain, approved = ended_at
    assert plain > 0
    assert approved == plain, f"an approval cost the run {approved - plain} super-step(s)"


def test_a_caller_without_its_own_limit_gets_the_generous_default():
    """A kernel run prices its own ceiling. Any other caller relies on the 9 999
    steps ``create_agent`` sets; LangGraph's own 25 would stop it after three turns."""
    agent = _kernel(
        build_tool_chat_model(_ScriptedProvider([]).achat), tools=[echo_tool], system_prompt="Test."
    )

    assert agent.config["recursion_limit"] == 9_999


def test_kernel_toolset_is_inqtrix_tools_plus_todos_only():
    provider = _ScriptedProvider([_text_turn("Fertig.")])
    agent = _kernel(
        build_tool_chat_model(provider.achat),
        tools=[echo_tool],
        system_prompt="Test.",
    )

    agent.invoke(_user_input("Hallo"))

    exposed = {t["function"]["name"] for t in provider.calls[0]["tools"]}
    # The kernel's own tools and the planner, nothing a framework adds.
    assert exposed == {"echo_tool", "write_todos"}, (
        f"kernel tool surface drifted: {sorted(exposed)} — a framework "
        "upgrade or a middleware added tools the kernel does not vet."
    )


def test_todos_survive_checkpoint_and_rebuilt_agent():
    todos = [{"content": "Check the source", "status": "in_progress"}]
    provider = _ScriptedProvider([
        _tool_call_turn("call_todos", "write_todos", {"todos": todos}),
        _text_turn("Task recorded."),
    ])
    saver = MemorySaver()
    config = {"configurable": {"thread_id": "todo-checkpoint"}}
    first = _kernel(
        build_tool_chat_model(provider.achat),
        tools=[echo_tool],
        system_prompt="Test.",
        checkpointer=saver,
        tool_call_limit=1,
    )
    first.invoke(_user_input("Track the task."), config=config)
    rebuilt = _kernel(
        build_tool_chat_model(_ScriptedProvider([]).achat),
        tools=[echo_tool],
        system_prompt="Test.",
        checkpointer=saver,
        tool_call_limit=1,
    )
    state = rebuilt.get_state(config).values
    assert state["todos"] == todos
    replies = [m for m in state["messages"] if m.type == "tool"]
    assert len(replies) == 1
    assert replies[0].tool_call_id == "call_todos"
    assert replies[0].status == "success"
    assert len(provider.calls) == 2


def test_a_tool_the_kernel_does_not_offer_cannot_execute():
    """A call to a filesystem tool, or any other unoffered name, ends as an error result."""
    provider = _ScriptedProvider([
        _tool_call_turn("call_unoffered", "read_file", {"file_path": "/secret"}),
        _text_turn("Access refused."),
    ])
    agent = _kernel(
        build_tool_chat_model(provider.achat), tools=[echo_tool], system_prompt="Test."
    )
    state = agent.invoke(_user_input("Read the file."))
    replies = [m for m in state["messages"] if m.type == "tool"]
    assert len(replies) == 1
    assert replies[0].tool_call_id == "call_unoffered"
    assert replies[0].status == "error"
    assert "read_file is not a valid tool" in replies[0].content
    assert "Unauthorized" not in replies[0].content


def test_kernel_tool_budget_allows_30_and_rejects_31() -> None:
    middleware = KernelToolBudgetMiddleware()
    runtime = SimpleNamespace(context=limited(30)())
    allowed = AIMessage(
        content="",
        tool_calls=[
            {"id": f"call_{index}", "name": "echo_tool", "args": {}}
            for index in range(30)
        ],
    )
    assert run_on_configured_loop(middleware.aafter_model({"messages": [allowed]}, runtime)) is None

    overflow = AIMessage(
        content="",
        tool_calls=[
            {"id": f"call_{index}", "name": "echo_tool", "args": {}}
            for index in range(31)
        ],
    )
    with pytest.raises(KernelToolBudgetExceeded) as raised:
        run_on_configured_loop(middleware.aafter_model({"messages": [overflow]}, runtime))
    assert raised.value.attempted == 31
    assert raised.value.batch_size == 31


def test_kernel_tool_budget_rejects_whole_overflowing_batch() -> None:
    executed: list[str] = []

    @tool
    def recording_tool(text: str) -> str:
        """Record execution for the batch-rejection contract."""
        executed.append(text)
        return text

    provider = _ScriptedProvider(
        [
            _tool_call_batch_turn(
                ToolCallRequest(
                    id="call_batch1",
                    name="recording_tool",
                    arguments={"text": "first"},
                ),
                ToolCallRequest(
                    id="call_batch2",
                    name="recording_tool",
                    arguments={"text": "second"},
                ),
            )
        ]
    )
    agent = _kernel(
        build_tool_chat_model(provider.achat),
        tools=[recording_tool],
        system_prompt="Test.",
        tool_call_limit=1,
    )

    with pytest.raises(KernelToolBudgetExceeded):
        agent.invoke(_user_input("Run batch"))
    assert executed == []


def test_hitl_interrupt_payload_shape_is_frozen():
    provider = _ScriptedProvider(
        [
            _tool_call_turn("call_gate1", "echo_tool", {"text": "hi"}),
            _text_turn("Fertig."),
        ]
    )
    agent = _kernel(
        build_tool_chat_model(provider.achat),
        tools=[echo_tool],
        system_prompt="Test.",
        interrupt_on={"echo_tool": True},
        checkpointer=MemorySaver(),
    )
    config = {"configurable": {"thread_id": "contract-payload"}}

    interrupts = [
        item
        for update in agent.stream(
            _user_input("Frage"), config=config, stream_mode="updates"
        )
        if "__interrupt__" in update
        for item in update["__interrupt__"]
    ]

    assert len(interrupts) == 1
    payload = interrupts[0].value
    assert set(payload.keys()) >= {"action_requests", "review_configs"}
    request = payload["action_requests"][0]
    assert request["name"] == "echo_tool"
    assert request["args"] == {"text": "hi"}
    review = payload["review_configs"][0]
    assert review["action_name"] == "echo_tool"
    assert review["allowed_decisions"] == [
        "approve",
        "edit",
        "reject",
        "respond",
    ]


def test_resume_approve_across_rebuilt_agent_executes_tool():
    checkpointer = MemorySaver()
    config = {"configurable": {"thread_id": "contract-resume"}}
    provider = _ScriptedProvider(
        [_tool_call_turn("call_gate2", "echo_tool", {"text": "weiter"})]
    )
    first = _kernel(
        build_tool_chat_model(provider.achat),
        tools=[echo_tool],
        system_prompt="Test.",
        interrupt_on={"echo_tool": True},
        checkpointer=checkpointer,
        tool_call_limit=1,
    )
    parked = any(
        "__interrupt__" in update
        for update in first.stream(
            _user_input("Frage"), config=config, stream_mode="updates"
        )
    )
    assert parked

    # A parked run resumes in ANOTHER worker: fresh compiled graph over
    # the shared checkpointer, resume decisions rebuilt from control rows.
    resume_provider = _ScriptedProvider([_text_turn("Erledigt.")])
    second = _kernel(
        build_tool_chat_model(resume_provider.achat),
        tools=[echo_tool],
        system_prompt="Test.",
        interrupt_on={"echo_tool": True},
        checkpointer=checkpointer,
        tool_call_limit=1,
    )
    updates = list(
        second.stream(
            Command(resume={"decisions": [{"type": "approve"}]}),
            config=config,
            stream_mode="updates",
        )
    )

    assert not any("__interrupt__" in u for u in updates)
    state = second.get_state(config)
    messages = state.values["messages"]
    tool_results = [
        m for m in messages if getattr(m, "type", "") == "tool"
    ]
    assert any("echo: weiter" in str(m.content) for m in tool_results)
    final = messages[-1]
    assert isinstance(final, AIMessage)
    assert final.content == "Erledigt."


def test_interrupt_id_is_stable_across_reentry_and_rebuild():
    """The kernel derives its tool-approval row ids from interrupt ids.

    A crash between park and decision re-enters the graph and must find
    the SAME interrupt id (idempotent approval create) — as must a
    resume through a rebuilt agent in another worker. An upstream
    change to id derivation breaks park/resume idempotency and must
    fail here.
    """
    checkpointer = MemorySaver()
    config = {"configurable": {"thread_id": "contract-intr-id"}}
    provider = _ScriptedProvider(
        [_tool_call_turn("call_gate9", "echo_tool", {"text": "x"})]
    )
    first = _kernel(
        build_tool_chat_model(provider.achat),
        tools=[echo_tool],
        system_prompt="Test.",
        interrupt_on={"echo_tool": True},
        checkpointer=checkpointer,
    )
    first_ids = [
        item.id
        for update in first.stream(
            _user_input("Frage"), config=config, stream_mode="updates"
        )
        if "__interrupt__" in update
        for item in update["__interrupt__"]
    ]

    rebuilt = _kernel(
        build_tool_chat_model(_ScriptedProvider([]).achat),
        tools=[echo_tool],
        system_prompt="Test.",
        interrupt_on={"echo_tool": True},
        checkpointer=checkpointer,
    )
    # Crash re-entry: stream(None) replays to the same pending gate.
    reentry_ids = [
        item.id
        for update in rebuilt.stream(
            None, config=config, stream_mode="updates"
        )
        if "__interrupt__" in update
        for item in update["__interrupt__"]
    ]
    state_ids = [
        item.id
        for task in rebuilt.get_state(config).tasks
        for item in task.interrupts
    ]
    assert first_ids and first_ids == reentry_ids == state_ids


def test_resume_reject_skips_tool_and_continues():
    checkpointer = MemorySaver()
    config = {"configurable": {"thread_id": "contract-reject"}}
    executed: list[str] = []

    @tool
    def gated_tool(text: str) -> str:
        """Aufzeichnendes Tool."""
        executed.append(text)
        return "ran"

    provider = _ScriptedProvider(
        [
            _tool_call_turn("call_gate3", "gated_tool", {"text": "nein"}),
            _text_turn("Verstanden, ohne Tool beantwortet."),
        ]
    )
    agent = _kernel(
        build_tool_chat_model(provider.achat),
        tools=[gated_tool],
        system_prompt="Test.",
        interrupt_on={"gated_tool": True},
        checkpointer=checkpointer,
    )
    assert any(
        "__interrupt__" in update
        for update in agent.stream(
            _user_input("Frage"), config=config, stream_mode="updates"
        )
    )

    updates = list(
        agent.stream(
            Command(resume={"decisions": [{"type": "reject"}]}),
            config=config,
            stream_mode="updates",
        )
    )

    assert not any("__interrupt__" in u for u in updates)
    assert executed == []
    final = agent.get_state(config).values["messages"][-1]
    assert final.content == "Verstanden, ohne Tool beantwortet."


def test_a_call_the_user_declined_ends_declined_and_never_failed():
    """The approval middleware answers a rejected call in place of its result, with an error status. Read by
    the stream, the call's finished row ends ``declined``: no failure, whatever the status of the answer."""
    from inqtrix.harness.contracts.events import TOOL_FINISHED_EVENT
    from inqtrix.harness.contracts.progress import ToolFinishedPayload
    from inqtrix.harness.runtime.stream import observe_update
    from tests._segments import stream_context

    checkpointer = MemorySaver()
    config = {"configurable": {"thread_id": "contract-declined"}}

    @tool
    def gated_tool(text: str) -> str:
        """Aufzeichnendes Tool."""
        return "ran"

    provider = _ScriptedProvider(
        [
            _tool_call_turn("call_gate4", "gated_tool", {"text": "nein"}),
            _text_turn("Verstanden, ohne Tool beantwortet."),
        ]
    )
    agent = _kernel(
        build_tool_chat_model(provider.achat),
        tools=[gated_tool],
        system_prompt="Test.",
        interrupt_on={"gated_tool": True},
        checkpointer=checkpointer,
    )
    parked = list(agent.stream(_user_input("Frage"), config=config, stream_mode="updates"))
    resumed = list(
        agent.stream(Command(resume={"decisions": [{"type": "reject"}]}), config=config, stream_mode="updates")
    )
    events: list[tuple[str, dict]] = []

    async def aemit(event_type: str, payload: dict) -> None:
        events.append((event_type, payload))

    segment = stream_context(aemit)
    for update in (*parked, *resumed):
        run_on_configured_loop(observe_update(segment, update, lambda: {}, {}, result_calls=frozenset()))

    [finished] = [payload for event_type, payload in events if event_type == TOOL_FINISHED_EVENT]
    ended = ToolFinishedPayload.model_validate(finished)
    assert (ended.invocation_id, ended.tool, ended.outcome) == ("call_gate4", "gated_tool", "declined")


def test_the_kernel_compacts_with_its_own_middleware_only():
    """The base-stack summarization is gone; the kernel's own compaction stays.

    The base would leave its state channel in the graph.
    """
    from inqtrix.harness.runtime.compaction import COMPACTION_STATE

    agent = _kernel(
        build_tool_chat_model(_ScriptedProvider([_text_turn("Done.")]).achat),
        tools=[echo_tool],
        system_prompt="Test.",
        context_keep_messages=1,
    )

    assert COMPACTION_STATE in agent.channels
    assert "_summarization_event" not in agent.channels
    agent.invoke(_user_input("Answer."))


def _hook_at_failure(monkeypatch, error):
    """The cleanup hook the segment left bound when its run failed with *error*, read at that moment."""
    from inqtrix.agents.kernel.algorithm import KernelAgentAlgorithm
    from tests.agents.test_kernel_prompt_events import ScriptedToolLLM, make_client, wait_status

    seen: list[object] = []
    run_kernel = KernelAgentAlgorithm.run

    async def run_once(self, request, *, runtime, context):
        try:
            return await run_kernel(self, request, runtime=runtime, context=context)
        except error:
            seen.append(context.segment.closing.close_thread)
            raise

    monkeypatch.setattr(KernelAgentAlgorithm, "run", run_once)
    client = make_client(ScriptedToolLLM([]))
    with client:
        run_id = client.post("/v1/runs", json={"question": "Wie ist die Lage?", "mode": "agent_kernel"}).json()["run_id"]
        wait_status(client, run_id, {"failed", "cancelled"})
    return seen


def test_a_run_that_fails_while_its_segment_prepares_still_ends_its_thread(monkeypatch):
    """The thread ends with the segment that ends the run, also where the segment fails before it read its state."""
    from inqtrix.agents.kernel.deps import KernelDeps
    from inqtrix.harness.contracts.errors import AuthorizationRevoked

    async def revoked(self, *args, **kwargs):
        raise AuthorizationRevoked("The run's sources are no longer authorized.")

    monkeypatch.setattr(KernelDeps, "hydrate_evidence", revoked)

    (hook,) = _hook_at_failure(monkeypatch, AuthorizationRevoked)
    assert hook is not None


def test_a_checkpoint_the_run_did_not_write_stays_when_its_run_fails(monkeypatch):
    """Raw data where the state expects objects fails the run, and its checkpoint stays as it is."""
    import contextlib

    from inqtrix.harness.contracts.errors import CheckpointTypeBlocked
    from inqtrix.runs import checkpointing

    @contextlib.contextmanager
    def blocked():
        yield [("inqtrix.unknown", "Type")]

    # The composition root hands the runtime this probe when it builds the kernel.
    monkeypatch.setattr(checkpointing, "blocked_checkpoint_types", blocked)

    assert _hook_at_failure(monkeypatch, CheckpointTypeBlocked) == [None]
