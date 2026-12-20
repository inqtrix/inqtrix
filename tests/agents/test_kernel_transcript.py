"""Execution originals and source receipts survive cleanup and compaction."""

from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("langchain")

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from inqtrix.harness.contracts.segments import CheckpointView
from inqtrix.harness.contracts.sources import SOURCE_RECEIPT
from inqtrix.agents.control_memory import MemoryAgentControlStore
from inqtrix.agents.kernel.deps import KernelDeps
from inqtrix.agents.kernel.transcript_archive import archive_checkpoint
from inqtrix.harness.contracts.errors import AgentContextArchiveError, AuthorizationRevoked, OperationError
from inqtrix.settings import AgentPlatformSettings
from tests._catalog import declared_trusted_tools
from tests._segments import SegmentsHost
from tests._process_loop import run_on_configured_loop

HOST = SegmentsHost()


def dependencies():
    return KernelDeps(run_id="transcript_run", control=MemoryAgentControlStore(),
        platform=AgentPlatformSettings(), llm=None, model=None, reasoning_effort=None, timeout=10,
        trusted_tools=declared_trusted_tools(),
        execution=HOST.open(principal=None, run_id="transcript_run"))


def snapshot(messages):
    """The thread's checkpoint as the kernel reads it: the contract's plain view."""
    return CheckpointView(values={"messages": messages, "todos": [{"content": "Keep task", "status": "pending"}],
                                  },
                          checkpoint_id="checkpoint-version")


def test_checkpoint_keeps_structured_calls_invalid_arguments_and_exact_tool_body():
    deps = dependencies()
    messages = [HumanMessage(content="Bitte beachte ä🙂e\u0301."),
        AIMessage(content="", tool_calls=[{"id": "valid", "name": "search_context", "args": {"query": "Budget"}}],
                  invalid_tool_calls=[{"id": "invalid", "name": "read_context", "args": "{", "error": "Incomplete arguments"}]),
        ToolMessage(content=" \r\nExact result\t ", tool_call_id="valid", name="search_context",
                    artifact={SOURCE_RECEIPT: {"owner_origin_run_ids": ["earlier"]}})]
    from types import SimpleNamespace
    from inqtrix.harness.contracts.budget import BudgetMeter, BudgetLimits, BudgetView, RootBudget

    account = RootBudget(tier="test", limits=BudgetLimits()).account(deps.run_id)
    account = account.model_copy(update={"committed": {BudgetMeter.INPUT_TOKENS: 17}, "held": {BudgetMeter.INPUT_TOKENS: 2}})
    deps.budget_report = SimpleNamespace(latest=BudgetView.from_account(account, now=0))
    state = snapshot(messages)
    source_id = run_on_configured_loop(archive_checkpoint(deps, state))
    window = asyncio.run(deps.control.read_context_archive(deps.run_id, source_id, include_private=True))
    body = json.loads(window.text)
    assert body["messages"] == [message.model_dump(mode="json") for message in messages]
    assert body["coverage"] == "checkpoint_messages"
    assert body["todos"] == [{"content": "Keep task", "status": "pending"}]
    assert body["usage"] == {"prompt_tokens": 15, "completion_tokens": 0}
    record, _ = asyncio.run(deps.control.get_artifact(deps.run_id, source_id, include_private=True))
    assert record.payload["kernel_transcript"]["owner_origin_run_ids"] == ["earlier"]
    assert run_on_configured_loop(archive_checkpoint(deps, state)) == source_id
    assert len(deps.control._artifacts) == 1


@pytest.mark.parametrize("failure", ["store", "state"])
def test_failed_transcript_capture_is_loud_and_preserves_checkpoint(failure, caplog):
    deps = dependencies()
    state = snapshot([HumanMessage(content="Original"), AIMessage(content="Answer")])
    before = list(state.values["messages"])
    async def broken_state():
        raise ConnectionError("Checkpoint unavailable")
    async def broken_store(**kwargs):
        raise ConnectionError("Archive unavailable")
    if failure == "store":
        deps.control.put_context_archive = broken_store
    else:
        state_reader = broken_state
    state_reader = state if failure == "store" else state_reader
    with pytest.raises(AgentContextArchiveError, match="checkpoint was retained"):
        run_on_configured_loop(archive_checkpoint(deps, state_reader))
    assert run_on_configured_loop(archive_checkpoint(deps, state_reader, required=False)) == ""
    assert "checkpoint was retained" in caplog.text
    assert state.values["messages"] == before


