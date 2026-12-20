"""A whole research or knowledge run replays offline and sends the same model input.

The cassettes hold complete runs against the provider stand-in, answering from the
small invented corpus in ``stand_in_corpus/`` and with synthetic search results, so
no real hit and no recorded answer reaches this repository. Recording is an explicit
maintainer step and costs nothing, because nothing leaves the machine:

    INQTRIX_MOCK_CORPUS=tests/replay/engine/stand_in_corpus \\
      INQTRIX_MOCK_LATENCY_SCALE=0 INQTRIX_MOCK_SEARCH_RESULTS=2 INQTRIX_MOCK_EMBEDDING_DIM=8 \\
      uv run uvicorn mock_providers:app --app-dir tests/load/mock-providers --port 9300
    INQTRIX_RECORD_MODE=once uv run pytest tests/replay/engine/test_replay_determinism.py

Delete a cassette first to record it anew.
"""

from __future__ import annotations

import asyncio
import pathlib
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlsplit

import pytest
import vcr
from vcr.cassette import Cassette

from inqtrix.agent import ResearchAgent
from inqtrix.core.context import RunContext, RuntimeContext
from inqtrix.harness.contracts.results import RunResult, RunRequest
from inqtrix.graph import run_test
from inqtrix.knowledge import algorithm as knowledge_algorithm
from inqtrix.knowledge.algorithm import KnowledgeAlgorithm
from inqtrix.knowledge.stores.memory import MemoryKnowledgeStore
from inqtrix.knowledge.stores.ports import KnowledgeProviderContext
from inqtrix.providers.azure import AzureOpenAILLM
from inqtrix.providers.base import (
    ProviderContext,
    with_untrusted_content_rule_provider,
)
from inqtrix.providers.perplexity import PerplexitySearch
from inqtrix.research.web_research import WebResearchAlgorithm
from inqtrix.result import ResearchResult
from inqtrix.services.knowledge_service import KnowledgeService
from inqtrix.settings import AgentSettings, Settings
from inqtrix.strategies import create_default_strategies
from tests.contract._app import StubSearch
from tests.replay.engine.body_matcher import same_normalized_body
from tests.replay.engine.exports import assert_matches_golden, masked_bytes
from tests.test_knowledge_engine import StubEmbeddings

pytestmark = [pytest.mark.replay, pytest.mark.usefixtures("standalone_provider_calls")]

_STAND_IN = "http://127.0.0.1:9300"
_TODAY = "15. March 2031"
_RESEARCH_QUESTION = "Wie arbeitet das Modellgerät, und welche Kennzahl gilt als gut?"
_KNOWLEDGE_QUESTION = "Wie arbeitet das Modellgerät?"
_DOCUMENT = (
    "Das Modellgerät arbeitet in zwei Stufen. Die Kennzahl des Modellgeräts wird "
    "über ein Jahr gemessen. Eine Kennzahl über drei gilt als gut."
)
_CASSETTES = pathlib.Path(__file__).resolve().parents[2] / "fixtures" / "cassettes" / "engine"


@pytest.fixture(autouse=True)
def fixed_date(monkeypatch: pytest.MonkeyPatch) -> None:
    """The prompts carry the date, and a cassette must not expire with the day."""
    monkeypatch.setattr("inqtrix.state.today", lambda time_zone="": _TODAY)


@contextmanager
def _replay(name: str, vcr_config: dict) -> Iterator[Any]:
    recorder = vcr.VCR(cassette_library_dir=str(_CASSETTES), **vcr_config)
    recorder.register_matcher("normalized_body", same_normalized_body)
    with recorder.use_cassette(f"{name}.yaml") as cassette:
        yield cassette


@contextmanager
def _complete_replay(name: str, vcr_config: dict) -> Iterator[None]:
    with _replay(name, vcr_config) as cassette:
        yield
    # A model call the engine stopped making is a change of its input as well.
    if vcr_config["record_mode"] == "none":
        assert cassette.all_played, f"{name}: {len(cassette) - cassette.play_count} calls unused"


