"""Tier caps apply to requests before approval. Published search counts track results."""

from __future__ import annotations

from inqtrix.harness.contracts.context import ExecutionContext

import pytest

from tests._process_loop import run_on_configured_loop, with_runtime


def test_search_requests_count_separately_and_a_failed_request_still_owns_its_slot():
    from langchain_core.messages import AIMessage, ToolMessage
    from inqtrix.harness.runtime.middleware.tool_budget import over_limit_calls

    def turn(*calls):
        return AIMessage(content="", tool_calls=[{"id": key, "name": name, "args": {}} for key, name in calls])

    caps = {"web_instant": 1, "search_project_knowledge": 1}
    first = turn(("read", "read_project_document"), ("web", "web_instant"), ("knowledge", "search_project_knowledge"))
    assert not over_limit_calls([first], caps)
    failed = ToolMessage(content="Search failed.", status="error", tool_call_id="web")
    second = turn(("w2", "web_instant"), ("k2", "search_project_knowledge"))
    assert over_limit_calls([first, failed, second], caps) == {"w2": 1, "k2": 1}
    assert not over_limit_calls([first, failed, second], {})


def _knowledge_world():
    """The real knowledge tools over a stored document, in the schnell tier."""
    pytest.importorskip("langchain")
    from tests.agents.test_kernel_cite_passages import _setup

    service, document, deps, tools = _setup()
    deps.tier = "schnell"
    return service, document, deps, tools


def _invoke(deps, tools, name: str, arguments: dict, call_id: str):
    from tests.agents.test_source_coverage import _call

    return run_on_configured_loop(tools[name].ainvoke(with_runtime(_call(name, arguments, call_id), deps.segment_context())))


def test_reading_a_document_spends_no_search_budget():
    """Two reads and a search publish three source uses but only one search."""
    _service, document, deps, tools = _knowledge_world()
    for call_id in ("call_read_1", "call_read_2"):
        read = _invoke(deps, tools, "read_project_document", {"document_id": document.id}, call_id)
        assert not str(read.content).startswith("Tool blocked"), read.content

    first = _invoke(deps, tools, "search_project_knowledge", {"query": "review step"}, "call_search_1")
    assert not str(first.content).startswith("Tool blocked"), first.content
    assert deps.knowledge_searches == 1
    assert deps.tool_use_counts["knowledge"] == 3


def _blocked_message():
    from langchain_core.messages import ToolMessage

    return ToolMessage(
        name="search_project_knowledge", tool_call_id="call_search_2", content="Tool blocked: limit", status="error",
    )


def test_the_search_count_after_a_resume_equals_the_live_count():
    """A resumed segment recounts from the checkpointed tool messages. The
    recount follows the live rule: one per search that succeeded, nothing for
    a read, a citation or a search that was denied."""
    from types import SimpleNamespace

    from inqtrix.harness.contracts.sources import SOURCE_COVERAGE
    from inqtrix.agents.kernel.algorithm import _checkpointed_knowledge_searches
    from tests.agents.test_kernel_cite_passages import QUOTE, _cite

    _service, document, deps, tools = _knowledge_world()
    read = _invoke(deps, tools, "read_project_document", {"document_id": document.id}, "call_read")
    (window,) = read.artifact[SOURCE_COVERAGE]
    start, end = window["read_ranges"][0]
    messages = [
        read,
        _cite(tools, document.id, window["version"], start, end, [QUOTE]),
        _invoke(deps, tools, "search_project_knowledge", {"query": "review step"}, "call_search_1"),
        _blocked_message(),
    ]
    assert not str(messages[1].content).startswith("Tool")
    assert str(messages[3].content).startswith("Tool blocked")
    snapshot = SimpleNamespace(values={"messages": messages})
    assert _checkpointed_knowledge_searches(snapshot) == deps.knowledge_searches == 1