@pytest.mark.parametrize("location", ["tool_message", "compacted_state", "canvas_message"])
def test_source_authority_is_restored_and_checked_after_resume(location):
    deps = dependencies()
    receipt = {"owner_origin_run_ids": ["old_run"]}
    state = snapshot([])
    if location == "compacted_state":
        state.values[SOURCE_RECEIPT] = receipt
    else:
        state.values["messages"] = [ToolMessage(content="Historical data", tool_call_id="read",
            name="read_canvas" if location == "canvas_message" else "read_context",
            artifact={SOURCE_RECEIPT: receipt})]
    deps.hydrate_source_receipts(state)
    class SourceService:
        revoked = False
        calls = 0
        async def validate_receipt(self, context, actual):
            self.calls += 1
            assert actual["owner_origin_run_ids"] == ["old_run"]
            if self.revoked:
                raise OperationError.domain("context.not_found", "Source unavailable")
    service = SourceService()
    deps.source_service = service
    deps.check_abort()
    service.revoked = True
    with pytest.raises(AuthorizationRevoked):
        deps.check_abort()
    assert service.calls == 2


def test_terminal_archive_failure_leaves_real_kernel_checkpoint(monkeypatch):
    from tests.agents.test_kernel_walking_skeleton import ScriptedToolLLM, _answer_turn, wait_status

    from tests.agents.test_kernel_read_tools_policy import make_client

    client = make_client(ScriptedToolLLM([_answer_turn()]), None)
    async def broken_store(**kwargs):
        raise ConnectionError("Archive unavailable")
    with client:
        monkeypatch.setattr(client.container.agent_control_service.store, "put_context_archive", broken_store)
        run_id = client.post("/v1/runs", json={"question": "Prüfe die Daten.", "mode": "agent_kernel"}).json()["run_id"]
        wait_status(client, run_id, {"failed"})
        handle = client.container.agent_checkpointer
        assert handle.saver().get_tuple({"configurable": {"thread_id": run_id}}) is not None
        artifacts = client.get(f"/v1/runs/{run_id}/artifacts").json()["data"]
        assert not any(item["kind"] == "answer" for item in artifacts)


@pytest.mark.parametrize(("exit_setup", "status"), [
    pytest.param("_model_boundary_cancel", "cancelled", id="cancel-archived-by-the-body"),
    pytest.param("_graph_error", "failed", id="failure-archived-by-the-body"),
    pytest.param("_revision_error", "failed", id="failure-the-body-archived-nothing-for"),
])
def test_an_ended_run_keeps_its_transcript_and_loses_its_checkpoint(monkeypatch, exit_setup, status):
    """A cancelled or failed run ends its thread like a completed one: after the
    terminal write the transcript is archived, where the body archived none, and
    the checkpoint goes."""
    from inqtrix import aio
    from inqtrix.services.run_service import drain_segment_rest
    from tests.agents import test_kernel_outcome_record as exits

    client, start = getattr(exits, exit_setup)(monkeypatch)
    with client:
        run_id = start()
        aio.call_from_thread(drain_segment_rest())
        ended = client.get(f"/v1/runs/{run_id}").json()["status"]
        archives = asyncio.run(
            client.container.agent_control_service.store.list_context_archive_sources(
                run_id, include_private=True,
            )
        )
        checkpoint = client.container.agent_checkpointer.saver().get_tuple(
            {"configurable": {"thread_id": run_id}}
        )
    assert (ended, len(archives), checkpoint) == (status, 1, None)


def test_native_run_delete_keeps_anchor_on_cache_failure_and_purges_on_retry(monkeypatch):
    from tests.agents.test_kernel_walking_skeleton import ScriptedToolLLM, _answer_turn, wait_status
    from tests.agents.test_kernel_read_tools_policy import make_client

    client = make_client(ScriptedToolLLM([_answer_turn()]), None)
    async def broken_archive(**kwargs):
        raise ConnectionError("Archive unavailable")
    with client:
        monkeypatch.setattr(client.container.agent_control_service.store, "put_context_archive", broken_archive)
        run_id = client.post("/v1/runs", json={"question": "Prüfe die Daten.", "mode": "agent_kernel"}).json()["run_id"]
        wait_status(client, run_id, {"failed"})
        handle = client.container.agent_checkpointer
        original = handle.delete_thread_strict
        def unavailable(_run_id):
            raise ConnectionError("Checkpoint store unavailable")
        monkeypatch.setattr(handle, "delete_thread_strict", unavailable)
        response = client.delete(f"/v1/runs/{run_id}")
        assert response.status_code == 503 and response.json()["error"]["type"] == "run_cleanup_failed"
        assert client.get(f"/v1/runs/{run_id}").status_code == 200
        assert handle.saver().get_tuple({"configurable": {"thread_id": run_id}}) is not None
        monkeypatch.setattr(handle, "delete_thread_strict", original)
        assert client.delete(f"/v1/runs/{run_id}").status_code == 204
        assert client.get(f"/v1/runs/{run_id}").status_code == 404
        assert handle.saver().get_tuple({"configurable": {"thread_id": run_id}}) is None


