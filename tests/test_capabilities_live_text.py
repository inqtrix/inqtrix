"""Contract: ``/v1/capabilities`` says per stack whether an agent run shows its answer while the model writes it.

The Research Desk reads ``agent.live_text`` by the stack a run names (``default`` for a run that names none) and says
"without live text" for a stack whose model delivers a turn only as a whole. The value is the stack's own
``supports_streaming``, so a stack that streams is never announced as silent, nor the other way round.
"""

from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient

from inqtrix.providers.base import ProviderContext
from inqtrix.search_result import GroundedSearchResult
from inqtrix.server.app import create_app
from inqtrix.server.routers.capabilities import live_text_by_stack
from inqtrix.server.stacks import StackBundle
from inqtrix.settings import AgentSettings, ServerSettings, Settings


class _LLM:
    def __init__(self, *, streams: bool) -> None:
        self._streams = streams

    def is_available(self) -> bool:
        return True

    def supports_streaming(self, *, model: str | None = None) -> bool:
        return self._streams


class _BlockOnlyLLM:
    """A provider of its own that implements no stream at all."""

    def is_available(self) -> bool:
        return True


class _Search:
    def search(self, *args: object, **kwargs: object) -> GroundedSearchResult:
        return GroundedSearchResult()

    def is_available(self) -> bool:
        return True


def _live_text(llm: object) -> object:
    app = create_app(
        settings=Settings(agent=AgentSettings(), server=ServerSettings()),
        providers=ProviderContext(llm=llm, search=_Search()),
    )
    return TestClient(app).get("/v1/capabilities").json()["agent"]["live_text"]


def test_the_manifest_says_whether_the_one_stack_streams() -> None:
    assert (_live_text(_LLM(streams=True)), _live_text(_LLM(streams=False))) == (
        {"default": True},
        {"default": False},
    )


def test_a_provider_without_a_stream_of_its_own_shows_no_live_text() -> None:
    assert _live_text(_BlockOnlyLLM()) == {"default": False}


def test_every_stack_is_named_and_a_run_without_a_stack_reads_the_default_one() -> None:
    streaming = ProviderContext(llm=_LLM(streams=True), search=_Search())
    silent = ProviderContext(llm=_LLM(streams=False), search=_Search())
    container = SimpleNamespace(
        stacks={"azure": StackBundle(providers=streaming), "custom": StackBundle(providers=silent)},
        providers=silent,
    )

    assert live_text_by_stack(container) == {"azure": True, "custom": False, "default": False}