def test_a_failed_search_is_not_a_success_in_the_published_counter():
    from types import SimpleNamespace
    from inqtrix.agents.kernel.algorithm import _checkpointed_knowledge_searches
    from inqtrix.harness.contracts.errors import OperationError

    import dataclasses

    from tests._catalog import replacing

    _service, _document, deps, tools = _knowledge_world()
    search = deps.plugin_registry.operation("knowledge.search")
    failures = iter([OperationError.domain("knowledge.store_unavailable", "The store did not respond.")])

    async def once_unavailable(payload, call):
        if failure := next(failures, None):
            raise failure
        return await search.handler(payload, call)

    deps.plugin_registry = replacing(deps.plugin_registry, dataclasses.replace(search, handler=once_unavailable))
    # A generated tool calls through the catalog it was bound over: bind the tools anew.
    from tests._catalog import kernel_tools

    tools = {tool.name: tool for tool in kernel_tools(deps.plugin_registry)}
    failed = _invoke(deps, tools, "search_project_knowledge", {"query": "review step"}, "call_search_1")
    assert "knowledge store did not respond" in str(failed.content)
    assert (deps.knowledge_searches, deps.tool_use_counts.get("knowledge", 0)) == (0, 0)

    snapshot = SimpleNamespace(values={"messages": [failed]})
    assert _checkpointed_knowledge_searches(snapshot) == deps.knowledge_searches == 0


def test_a_query_the_embedding_service_did_not_answer_fails_the_search_not_the_run(monkeypatch):
    """The query embedding is a call to the embedding service, made inside the
    search. When that service does not answer, the search fails with its own
    text and the model sees the cause."""
    from inqtrix.providers.embeddings import EmbeddingProviderError

    service, _document, deps, tools = _knowledge_world()
    searched = service.search_reported
    failures = iter([EmbeddingProviderError("Embedding call failed for model 'm': APITimeoutError")])

    async def once_timed_out(**kwargs):
        if failure := next(failures, None):
            raise failure
        return await searched(**kwargs)

    monkeypatch.setattr(service, "search_reported", once_timed_out)
    failed = _invoke(deps, tools, "search_project_knowledge", {"query": "review step"}, "call_search_1")
    assert "embedding service did not respond" in str(failed.content)
    assert "knowledge.embedding_unavailable" in str(failed.content)
    assert (deps.knowledge_searches, deps.tool_use_counts.get("knowledge", 0)) == (0, 0)