def test_transcript_descriptor_names_materials_from_producing_tools_only():
    """Documents a run transferred become named dependencies; relayed text never does.

    The same holds for a source receipt: only the message of a tool whose manifest trusts
    it for receipts names the runs a later reader must still be allowed to read.
    """
    from inqtrix.harness.contracts.sources import MATERIAL_DEPENDENCIES

    knowledge = {MATERIAL_DEPENDENCIES: {"knowledge_documents": [{"document_id": "kd1", "collection_id": "coll"}]}}
    editor = {MATERIAL_DEPENDENCIES: {"editor_documents": [{"document_id": "ed1", "comment_ids": ["c2", "c1"]}]}}
    relayed = {
        MATERIAL_DEPENDENCIES: {"knowledge_documents": [{"document_id": "kd_relayed", "collection_id": "coll"}]},
        SOURCE_RECEIPT: {"owner_origin_run_ids": ["run_relayed"]},
    }
    context = {SOURCE_RECEIPT: {"owner_origin_run_ids": ["run_read"]}}
    messages = [
        HumanMessage(content="Frage"),
        AIMessage(content="", tool_calls=[
            {"id": "k", "name": "read_project_document", "args": {}},
            {"id": "e", "name": "read_editor_document", "args": {}},
            {"id": "w", "name": "web_instant", "args": {}},
            {"id": "c", "name": "read_context", "args": {}},
        ]),
        ToolMessage(content="window", tool_call_id="k", name="read_project_document", artifact=knowledge),
        ToolMessage(content="editor window", tool_call_id="e", name="read_editor_document", artifact=editor),
        ToolMessage(content="web answer", tool_call_id="w", name="web_instant", artifact=relayed),
        ToolMessage(content="earlier run", tool_call_id="c", name="read_context", artifact=context),
    ]
    deps = dependencies()
    source_id = run_on_configured_loop(archive_checkpoint(deps, snapshot(messages)))
    record, _ = asyncio.run(deps.control.get_artifact(deps.run_id, source_id, include_private=True))
    descriptor = record.payload["kernel_transcript"]
    # The transcript names the checkpoint it was taken from.
    assert descriptor["checkpoint_id"] == "checkpoint-version"
    assert descriptor["materials"] == {
        "knowledge_documents": [{"document_id": "kd1", "collection_id": "coll"}],
        "editor_documents": [{"document_id": "ed1", "comment_ids": ["c1", "c2"]}],
    }
    assert "coll" in descriptor["collection_ids"]
    assert descriptor["owner_origin_run_ids"] == ["run_read"]
    # Reading documents does not lock the transcript; only raw file or
    # image inputs do.
    assert descriptor["restricted_inputs"] is False
    locked = dependencies()
    locked.context_has_external_inputs = True
    locked_id = run_on_configured_loop(archive_checkpoint(locked, snapshot(messages)))
    locked_record, _ = asyncio.run(locked.control.get_artifact(locked.run_id, locked_id, include_private=True))
    assert locked_record.payload["kernel_transcript"]["restricted_inputs"] is True


def test_transcript_descriptor_binds_rule_revisions_like_skills():
    """A later run of the conversation may read this transcript, and the
    transcript holds the full text of every rule the run worked under —
    its own and any it read from an earlier transcript. Both are bound
    by revision, exactly like skills."""
    deps = dependencies()
    deps.report_rules = (
        {"template_id": "pt_own", "label": "briefing", "revision": 2},
    )
    messages = [
        HumanMessage(content="Frage"),
        AIMessage(content="", tool_calls=[{"id": "r", "name": "read_context", "args": {}}]),
        ToolMessage(content="Earlier transcript", tool_call_id="r", name="read_context",
                    artifact={SOURCE_RECEIPT: {"rule_revisions": {"pt_earlier": 5}}}),
    ]
    source_id = run_on_configured_loop(archive_checkpoint(deps, snapshot(messages)))
    record, _ = asyncio.run(deps.control.get_artifact(deps.run_id, source_id, include_private=True))
    assert record.payload["kernel_transcript"]["rule_revisions"] == {"pt_own": 2, "pt_earlier": 5}
    # Control: a run without rules writes the descriptor it always wrote.
    plain = dependencies()
    plain_id = run_on_configured_loop(archive_checkpoint(plain, snapshot([HumanMessage(content="Frage")])))
    plain_record, _ = asyncio.run(plain.control.get_artifact(plain.run_id, plain_id, include_private=True))
    assert "rule_revisions" not in plain_record.payload["kernel_transcript"]


