"""The knowledge search the model calls is generated from its operation and reads as before.

The kernel still counts the search and the use of the knowledge base, registers the hits as
evidence with their labels and keeps the hit documents as material; the tier's cap on
searches holds for the generated tool.
"""

from __future__ import annotations

import pytest

pytest.importorskip("langchain")

from inqtrix.agents.context_sources import MATERIAL_DEPENDENCIES  # noqa: E402
from inqtrix.agents.control_memory import MemoryAgentControlStore  # noqa: E402
from inqtrix.agents.kernel.deps import KernelDeps, set_kernel_deps  # noqa: E402
from inqtrix.harness.contracts.results import SourcePolicy  # noqa: E402
from inqtrix.settings import AgentPlatformSettings  # noqa: E402
from tests._catalog import catalog, kernel_tools  # noqa: E402
from tests.agents.test_document_analysis import DEADLINE, _body, _document, _service  # noqa: E402
from tests.test_capabilities import ANON, HOST  # noqa: E402
from tests._process_loop import run_on_configured_loop


@pytest.fixture()
def knowledge():
    service = _service()
    document_id = _document(service, _body(5_000, {1_000: DEADLINE}))
    registry = catalog(host=HOST, knowledge=service)
    deps = KernelDeps(
        run_id="run_kb", session_id="session_kb", control=MemoryAgentControlStore(),
        platform=AgentPlatformSettings(), llm=None, model=None, reasoning_effort=None, timeout=1,
        plugin_registry=registry, execution=ANON,
    )
    deps.source_policy = SourcePolicy(web="disabled", knowledge="available")
    set_kernel_deps(deps)
    tool = {tool.name: tool for tool in kernel_tools(registry)}["search_project_knowledge"]
    yield deps, tool, document_id
    set_kernel_deps(None)


def _call(tool, call_id: str = "call_kb"):
    return run_on_configured_loop(tool.ainvoke({
        "type": "tool_call", "id": call_id, "name": "search_project_knowledge",
        "args": {"query": "supplier deadline written notice"},
    }))


def test_a_search_registers_its_hits_with_labels_and_counts_once(knowledge):
    deps, tool, document_id = knowledge

    message = _call(tool)

    assert message.status == "success" and message.content.startswith("Hits from the knowledge base:")
    assert "[K1]" in message.content
    assert message.artifact[MATERIAL_DEPENDENCIES]["knowledge_documents"][0]["document_id"] == document_id
    assert (deps.knowledge_searches, deps.tool_use_counts["knowledge"]) == (1, 1)


def test_the_tiers_cap_on_searches_holds_for_the_generated_tool(knowledge):
    deps, tool, _document_id = knowledge
    deps.tier = "schnell"

    first = _call(tool, "call_kb_1")
    second = _call(tool, "call_kb_2")

    assert first.content.startswith("Hits from the knowledge base:")
    assert second.content.startswith("Tool blocked") and deps.knowledge_searches == 1