def _providers(search: Any) -> ProviderContext:
    """With the rule production adds to what every model call receives."""
    llm = AzureOpenAILLM(
        azure_endpoint=f"{_STAND_IN}/azure",
        api_key="stand-in",
        default_model="gpt-5.4",
    )
    return ProviderContext(
        llm=with_untrusted_content_rule_provider(llm), search=search
    )


def _research_export() -> dict[str, Any]:
    """One research run; everything but the wall clock and the logs of it."""
    settings = AgentSettings(testing_mode=True)
    providers = _providers(
        PerplexitySearch("stand-in", base_url=f"{_STAND_IN}/perplexity")
    )
    result = run_test(
        _RESEARCH_QUESTION,
        providers=providers,
        strategies=create_default_strategies(settings, llm=providers.llm),
        settings=settings,
    )
    return {
        key: value
        for key, value in result.items()
        if key not in {"metrics", "iteration_logs"}
    }


def _research_result() -> RunResult:
    """The same research run on the path the run service takes: the mode's own ``run``."""
    settings = AgentSettings(testing_mode=True)
    providers = _providers(
        PerplexitySearch("stand-in", base_url=f"{_STAND_IN}/perplexity")
    )
    strategies = create_default_strategies(settings, llm=providers.llm)
    return WebResearchAlgorithm().run_sync(
        RunRequest(mode="research", question=_RESEARCH_QUESTION),
        runtime=RuntimeContext(
            settings=Settings(), providers=providers, strategies=strategies
        ),
        context=RunContext(
            providers=providers, strategies=strategies, agent_settings=settings
        ),
    )


def _knowledge_export() -> dict[str, Any]:
    """One knowledge run over a one-document collection in the memory store."""
    return _knowledge_result().model_dump(mode="json")


def _knowledge_result() -> RunResult:
    """The knowledge run itself, as the run service receives it."""
    knowledge = KnowledgeProviderContext(
        embeddings=StubEmbeddings(), store=MemoryKnowledgeStore(), default_top_k=2
    )
    service = KnowledgeService(
        knowledge=knowledge, chunk_max_chars=2_000, max_document_chars=100_000
    )

    async def seed() -> str:
        collection = await service.create_collection(name="Modellgerät")
        await service.add_document(
            collection_id=collection.id, title="Handbuch", text=_DOCUMENT
        )
        return collection.id

    collection_id = asyncio.run(seed())
    settings = Settings()
    runtime = RuntimeContext(
        settings=settings,
        providers=_providers(StubSearch()),
        strategies=None,
    )
    return KnowledgeAlgorithm(knowledge=knowledge, gate_enabled=True).run_sync(
        RunRequest(
            mode="knowledge",
            question=_KNOWLEDGE_QUESTION,
            knowledge_filters={"collection_ids": [collection_id]},
        ),
        runtime=runtime,
        context=RunContext(
            providers=runtime.providers,
            strategies=None,
            agent_settings=settings.agent,
        ),
    )


_ENGINES: dict[str, Callable[[], dict[str, Any]]] = {
    "research": _research_export,
    "knowledge": _knowledge_export,
}
_RESULTS: dict[str, Callable[[], RunResult]] = {
    "research": _research_result,
    "knowledge": _knowledge_result,
}


@pytest.mark.parametrize("engine", sorted(_ENGINES))
def test_two_replays_give_the_same_export(engine: str, vcr_config: dict) -> None:
    with _complete_replay(engine, vcr_config):
        first = _ENGINES[engine]()
    with _complete_replay(engine, vcr_config):
        second = _ENGINES[engine]()

    assert masked_bytes(first) == masked_bytes(second)
    assert first["answer"]


