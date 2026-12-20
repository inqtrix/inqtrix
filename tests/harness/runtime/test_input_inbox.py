"""What reaches the next model step and which checkpoint proves it."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from inqtrix.harness.contracts.ports import AgentInput


def _hint(n: int = 1) -> AgentInput:
    return AgentInput(
        input_id=f"inp_{n}", session_id="as_test", target_run_id="run_test", client_key=uuid.uuid4(),
        sequence=n, text="Keep the two dates separate.", delivery="next_step", source_refs=(),
        state="claimed", hold_reason=None, created_at=1, consumed_at=None, followup_run_id=None,
    )


@pytest.mark.parametrize("keep", [2, 12])
def test_first_view_keeps_all_new_hints_once_and_the_unanswered_tool_pair(keep):
    from inqtrix.harness.runtime.compaction import run_assignment, safe_cutoff
    from inqtrix.harness.runtime.middleware.input_inbox import input_message
    from inqtrix.harness.runtime.state import messages_reducer

    hints = [input_message(_hint(n)) for n in range(16)]
    original = HumanMessage(content="Compare the sources.")
    early = [original, *hints]
    assert safe_cutoff(early, keep) == 0
    assert run_assignment(early) == original.content
    call = AIMessage(content="", tool_calls=[{"id": "call", "name": "lookup", "args": {}}])
    reply = ToolMessage(content="Result", tool_call_id="call")
    state = messages_reducer([original, call, reply], [hints, [hints[0]]])
    assert len(state) == 19
    assert safe_cutoff(state, keep) == 1
    assert [row.content for row in state[3:]] == [hints[0].content] * 16
    state.append(AIMessage(content="Done."))
    assert safe_cutoff(state, keep) == len(state) - keep


@pytest.mark.asyncio
async def test_recovery_distinguishes_committed_pending_and_unwritten_hints():
    from inqtrix.harness.runtime.middleware.input_inbox import input_message, reconcile_inputs
    from inqtrix.services.agent_input_inbox import AgentInputInbox

    rows = [_hint(n) for n in range(3)]
    messages = [input_message(row) for row in rows]
    ctx = SimpleNamespace(authority_check=AsyncMock(), events=SimpleNamespace(flush=AsyncMock()))
    changes = []

    async def transition(context, action, ids):
        changes.append((action, ids))
        return set(ids), None

    inbox = AgentInputInbox(
        SimpleNamespace(read_inputs=AsyncMock(return_value=rows), transition_inputs=transition), ctx, lambda _: None,
    )
    await inbox.restore()
    config = {"configurable": {"thread_id": "run_test", "checkpoint_id": "step"}}
    graph = SimpleNamespace(aget_state=AsyncMock(return_value=SimpleNamespace(
        metadata={"step": 1}, values={"messages": messages[:1]}, config=config,
    )))
    head = SimpleNamespace(checkpoint_id="step", values={"messages": messages[:2]})
    saver = SimpleNamespace(aget_tuple=AsyncMock(return_value=SimpleNamespace(
        checkpoint={"id": "step"}, pending_writes=[("task", "messages", messages[1:2])],
    )))
    await reconcile_inputs(graph, saver, config, head, inbox, blocked=[])
    assert changes == [("consume", ("inp_0",)), ("adopt", ("inp_1",)), ("release", ("inp_2",))]
    assert inbox.claimed == (rows[1],)
    assert not inbox.settled
    assert inbox.user_words == (rows[0].text,)
    await inbox.mark_consumed(frozenset({messages[1].id}))
    await inbox.mark_consumed(frozenset({messages[1].id}))
    assert inbox.settled
    assert changes[3:] == [("consume", ("inp_1",))]
    assert inbox.user_words == (rows[0].text, rows[1].text)


@pytest.mark.asyncio
async def test_an_unknown_checkpoint_or_an_unrelated_message_never_proves_delivery():
    from inqtrix.harness.contracts.errors import CheckpointInputUnsafe
    from inqtrix.harness.runtime.middleware.input_inbox import input_message, reconcile_inputs

    row = _hint()
    inbox = SimpleNamespace(claimed=[row], reconcile=AsyncMock())
    message = input_message(row)
    config = {"configurable": {"thread_id": "run_test", "checkpoint_id": "step"}}
    head = SimpleNamespace(checkpoint_id="step", values={"messages": [message]})
    saved = SimpleNamespace(metadata={"step": 1}, config=config, values=head.values)
    graph = SimpleNamespace(aget_state=AsyncMock(return_value=saved))
    record = SimpleNamespace(checkpoint={"id": "step"}, pending_writes=[])
    saver = SimpleNamespace(aget_tuple=AsyncMock(return_value=record))
    for metadata, current, writes in (
        (None, message, []),
        ({}, HumanMessage(id=message.id, content=message.content), []),
        ({}, AIMessage(id=message.id, content=message.content), []),
        ({}, message.model_copy(update={"content": "changed"}), []),
        ({}, message, [(str(uuid.UUID(int=0)), "messages", [message])]),
    ):
        saved.metadata = metadata
        saved.values = {"messages": [current]}
        record.pending_writes = writes
        with pytest.raises(CheckpointInputUnsafe):
            await reconcile_inputs(graph, saver, config, head, inbox, blocked=[])
    inbox.reconcile.assert_not_awaited()


def test_a_hint_during_a_question_is_not_an_answer_and_reaches_the_next_model_turn_once():
    from tests.agents.test_kernel_walking_skeleton import (
        ScriptedToolLLM, _answer_turn, _ask_turn, make_kernel_client, run_events, wait_status,
    )

    llm = ScriptedToolLLM([_ask_turn(), _answer_turn()])
    with make_kernel_client(llm) as client:
        sid = "as_waiting"
        submitted = client.post("/v1/runs", json={
            "session_id": sid, "mode": "agent_kernel", "question": "Fasse das Beispiel zusammen.",
        })
        assert submitted.status_code == 202
        rid = submitted.json()["run_id"]
        wait_status(client, rid, {"waiting_for_input"})
        questions = f"/v1/runs/{rid}/clarifications"
        question, = client.get(questions).json()["data"]
        path = f"/v1/agent-sessions/{sid}/inputs"
        text = "Bitte nenne beide Stichtage getrennt."
        original = {"target_run_id": rid, "delivery": "next_step", "text": text, "client_key": str(uuid.uuid4())}
        saved = client.post(path, json=original).json()
        assert saved["state"] == "pending"
        assert client.post(path, json=original).json() == saved
        second = client.post(path, json=original | {"client_key": str(uuid.uuid4())}).json()
        assert client.get(questions).json()["data"] == [question]
        assert len(llm.chat_calls) == 1
        assert client.post(f"{questions}/{question['clarification_id']}", json={"option_id": "q1_o2"}).status_code == 200
        final = wait_status(client, rid, {"completed", "failed"})
        assert final["status"] == "completed", final
        assert [row["state"] for row in client.get(path).json()["data"]] == ["consumed", "consumed"]
        assert client.post(path, json=original).json()["state"] == "consumed"
        assert client.post(f"{path}/{saved['input_id']}/cancel").status_code == 409
        assert len(llm.chat_calls) == 2
        after = llm.chat_calls[-1]["messages"]
        assert sum(str(item["content"]).count(text) for item in after if item["role"] == "user") == 2
        assert text not in str(llm.chat_calls[0])
        events = run_events(client, rid)
        receipts = [item["data"] for item in events if item["type"] == "inqtrix.agent.input.consumed"]
        assert [item["input_id"] for item in receipts] == [saved["input_id"], second["input_id"]]
        assert text not in str(receipts)


def test_a_resumed_session_restores_earlier_user_words_before_reactivating_skills(monkeypatch):
    from inqtrix.agents.kernel.algorithm import KernelAgentAlgorithm
    from inqtrix.agents.kernel.segment_ports import KernelActiveSkills
    from tests.agents.test_kernel_walking_skeleton import (
        ScriptedToolLLM, _answer_turn, _ask_turn, make_kernel_client, wait_status,
    )

    seen = []
    original = KernelAgentAlgorithm._reactivate_loaded_skills

    async def record(self, deps, snapshot):
        if snapshot.values:
            seen.append((deps.user_text(), KernelActiveSkills(deps).user_text()))
        return await original(self, deps, snapshot)

    monkeypatch.setattr(KernelAgentAlgorithm, "_reactivate_loaded_skills", record)
    llm = ScriptedToolLLM([_answer_turn(), _ask_turn(), _answer_turn()])
    with make_kernel_client(llm) as client:
        def submit(question):
            result = client.post("/v1/runs", json={
                "session_id": "as_history", "mode": "agent_kernel", "question": question,
            })
            assert result.status_code == 202
            return result.json()["run_id"]

        first = submit("Bitte verwende die Kennung kd_bisher.")
        wait_status(client, first, {"completed"})
        second = submit("Jetzt bitte zusammenfassen.")
        wait_status(client, second, {"waiting_for_input"})
        path = f"/v1/runs/{second}/clarifications"
        question, = client.get(path).json()["data"]
        result = client.post(f"{path}/{question['clarification_id']}", json={"option_id": "q1_o1"})
        assert result.status_code == 200
        assert wait_status(client, second, {"completed", "failed"})["status"] == "completed"
    (writer, (assignment, skill)), = seen
    assert "Jetzt bitte zusammenfassen." in assignment
    for projected in (writer, skill):
        assert projected.count("kd_bisher") == 1
        assert "Hier ist die kompakte Antwort" not in projected
        assert "Welches Format" not in projected


@pytest.mark.asyncio
async def test_a_missing_thread_after_a_consumption_receipt_cannot_start_again():
    import contextlib
    from dataclasses import replace
    from unittest.mock import MagicMock

    from inqtrix.harness.contracts.errors import CheckpointInputUnsafe
    from inqtrix.harness.runtime.segment import run_segment
    from inqtrix.services.agent_input_inbox import AgentInputInbox
    from tests._process_loop import limited

    control = SimpleNamespace(
        read_inputs=AsyncMock(return_value=[replace(_hint(), state="consumed", consumed_at=2)]),
        list_approvals=AsyncMock(return_value=[]), list_clarifications=AsyncMock(return_value=[]),
        list_artifacts=AsyncMock(return_value=([], None)),
    )
    inbox = AgentInputInbox(control, SimpleNamespace(authority_check=AsyncMock()), lambda _: None)
    request = SimpleNamespace(
        context=replace(limited(30)(), inbox=inbox, phases=MagicMock()), config={}, result_calls=frozenset(),
        variant=None, restore=AsyncMock(return_value=None), run_id="run_test", remaining_calls=3,
        first_input=AsyncMock(return_value=[]), before_stream=AsyncMock(), resume_value=AsyncMock(),
        execution_snapshot=dict, presentations={},
    )
    empty = SimpleNamespace(config={}, metadata=None, values={}, tasks=(), next=())
    graph = SimpleNamespace(aget_state=AsyncMock(return_value=empty))
    with pytest.raises(CheckpointInputUnsafe):
        await run_segment(
            request, graphs=SimpleNamespace(graph=lambda *args: graph), checkpointer=None, control=control,
            run_store=SimpleNamespace(achildren=AsyncMock(return_value=[])), probe=lambda: contextlib.nullcontext([]),
        )
    request.first_input.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_revoked_document_or_run_leaves_the_message_unclaimed():
    from dataclasses import replace

    from inqtrix.harness.contracts.errors import AuthorizationRevoked
    from inqtrix.harness.contracts.ports import ArtifactNotFound, InputSource
    from inqtrix.services.agent_input_inbox import AgentInputInbox

    row = replace(_hint(), state="pending", source_refs=(InputSource("art-example", 1),))
    ctx = SimpleNamespace(authority_check=AsyncMock(), artifacts=SimpleNamespace(
        get=AsyncMock(side_effect=ArtifactNotFound("art-example")),
    ))
    control = SimpleNamespace(read_inputs=AsyncMock(return_value=[row]), transition_inputs=AsyncMock())
    inbox = AgentInputInbox(control, ctx, lambda _: None)
    with pytest.raises(AuthorizationRevoked):
        await inbox.claim_next_step()
    ctx.authority_check.side_effect = AuthorizationRevoked("revoked")
    with pytest.raises(AuthorizationRevoked):
        await inbox.claim_next_step()
    ctx.artifacts.get.assert_awaited_once_with("art-example", require_revision=1)
    control.transition_inputs.assert_not_awaited()
    assert inbox.claimed == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("lookup", ["owner", "run"])
async def test_a_missing_owner_lookup_cannot_turn_a_private_inbox_into_an_anonymous_one(lookup):
    from inqtrix.harness.contracts.errors import AuthorizationRevoked
    from inqtrix.harness.events import EventCatalog
    from inqtrix.services.execution_context import SegmentOpener
    from tests.harness.test_execution_context import _Permissions, _Probe, _run_context

    runs = SimpleNamespace(
        aowner_user_id=AsyncMock(side_effect=OSError("lookup failed")),
        aget=AsyncMock(return_value={"kind": "agent", "session_id": "as_test"}),
        aattempt_markers=AsyncMock(return_value=[]),
    )
    if lookup == "run":
        from inqtrix.exceptions import RunNotFound
        from tests.harness.test_execution_context import ACTOR

        runs.aowner_user_id = AsyncMock(return_value=ACTOR.user_id)
        runs.aget = AsyncMock(side_effect=RunNotFound("run_ctx"))
    opener = SegmentOpener(
        control_store=SimpleNamespace(), run_store=runs, permissions=_Permissions(), event_catalog=EventCatalog.build([]),
    )
    context = _run_context(_Probe())
    request = SimpleNamespace(session_id="as_test", knowledge_filters={}, skill_revisions={}, document_id="", work_profile="")
    try:
        with pytest.raises(AuthorizationRevoked):
            await opener.aopen(context, request)
    finally:
        if context.segment.closing.events:
            await context.segment.closing.events.aclose()


@pytest.mark.asyncio
async def test_an_opening_order_cannot_be_forged_released_or_counted_as_a_second_hint():
    from dataclasses import replace

    from inqtrix.harness.contracts.errors import CheckpointInputUnsafe
    from inqtrix.harness.runtime.compaction import run_assignment
    from inqtrix.harness.runtime.middleware.input_inbox import bind_assignment, delivery_ids, input_message
    from inqtrix.services.agent_input_inbox import AgentInputInbox

    order = replace(_hint(), delivery="next_turn", followup_run_id="new")
    prompt = [{"role": "user", "content": "Context and assignment"}]
    bind_assignment(prompt, order)
    assert run_assignment(prompt) == "Context and assignment"
    assert delivery_ids(prompt, [order]) == {order.message_id}
    for messages in ([input_message(order)], [HumanMessage(content="Earlier"), *prompt]):
        with pytest.raises(CheckpointInputUnsafe):
            delivery_ids(messages, [order])
    control = SimpleNamespace(
        read_inputs=AsyncMock(return_value=[order]),
        transition_inputs=AsyncMock(return_value=({order.input_id}, None)),
    )
    ctx = SimpleNamespace(authority_check=AsyncMock(), events=SimpleNamespace(flush=AsyncMock()))
    inbox = AgentInputInbox(control, ctx, lambda _: None)
    await inbox.restore()
    with pytest.raises(CheckpointInputUnsafe):
        await inbox.reconcile(frozenset(), frozenset())
    control.transition_inputs.assert_not_called()
    await inbox.reconcile(frozenset({order.message_id}), frozenset({order.message_id}))
    assert inbox.settled and not inbox.user_words
    control.transition_inputs.assert_awaited_once_with(ctx, "consume", (order.input_id,))