def test_a_kernel_run_binds_its_attached_rule_in_its_transcript():
    """End to end: the parts the router resolved reach the kernel's
    dependencies and from there the archived transcript; the source
    service that later authorizes it can see the template catalog."""
    from tests.agents.test_kernel_walking_skeleton import ScriptedToolLLM, _answer_turn, wait_status
    from tests.agents.test_kernel_read_tools_policy import make_client

    client = make_client(ScriptedToolLLM([_answer_turn()]), None)
    with client:
        container = client.container
        assert container.agent_source_service.prompt_templates is container.prompt_template_service
        record = asyncio.run(container.prompt_template_service.create(
            {"title": "Briefing", "label": "briefing", "category": "instruction",
             "content_markdown": "Gliedere klar.", "visibility": {"agent": True}},
            tenant_id="default", owner_user_id=None,
        ))
        response = client.post("/v1/runs", json={
            "question": "Pruefe die Daten.", "mode": "agent_kernel", "report_rule_ids": [record.id],
        })
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})
        descriptors = [
            artifact.payload["kernel_transcript"]
            for artifact in container.agent_control_service.store._artifacts.values()
            if artifact.run_id == run_id and "kernel_transcript" in artifact.payload
        ]
        assert descriptors, "the run archived no transcript"
        assert all(item["rule_revisions"] == {record.id: 1} for item in descriptors)


def test_a_checkpoint_reads_as_its_plain_view():
    """The kernel reads its thread's checkpoint as plain data: the values, the committed steps, the
    nodes still to run, the interrupts it is parked at and the checkpoint's id."""
    from types import SimpleNamespace

    from inqtrix.harness.runtime.interrupts import parked_interrupt
    from inqtrix.harness.runtime.transcript import checkpoint_view

    framework = SimpleNamespace(
        values={"messages": ["the turn"]},
        metadata={"step": 4},
        next=("tools",),
        tasks=(SimpleNamespace(interrupts=(SimpleNamespace(id="interrupt_1", value={"kind": "children"}),)),),
        config={"configurable": {"checkpoint_id": "checkpoint_1"}},
    )

    assert checkpoint_view(framework) == CheckpointView(
        values={"messages": ["the turn"]},
        step=5,
        pending=("tools",),
        interrupts=(parked_interrupt("interrupt_1", {"kind": "children"}),),
        checkpoint_id="checkpoint_1",
    )
    # The interrupt reads its kind when asked.
    assert checkpoint_view(framework).interrupts[0].kind == "children"
    # A thread nothing ran on: no values, no step, nothing pending, nothing spent.
    empty = SimpleNamespace(values={}, metadata={}, next=(), tasks=(), config={})
    assert checkpoint_view(empty) == CheckpointView(values={})


def test_an_interrupt_of_unknown_form_fails_where_it_is_read():
    """A changed interrupt form of the framework fails loudly where the product reads the interrupt,
    not where the runtime hands it over, so the run still ends on its own path."""
    from types import SimpleNamespace

    from inqtrix.harness.runtime.transcript import checkpoint_view

    parked = SimpleNamespace(interrupts=(SimpleNamespace(id="interrupt_1", value="a changed form"),))
    view = checkpoint_view(SimpleNamespace(values={}, metadata={}, next=(), tasks=(parked,), config={}))

    assert view.interrupts[0].interrupt_id == "interrupt_1"
    with pytest.raises(ValueError, match="Unknown kernel interrupt payload"):
        view.interrupts[0].kind


def test_transcript_recovery_uses_the_messages_even_with_invalid_legacy_totals():
    from types import SimpleNamespace
    from inqtrix.harness.runtime.transcript import checkpoint_view

    messages = [HumanMessage(content="Behalte diese Eingabe.")]
    view = checkpoint_view(SimpleNamespace(values={"messages": messages, "kernel_usage": {"prompt_tokens": -1}}))
    assert view.values["messages"] == messages
    assert not hasattr(view, "usage")
