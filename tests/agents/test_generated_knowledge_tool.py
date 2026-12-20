"""The knowledge search the model calls is generated from its operation and reads as before.

The kernel still counts the search and the use of the knowledge base, registers the hits as
evidence with their labels and keeps the hit documents as material.
"""

from __future__ import annotations

import pytest

pytest.importorskip("langchain")

from inqtrix.harness.contracts.sources import MATERIAL_DEPENDENCIES  # noqa: E402
from inqtrix.agents.control_memory import MemoryAgentControlStore  # noqa: E402
from inqtrix.agents.kernel.deps import KernelDeps  # noqa: E402
from inqtrix.harness.contracts.results import SourcePolicy  # noqa: E402
from inqtrix.settings import AgentPlatformSettings  # noqa: E402
from tests._catalog import catalog, kernel_tools  # noqa: E402
from tests.agents.test_document_analysis import DEADLINE, _body, _document, _service  # noqa: E402
from tests.test_capabilities import ANON  # noqa: E402
from tests._process_loop import run_on_configured_loop, with_runtime


@pytest.fixture()
def knowledge():
    service = _service()
    document_id = _document(service, _body(5_000, {1_000: DEADLINE}))
    registry = catalog(knowledge=service)
    deps = KernelDeps(
        run_id="run_kb", session_id="session_kb", control=MemoryAgentControlStore(),
        platform=AgentPlatformSettings(), llm=None, model=None, reasoning_effort=None, timeout=1,
        plugin_registry=registry, execution=ANON,
    )
    deps.source_policy = SourcePolicy(web="disabled", knowledge="available")
    tool = {tool.name: tool for tool in kernel_tools(registry)}["search_project_knowledge"]
    yield deps, tool, document_id


def _call(deps, tool, call_id: str = "call_kb"):
    return run_on_configured_loop(tool.ainvoke(with_runtime({
        "type": "tool_call", "id": call_id, "name": "search_project_knowledge",
        "args": {"query": "supplier deadline written notice"},
    }, deps.segment_context())))


def test_a_search_registers_its_hits_with_labels_and_counts_once(knowledge):
    deps, tool, document_id = knowledge

    message = _call(deps, tool)

    assert message.status == "success" and message.content.startswith("Hits from the knowledge base:")
    assert "[K1]" in message.content
    assert message.artifact[MATERIAL_DEPENDENCIES]["knowledge_documents"][0]["document_id"] == document_id
    assert (deps.knowledge_searches, deps.tool_use_counts["knowledge"]) == (1, 1)


def test_a_search_counts_its_hits_and_their_documents_as_the_facts_of_its_result(knowledge):
    """What a search found are the facts its result carries, the one source of what its finished row counts:
    the hits it returned, and the distinct documents they come from."""
    from inqtrix.harness import dispatch, invocation_for
    from inqtrix.harness.contracts.progress import FactKey

    deps, _tool, _document_id = knowledge
    registry = deps.plugin_registry
    payload = {"query": "supplier deadline written notice"}
    invocation = invocation_for(registry, "knowledge.search", payload, run_id=ANON.run_id, tool_call_id="call_kb")

    result = run_on_configured_loop(dispatch(registry, "knowledge.search", payload, invocation, ANON))

    hits = result.output.hits
    assert len(hits) > 1 and len({hit.document_id for hit in hits}) == 1
    assert dict(result.facts) == {FactKey.RESULTS: len(hits), FactKey.SOURCES: 1}


@pytest.mark.asyncio
async def test_the_search_limit_answers_a_second_request_before_dispatch(knowledge):
    from types import SimpleNamespace
    from langchain_core.messages import AIMessage
    from inqtrix.harness.runtime.middleware.tool_budget import KernelToolBudgetMiddleware
    from inqtrix.harness.contracts.segments import SegmentLimits
    from inqtrix.harness.contracts.tiers import TierId

    deps, tool, _document_id = knowledge
    operation = deps.plugin_registry.operation_for_tool(tool.name).operation_id
    plan = deps.plugin_registry.plans_for(TierId.SCHNELL)["knowledge"]
    limits = SegmentLimits(tool_call_limit=30, max_concurrency=4, tool_caps={tool.name: plan.operation_caps[operation]})
    runtime = SimpleNamespace(context=SimpleNamespace(limits=limits))
    calls = [{"id": key, "name": tool.name, "args": {"query": "test"}} for key in ("first", "second")]
    result = await KernelToolBudgetMiddleware().aafter_model(
        {"messages": [AIMessage(content="", tool_calls=calls)]}, runtime,
    )
    reply, = result["messages"]
    assert reply.tool_call_id == "second" and reply.status == "error"
    assert reply.content.startswith("Tool blocked:")