def test_a_resumed_run_still_knows_the_search_it_spent(monkeypatch):
    """The second call gets a refusal without a second approval card."""
    pytest.importorskip("langchain")
    from pydantic import BaseModel, Field

    from tests._catalog import answering_plugin, replace_plugin
    from tests.agents.test_kernel_read_tools_policy import (
        RecordingSearch,
        ScriptedToolLLM,
        _pending_tool_approval,
        _text_turn,
        _tool_turn,
        make_client,
        wait_status,
    )

    class _Input(BaseModel):
        query: str
        collection_ids: list[str] = Field(default_factory=list)
        top_k: int = 8

    class _Output(BaseModel):
        query: str
        hits: list[dict] = Field(default_factory=list)

    searched: list[str] = []

    async def _handler(payload: BaseModel, context: ExecutionContext) -> BaseModel:
        del context
        searched.append(payload.query)  # type: ignore[attr-defined]
        # The search echoes its query, as the knowledge capability does.
        return _Output(query=payload.query)  # type: ignore[attr-defined]

    llm = ScriptedToolLLM([
        _tool_turn("call_k1", "search_project_knowledge", {"query": "Frage eins"}),
        _tool_turn("call_k2", "search_project_knowledge", {"query": "Frage zwei"}),
        _text_turn("Antwort."),
    ])
    replace_plugin(monkeypatch, answering_plugin(
        "knowledge", {"knowledge.search": _handler}, models={"knowledge.search": (_Input, _Output)},
    ))
    client = make_client(llm, RecordingSearch())
    with client:
        response = client.post("/v1/runs", json={
            "question": "Was steht in den Unterlagen?", "mode": "agent_kernel",
            "autonomy": "balanced", "agent_overrides": {"tier": "schnell"},
        })
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"waiting_for_approval"})
        approval = _pending_tool_approval(client, run_id)
        decided = client.post(
            f"/v1/runs/{run_id}/approvals/{approval['approval_id']}",
            json={"decision": "approve"},
        )
        assert decided.status_code == 200, decided.text
        final = wait_status(client, run_id, {"completed", "waiting_for_approval", "failed"})
        assert final["status"] == "completed"
    replies = [
        str(message.get("content"))
        for message in llm.chat_calls[-1]["messages"] if message.get("role") == "tool"
    ]
    assert searched == ["Frage eins"]
    assert len(replies) == 2 and replies[1].startswith("Tool blocked:"), replies
    assert "at most 1 request(s) for search_project_knowledge" in replies[1]


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_only_the_first_of_two_parallel_searches_reaches_the_approval_and_handler(decision):
    from dataclasses import replace
    from tests.agents.test_kernel_read_tools_policy import (
        RecordingSearch, ScriptedToolLLM, _pending_tool_approval, _text_turn, _tool_turn, make_client, wait_status,
    )

    first, second = [_tool_turn(key, "web_instant", {"query": key}) for key in ("first", "second")]
    turn = replace(first, tool_calls=first.tool_calls + second.tool_calls)
    llm = ScriptedToolLLM([turn, _text_turn("Fertig.")])
    search = RecordingSearch()
    with make_client(llm, search) as client:
        response = client.post("/v1/runs", json={
            "question": "Was ist neu?", "mode": "agent_kernel", "autonomy": "strict",
            "agent_overrides": {"tier": "schnell"},
        })
        rid = response.json()["run_id"]
        wait_status(client, rid, {"waiting_for_approval"})
        card = _pending_tool_approval(client, rid)
        assert [action["args"]["query"] for action in card["payload"]["actions"]] == ["first"]
        assert search.queries == []
        answer = client.post(f"/v1/runs/{rid}/approvals/{card['approval_id']}", json={"decision": decision})
        assert answer.status_code == 200
        assert wait_status(client, rid, {"completed", "failed", "waiting_for_approval"})["status"] == "completed"
    assert search.queries == (["first"] if decision == "approve" else [])
    replies = [m for m in llm.chat_calls[-1]["messages"] if m.get("role") == "tool"]
    assert sorted(m["tool_call_id"] for m in replies) == ["first", "second"]
    assert next(m["content"] for m in replies if m["tool_call_id"] == "second").startswith("Tool blocked:")


def test_plugin_profiles_and_caps_follow_the_same_tier():
    from tests._catalog import declared_catalog
    from inqtrix.harness.contracts.tiers import TierId

    catalog = declared_catalog()
    expected = [
        ("schnell", None, 0), ("schnell", None, 1), ("standard", "schnell", 3),
        ("standard", "compact", None), ("gruendlich", "deep", None), ("tief", "deep", None),
    ]
    for tier, (knowledge, web, cap) in zip(TierId, expected, strict=True):
        plans = catalog.plans_for(tier)
        with pytest.raises(TypeError):
            plans["knowledge"].operation_caps["knowledge.search"] = 42
        with pytest.raises(TypeError):
            plans["web_research"] = plans["knowledge"]
        assert plans["knowledge"].profile == knowledge
        assert plans["web_research"].profile == web
        assert plans["knowledge"].operation_caps.get("knowledge.search") == cap
        assert plans["web_research"].operation_caps.get("web.search.instant") == cap


def test_compacting_the_model_view_keeps_the_search_request_in_the_checkpoint():
    from langchain_core.messages import AIMessage
    from inqtrix.harness.runtime.compaction import InqtrixCompactionMiddleware
    from inqtrix.harness.runtime.middleware.tool_budget import over_limit_calls
    from tests.harness.runtime.test_compaction import _World, _messages, _request, _run, _summary_turn

    world = _World("test", [_summary_turn("Summary.")])
    request = _request(world, _messages("prior"))
    seen = []
    _run(InqtrixCompactionMiddleware(keep_messages=1), world, request, seen)
    assert world.archives and len(seen[0]) == 2
    latest = AIMessage(content="", tool_calls=[{"id": "next", "name": "search", "args": {}}])
    assert over_limit_calls([*request.state["messages"], latest], {"search": 1}) == {"next": 1}
