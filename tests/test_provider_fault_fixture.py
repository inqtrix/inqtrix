"""The opt-in live fixture cannot affect unmarked or unrelated requests."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openai import InternalServerError, RateLimitError

from inqtrix.harness.contracts.errors import AgentToolArgumentsError
from inqtrix.observability.context import bind_purpose
from tests._catalog import declared_tool_names
from tests._process_loop import run_on_configured_loop, within_graph
from tests.providers._stream_contract import assemble

spec = importlib.util.spec_from_file_location(
    "provider_fault_fixture", Path(__file__).parent / "verification/fixtures/provider-faults.py"
)
fixture_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture_module)


def _in_segment(question, call):
    """Await *call* where the fixture meets it: in the graph of a kernel segment whose run asks *question*."""
    segment = SimpleNamespace(product=SimpleNamespace(question=question))
    return run_on_configured_loop(within_graph(segment, call))


def test_unmarked_requests_and_other_purposes_pass_through_verbatim():
    fixture = fixture_module.ProviderFaults("inqv-fixture-isolation")
    original = AsyncMock(return_value=object())
    kwargs = {"model": "fixture", "messages": [{"role": "user", "content": "ordinary question"}]}
    with bind_purpose("agent_kernel"):
        assert _in_segment("ordinary question", lambda: fixture.adispatch(original, kwargs)) is original.return_value
    original.assert_awaited_once_with(**kwargs)
    assert fixture.counts == {}
    question = "inqv-fixture-isolation MARKE2 diagnostic"
    kwargs["messages"][0]["content"] = question
    with bind_purpose("session_title"):
        assert _in_segment(question, lambda: fixture.adispatch(original, kwargs)) is original.return_value
    assert fixture.counts == {}


def test_marker_in_old_history_cannot_select_a_different_current_case():
    fixture = fixture_module.ProviderFaults("inqv-fixture-history")
    original = AsyncMock()
    question = "inqv-fixture-history MARKE5 diagnostic"
    kwargs = {"model": "fixture", "messages": [{"role": "user", "content": (
        "Earlier: inqv-fixture-history MARKE2 diagnostic. Current: " + question
    )}]}
    with bind_purpose("agent_kernel"):
        with pytest.raises(InternalServerError):
            _in_segment(question, lambda: fixture.adispatch(original, kwargs))
        with pytest.raises(RateLimitError):
            _in_segment(question, lambda: fixture.adispatch(original, kwargs))
        response = _in_segment(question, lambda: fixture.adispatch(original, kwargs))
    assert "erfolgreich fortgesetzt" in response.choices[0].message.content
    assert fixture.counts == {"transport": 3}
    original.assert_not_awaited()


@pytest.mark.parametrize("marker, reads, fact", [
    ("MARKE11", 2, "MARKEZIEL=83"),
    ("MARKE12", 3, "MARKEKATALOG=47"),
])
def test_archive_fixture_reveals_the_answer_only_after_real_continuation_reads(marker, reads, fact):
    from inqtrix.agents.control_memory import MemoryAgentControlStore
    from inqtrix.agents.kernel.deps import KernelDeps
    from inqtrix.settings import AgentPlatformSettings
    from tests._catalog import bound_kernel_tools, kernel_segment

    fixture = fixture_module.ProviderFaults("inqv-fixture-archive")
    question = f"inqv-fixture-archive {marker} Read the prepared source."
    deps = KernelDeps(
        run_id="run_fixture_archive", question=question, control=MemoryAgentControlStore(),
        platform=AgentPlatformSettings(), llm=None, model=None, reasoning_effort=None, timeout=1,
        tool_names=declared_tool_names(),
    )
    kernel_segment(deps)
    generated = next(tool for tool in bound_kernel_tools(deps) if tool.name == "read_canvas")
    original = AsyncMock(return_value="real answer")
    kwargs = {"model": "fixture", "messages": [{"role": "user", "content": question}]}

    async def model_and_tool_turns():
        # The model call runs on the loop like the adapter's, the read like the kernel's tool node.
        for index in range(reads):
            assert fact not in json.dumps(kwargs["messages"])
            response = await fixture.adispatch(original, kwargs)
            call = response.choices[0].message.tool_calls[0]
            assert call.function.name == "read_canvas"
            arguments = json.loads(call.function.arguments)
            if marker == "MARKE11" and index == 1:
                assert arguments["offset"] > 60_000
                assert len(arguments["content_hash"]) == 64
            result = (await generated.ainvoke({
                "type": "tool_call", "name": "read_canvas", "id": "call_fixture_read", "args": arguments,
            })).content
            assert not result.startswith("Tool error")
            kwargs["messages"].append({"role": "tool", "content": result})
        assert fact in json.dumps(kwargs["messages"])
        assert await fixture.adispatch(original, kwargs) == "real answer"

    with bind_purpose("agent_kernel"):
        run_on_configured_loop(within_graph(deps.segment_context(), model_and_tool_turns))
    original.assert_awaited_once_with(**kwargs)


def test_the_fixture_reaches_the_sdk_client_of_the_azure_adapter(monkeypatch):
    """The adapters build their SDK client per event loop. The hook on a
    ``provider._client`` found no client there, and the recovery profile
    injected no fault into an Azure run."""
    import inqtrix.providers as providers
    from openai import PermissionDeniedError

    from inqtrix.providers.azure import AzureOpenAILLM

    adapter = AzureOpenAILLM(
        base_url="http://127.0.0.1:9/openai/v1/", api_key="fixture-key", default_model="fixture"
    )
    monkeypatch.setattr(providers, "_make_azure_openai", lambda *a, **kw: adapter)
    monkeypatch.setattr(providers, "_build_search_provider", Mock())
    fixture = fixture_module.ProviderFaults("inqv-fixture-azure")
    fixture.install()
    provider = providers._make_azure_openai(None, None, profile=None)
    question = "inqv-fixture-azure MARKE6 diagnostic"

    async def marked_call():
        with bind_purpose("agent_kernel"):
            return await provider._async_client().chat.completions.create(
                model="fixture", messages=[{"role": "user", "content": question}]
            )

    with pytest.raises(PermissionDeniedError):
        _in_segment(question, marked_call)
    assert fixture.counts == {"access_denied": 1}


@pytest.mark.usefixtures("standalone_provider_calls")
@pytest.mark.parametrize("stream", [False, True])
def test_the_fixture_reaches_the_responses_api_of_the_azure_adapter(monkeypatch, stream):
    """Every OpenAI card runs on the Responses API: a fixture on Chat Completions
    alone injected no fault into such a run, and its own answers must read like
    a Responses reply."""
    import inqtrix.providers as providers
    from inqtrix.providers import base as provider_base
    from inqtrix.providers.azure import AzureOpenAIAPIError, AzureOpenAILLM

    monkeypatch.setattr(provider_base, "_retry_delay_seconds", lambda *_args, **_kwargs: 0.0)
    adapter = AzureOpenAILLM(
        base_url="http://127.0.0.1:9/openai/v1/", api_key="fixture-key", default_model="gpt-5.4-mini"
    )
    monkeypatch.setattr(providers, "_make_azure_openai", lambda *a, **kw: adapter)
    monkeypatch.setattr(providers, "_build_search_provider", Mock())
    fixture = fixture_module.ProviderFaults("inqv-fixture-responses")
    fixture.install()
    provider = providers._make_azure_openai(None, None, profile=None)

    def turn(question):
        async def call():
            with bind_purpose("agent_kernel"):
                messages = [{"role": "user", "content": question}]
                if stream:
                    return await assemble(provider.astream_chat(messages, model="gpt-5.4-mini"))
                return await provider.achat(messages, model="gpt-5.4-mini")

        return _in_segment(question, call)

    with pytest.raises(AzureOpenAIAPIError) as denied:
        turn("inqv-fixture-responses MARKE6 diagnostic")
    assert denied.value.status_code == 403
    seeded = turn("inqv-fixture-responses MARKE0 diagnostic")
    assert [call.name for call in seeded.tool_calls] == ["write_canvas"]
    assert fixture.counts == {"access_denied": 1, "seed": 1}
    if stream:
        call, = seeded.tool_calls
        assert call.call_id == "fixture_seed"
        assert call.arguments["title"] == "Verification source"
        assert (seeded.input_tokens, seeded.output_tokens) == (31, 7)
        assert turn("inqv-fixture-responses MARKE0 diagnostic").text == "Das Quelldokument ist vorbereitet."
        with pytest.raises(AgentToolArgumentsError) as malformed:
            turn("inqv-fixture-responses MARKE3 diagnostic")
        assert malformed.value.raw_tool_calls[0]["function"]["arguments"] == '{"todos": ['


def test_synthetic_bulk_search_is_limited_to_its_current_verification_assignment(monkeypatch):
    import inqtrix.providers as providers
    from inqtrix.search_result import GroundedSearchResult

    fixture = fixture_module.ProviderFaults("inqv-fixture-bulk-search")
    live = GroundedSearchResult(answer="Ordinary provider response")
    search = SimpleNamespace(search=Mock(return_value=live))
    monkeypatch.setattr(providers, "_build_search_provider", lambda *a, **kw: search)
    monkeypatch.setattr(providers, "_make_azure_openai", Mock())
    fixture.install()
    instrumented = providers._build_search_provider(None, None)

    async def searched(query):
        return instrumented.search(query)

    captured = _in_segment("inqv-fixture-bulk-search MARKE15 Diagnose", lambda: searched("Synthetic source"))
    assert len(captured.answer) > 60_000 and captured.answer.endswith("Abschließender Prüfwert: 93.\n")
    for question in ("Ordinary task", "inqv-other-run MARKE15 Diagnose", "inqv-fixture-bulk-search MARKE14 Follow up"):
        assert _in_segment(question, lambda: searched("Ordinary query")) is live
