"""The web search the model calls is generated from its operation and reads as before.

The kernel still books, numbers and counts what the search returns: the tool lists the
delivered sources with their labels, the run counts one search and one use of the web, and
a call the kernel's gates refuse never reaches the provider.
"""

from __future__ import annotations

import pytest

pytest.importorskip("langchain")

from inqtrix.agents.control_memory import MemoryAgentControlStore  # noqa: E402
from inqtrix.agents.kernel.deps import KernelDeps, set_kernel_deps  # noqa: E402
from inqtrix.harness.contracts.results import SourcePolicy  # noqa: E402
from inqtrix.settings import AgentPlatformSettings  # noqa: E402
from tests._catalog import catalog, kernel_tools  # noqa: E402
from tests.test_capabilities import ANON, HOST, _StubSearch  # noqa: E402
from tests._process_loop import run_on_configured_loop


@pytest.fixture()
def web():
    search = _StubSearch()
    registry = catalog(host=HOST, search=search)
    deps = KernelDeps(
        run_id="run_web", session_id="session_web", control=MemoryAgentControlStore(),
        platform=AgentPlatformSettings(), llm=None, model=None, reasoning_effort=None, timeout=1,
        plugin_registry=registry, execution=ANON,
    )
    deps.source_policy = SourcePolicy(web="available", knowledge="disabled")
    set_kernel_deps(deps)
    tool = {tool.name: tool for tool in kernel_tools(registry)}["web_instant"]
    yield deps, tool, search
    set_kernel_deps(None)


def _call(tool, query: str = "Frist der Meldung"):
    return run_on_configured_loop(tool.ainvoke({"type": "tool_call", "id": "call_web", "name": "web_instant", "args": {"query": query}}))


def test_a_search_lists_its_sources_with_their_labels_and_counts_once(web):
    deps, tool, _search = web

    message = _call(tool)

    assert message.status == "success" and message.artifact is None
    assert "Antwort zu Frist der Meldung" in message.content and "Sources:\n- A (https://a.example)" in message.content
    assert "[W1]" in message.content and "[W2]" in message.content
    assert (deps.web_searches, deps.tool_use_counts["web"]) == (1, 1)


def test_a_call_the_kernel_refuses_never_reaches_the_provider(web):
    deps, tool, search = web
    deps.allowed_tool_union = {"search_project_knowledge"}

    message = _call(tool)

    assert "web_instant" in message.content and not hasattr(search, "last_kwargs")
    assert deps.web_searches == 0


def test_a_tool_of_a_plugin_the_start_left_out_stays_and_refuses_as_not_set_up():
    """Without a search provider the web plugin is not built; its tool stays in the
    list, so a stored run that names it resumes, and a call reads as not set up."""
    registry = catalog(host=HOST)
    deps = KernelDeps(
        run_id="run_web", session_id="session_web", control=MemoryAgentControlStore(),
        platform=AgentPlatformSettings(), llm=None, model=None, reasoning_effort=None, timeout=1,
        plugin_registry=registry, execution=ANON,
    )
    deps.source_policy = SourcePolicy(web="available", knowledge="disabled")
    set_kernel_deps(deps)
    try:
        tools = {tool.name: tool for tool in kernel_tools(registry)}
        message = _call(tools["web_instant"])
    finally:
        set_kernel_deps(None)

    assert {"web_instant", "search_project_knowledge"} <= set(tools)
    assert message.content == "Tool unavailable: web.search.instant is not set up on this server. Name the gap in the answer."
