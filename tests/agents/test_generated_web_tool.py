"""The web search the model calls is generated from its operation and reads as before.

The kernel still books, numbers and counts what the search returns: the tool lists the
delivered sources with their labels, the run counts one search and one use of the web, and
a call the kernel's gates refuse never reaches the provider.
"""

from __future__ import annotations

import pytest

pytest.importorskip("langchain")

from inqtrix.agents.control_memory import MemoryAgentControlStore  # noqa: E402
from inqtrix.agents.kernel.deps import KernelDeps  # noqa: E402
from inqtrix.harness.contracts.results import SourcePolicy  # noqa: E402
from inqtrix.settings import AgentPlatformSettings  # noqa: E402
from tests._catalog import catalog, kernel_tools  # noqa: E402
from tests.test_capabilities import ANON, _StubSearch  # noqa: E402
from tests._process_loop import run_on_configured_loop, with_runtime


@pytest.fixture()
def web():
    search = _StubSearch()
    registry = catalog(search=search)
    deps = KernelDeps(
        run_id="run_web", session_id="session_web", control=MemoryAgentControlStore(),
        platform=AgentPlatformSettings(), llm=None, model=None, reasoning_effort=None, timeout=1,
        plugin_registry=registry, execution=ANON,
    )
    deps.source_policy = SourcePolicy(web="available", knowledge="disabled")
    tool = {tool.name: tool for tool in kernel_tools(registry)}["web_instant"]
    yield deps, tool, search


def _call(deps, tool, query: str = "Frist der Meldung"):
    return run_on_configured_loop(tool.ainvoke(with_runtime({"type": "tool_call", "id": "call_web", "name": "web_instant", "args": {"query": query}}, deps.segment_context())))


def test_a_search_lists_its_sources_with_their_labels_and_counts_once(web):
    deps, tool, _search = web

    message = _call(deps, tool)

    assert message.status == "success"
    assert message.artifact == {"evidence_ids": list(deps.evidence_refs)}
    assert len(message.artifact["evidence_ids"]) == 2
    assert "Antwort zu Frist der Meldung" in message.content and "Sources:\n- A (https://a.example)" in message.content
    assert "[W1]" in message.content and "[W2]" in message.content
    assert (deps.web_searches, deps.tool_use_counts["web"]) == (1, 1)


class _RepeatingSearch(_StubSearch):
    """A provider whose three results name one of their two sources twice."""

    def search(self, query, **kwargs):
        from inqtrix.search_result import GroundedSearchResult

        result = super().search(query, **kwargs)
        return GroundedSearchResult(answer=result.answer, sources=[*result.sources, result.sources[0]])


def test_a_search_counts_its_results_and_their_sources_as_the_facts_of_its_result():
    """What a search found are the facts its result carries, the one source of what its finished row counts:
    the results the provider returned, and the distinct sources among them."""
    from inqtrix.harness import dispatch, invocation_for
    from inqtrix.harness.contracts.progress import FactKey

    registry = catalog(search=_RepeatingSearch())
    invocation = invocation_for(registry, "web.search.instant", {"query": "Frist"}, run_id=ANON.run_id, tool_call_id="call_web")

    result = run_on_configured_loop(dispatch(registry, "web.search.instant", {"query": "Frist"}, invocation, ANON))

    assert len(result.output.sources) == 3
    assert dict(result.facts) == {FactKey.RESULTS: 3, FactKey.SOURCES: 2}


def test_search_reports_retrieval_while_the_provider_is_busy():
    import asyncio
    import threading

    from inqtrix.harness import dispatch, invocation_for
    from tests.harness.progress_probe import probe_publisher

    async def exercise():
        publisher, _, sent = probe_publisher()
        loop = asyncio.get_running_loop()
        entered, release = asyncio.Event(), threading.Event()

        class HeldSearch(_StubSearch):
            def search(self, query, **kwargs):
                loop.call_soon_threadsafe(entered.set)
                assert release.wait(5)
                return super().search(query, **kwargs)

        registry = catalog(search=HeldSearch())
        operation = "web.search.instant"
        args = {"query": "Frist"}
        invocation = invocation_for(registry, operation, args, run_id=ANON.run_id, tool_call_id="call_search")
        task = asyncio.create_task(dispatch(registry, operation, args, invocation, ANON, progress=publisher.invocation))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            await publisher.pump()
            (frame,) = sent.frames
            assert (frame.scope, frame.scope_id, frame.operation_id) == ("invocation", invocation.invocation_id, operation)
            assert (frame.stage, frame.final, frame.done, frame.total) == ("retrieve", False, None, None)
        finally:
            release.set()
            await task
        await publisher.pump()
        assert [(frame.stage, frame.final) for frame in sent.frames] == [("retrieve", False), ("retrieve", True)]

    run_on_configured_loop(exercise())


def test_a_call_the_kernel_refuses_never_reaches_the_provider(web):
    deps, tool, search = web
    deps.allowed_tool_union = {"search_project_knowledge"}

    message = _call(deps, tool)

    assert "web_instant" in message.content and not hasattr(search, "last_kwargs")
    assert deps.web_searches == 0


def test_a_tool_of_a_plugin_the_start_left_out_stays_and_refuses_as_not_set_up():
    """Without a search provider the web plugin is not built; its tool stays in the
    list, so a stored run that names it resumes, and a call reads as not set up."""
    registry = catalog()
    deps = KernelDeps(
        run_id="run_web", session_id="session_web", control=MemoryAgentControlStore(),
        platform=AgentPlatformSettings(), llm=None, model=None, reasoning_effort=None, timeout=1,
        plugin_registry=registry, execution=ANON,
    )
    deps.source_policy = SourcePolicy(web="available", knowledge="disabled")
    tools = {tool.name: tool for tool in kernel_tools(registry)}
    message = _call(deps, tools["web_instant"])

    assert {"web_instant", "search_project_knowledge"} <= set(tools)
    assert message.content == "Tool unavailable: web.search.instant is not set up on this server. Name the gap in the answer."