def _client_export(result: RunResult) -> dict[str, Any]:
    """What the run service publishes for *result*: every mode goes through ``ResearchResult.from_raw``
    with the source tiering of the server's strategies."""
    tiering = create_default_strategies(AgentSettings(testing_mode=True)).source_tiering
    return ResearchResult.from_raw(result.raw, source_tiering=tiering).to_export_payload()


@pytest.mark.parametrize("engine", sorted(_RESULTS))
def test_the_export_a_client_receives_matches_its_golden(engine: str, vcr_config: dict) -> None:
    """The export of the mode stays byte for byte while the mode becomes a declared workflow."""
    with _complete_replay(engine, vcr_config):
        result = _RESULTS[engine]()

    assert_matches_golden(engine, _client_export(result))


def _library_agent(monkeypatch: pytest.MonkeyPatch) -> ResearchAgent:
    """An agent on the engine run's stand-in, with providers and their cache of its own."""
    settings = AgentSettings(testing_mode=True)
    providers = _providers(
        PerplexitySearch("stand-in", base_url=f"{_STAND_IN}/perplexity")
    )
    strategies = create_default_strategies(settings, llm=providers.llm)
    agent = ResearchAgent()
    monkeypatch.setattr(
        agent, "_ensure_initialised", lambda: (providers, strategies, settings)
    )
    return agent


def test_the_library_facade_replays_the_research_run(
    vcr_config: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``research()`` and ``aresearch()`` replay the engine's run, call for call.

    Each replays the complete cassette, so the facade hands the graph exactly
    what the engine run gets, and both give the engine's answer.
    """
    with _complete_replay("research", vcr_config):
        engine_answer = _research_export()["answer"]
    with _complete_replay("research", vcr_config):
        blocking = _library_agent(monkeypatch).research(_RESEARCH_QUESTION)
    with _complete_replay("research", vcr_config):
        awaited = asyncio.run(_library_agent(monkeypatch).aresearch(_RESEARCH_QUESTION))

    assert blocking.answer == engine_answer
    assert masked_bytes(blocking.model_dump(mode="json")) == masked_bytes(awaited.model_dump(mode="json"))


class _Miss(BaseException):
    """Ends a run at its first unknown request; the engine handles only ``Exception``."""


def _change_model_input(engine: str, monkeypatch: pytest.MonkeyPatch) -> None:
    if engine == "research":
        monkeypatch.setattr("inqtrix.state.today", lambda time_zone="": "16. March 2031")
        return
    real = knowledge_algorithm.build_knowledge_answer_prompt

    def changed(*args: Any, **kwargs: Any) -> str:
        return f"{real(*args, **kwargs)}\nGeänderte Vorgabe."

    monkeypatch.setattr(knowledge_algorithm, "build_knowledge_answer_prompt", changed)


@pytest.mark.parametrize("engine", sorted(_ENGINES))
def test_a_changed_model_input_does_not_replay(
    engine: str, vcr_config: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_can_play = Cassette.can_play_response_for

    def strict(self: Cassette, request: Any) -> bool:
        if not real_can_play(self, request):
            raise _Miss(request.path)
        return True

    monkeypatch.setattr(Cassette, "can_play_response_for", strict)
    _change_model_input(engine, monkeypatch)

    with pytest.raises(_Miss), _replay(engine, vcr_config):
        _ENGINES[engine]()


def test_a_model_call_the_engine_stopped_making_counts_as_a_change(
    vcr_config: dict,
) -> None:
    with pytest.raises(AssertionError, match="calls unused"):
        with _complete_replay("knowledge", vcr_config):
            pass


@pytest.mark.parametrize("engine", sorted(_ENGINES))
def test_a_cassette_holds_no_real_source(engine: str) -> None:
    """Only the stand-in and its invented sources may appear: this repository is public."""
    text = (_CASSETTES / f"{engine}.yaml").read_text(encoding="utf-8")
    hosts = {urlsplit(url).hostname for url in re.findall(r"https?://[^\s\"'\\)\]]+", text)}

    assert hosts <= {"127.0.0.1", "example.test"}, hosts
