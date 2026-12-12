"""Each LLM provider an installation lists is a stack of its own.

``INQTRIX_LLM_PROVIDERS`` names the providers, the first is the default; each
brings a complete profile of three tier models. API and worker build the
same stacks from the settings: one LLM per profile, the search provider shared.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from inqtrix.runtime_logging import unwrap_provider
from inqtrix.settings import (
    AnthropicProfileSettings,
    AzureProfileSettings,
    ProviderSettings,
    Settings,
)

AZURE = {"high_model": "gpt-6.1-terra", "mid_model": "gpt-5.4", "fast_model": "gpt-5.4-mini"}
ANTHROPIC = {"high_model": "claude-opus-4-6", "mid_model": "claude-sonnet-4-6", "fast_model": "claude-haiku-4-5"}


def _settings(*, llm_providers: list[str], azure: dict | None = None, anthropic: dict | None = None) -> Settings:
    return Settings(
        providers=ProviderSettings(
            llm_providers=llm_providers,
            azure_openai_endpoint="http://127.0.0.1:9",
            azure_openai_api_key="test-key",
            anthropic_api_key="test-key",
            anthropic_base_url="http://127.0.0.1:9",
        ),
        azure_profile=AzureProfileSettings(**(AZURE if azure is None else azure)),
        anthropic_profile=AnthropicProfileSettings(**(ANTHROPIC if anthropic is None else anthropic)),
    )


def test_two_listed_providers_become_two_stacks_the_first_the_default():
    from inqtrix.server.stacks import stacks_from_settings

    stacks, default = stacks_from_settings(_settings(llm_providers=["azure", "anthropic"]))

    assert (list(stacks), default) == (["azure", "anthropic"], "azure")
    assert type(unwrap_provider(stacks["azure"].providers.llm)).__name__ == "AzureOpenAILLM"
    assert type(unwrap_provider(stacks["anthropic"].providers.llm)).__name__ == "AnthropicLLM"
    # Each LLM routes within its own profile.
    for name, tiers in (("azure", AZURE), ("anthropic", ANTHROPIC)):
        models = stacks[name].providers.llm.models
        assert (models.tier_high_model, models.tier_mid_model, models.tier_fast_model) == (
            tiers["high_model"], tiers["mid_model"], tiers["fast_model"],
        )
        assert stacks[name].strategies is not None
    # Embeddings, reranker and web search are no part of a profile: one search provider serves both.
    assert unwrap_provider(stacks["azure"].providers.search) is unwrap_provider(stacks["anthropic"].providers.search)


def test_without_a_listed_provider_the_server_does_not_start():
    """No provider means no LLM: the start names the form instead of serving a built-in default."""
    from inqtrix.providers import NO_LLM_PROVIDER
    from inqtrix.server.stacks import stacks_from_settings

    with pytest.raises(RuntimeError) as refused:
        stacks_from_settings(_settings(llm_providers=[]))

    assert str(refused.value) == NO_LLM_PROVIDER
    assert "INQTRIX_<PROVIDER>_HIGH_MODEL" in NO_LLM_PROVIDER


@pytest.mark.parametrize("tier", ["high_model", "mid_model", "fast_model"])
def test_a_listed_provider_without_a_tier_stops_the_start(tier):
    """The start names the provider and the variable instead of falling back to another model."""
    with pytest.raises(ValidationError) as refused:
        _settings(llm_providers=["azure", "anthropic"], anthropic={**ANTHROPIC, tier: ""})

    assert "anthropic" in str(refused.value)
    assert f"INQTRIX_ANTHROPIC_{tier.upper()}" in str(refused.value)


def test_an_unknown_provider_stops_the_start():
    with pytest.raises(ValidationError, match="litellm"):
        ProviderSettings(llm_providers=["azure", "litellm"])


def test_the_profiles_come_from_their_variables(monkeypatch):
    monkeypatch.setenv("INQTRIX_LLM_PROVIDERS", " Azure , anthropic ")
    for name, tiers in (("AZURE", AZURE), ("ANTHROPIC", ANTHROPIC)):
        for field, model in tiers.items():
            monkeypatch.setenv(f"INQTRIX_{name}_{field.upper()}", model)
    monkeypatch.setenv("INQTRIX_ANTHROPIC_PICKER_MODELS", "claude-opus-4-6, claude-sonnet-4-6")

    settings = Settings()

    assert settings.providers.llm_providers == ["azure", "anthropic"]
    assert settings.llm_profile("azure").high_model == AZURE["high_model"]
    assert settings.llm_profile("anthropic").picker_models == ["claude-opus-4-6", "claude-sonnet-4-6"]


def test_api_and_worker_serve_each_listed_provider_as_a_stack():
    """API and worker build the same stacks from the same settings; what routes to no stack runs on the default."""
    from types import SimpleNamespace

    from inqtrix.server.app import create_app
    from inqtrix.worker.__main__ import _compose_worker
    from tests.test_one_engine_per_process import _everything_on

    profiles = _settings(llm_providers=["azure", "anthropic"])
    settings = _everything_on().model_copy(update={
        "providers": profiles.providers,
        "azure_profile": profiles.azure_profile,
        "anthropic_profile": profiles.anthropic_profile,
    })

    api = create_app(settings=settings).state.container
    worker = _compose_worker(settings, SimpleNamespace(check=lambda: None)).container

    for container in (api, worker):
        assert (list(container.stacks), container.default_stack) == (["azure", "anthropic"], "azure")
        assert unwrap_provider(container.providers.llm) is unwrap_provider(container.stacks["azure"].providers.llm)


def test_every_model_call_of_a_run_goes_to_the_provider_of_its_stack():
    """A run on the second stack never reaches the default stack's model, its tool turns included."""
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from inqtrix.server.routes import create_router, register_routes
    from inqtrix.server.stacks import StackBundle
    from inqtrix.settings import AgentPlatformSettings, StorageSettings
    from tests.agents.test_kernel_skills import ScriptedToolLLM, _text_turn, _tool_turn, wait_status

    default = ScriptedToolLLM([])
    chosen = ScriptedToolLLM([
        _tool_turn("call_plan", "write_todos", {"todos": [{"content": "Antwort schreiben", "status": "completed"}]}),
        _text_turn("Fertig."),
    ])
    stacks = {
        name: StackBundle(providers=SimpleNamespace(llm=llm, search=None), strategies=SimpleNamespace())
        for name, llm in (("azure", default), ("anthropic", chosen))
    }
    settings = Settings(storage=StorageSettings(backend="memory", database_url=""))
    settings.agent_platform = AgentPlatformSettings(
        INQTRIX_AGENT_ALLOW_VOLATILE=True, INQTRIX_AGENT_KERNEL_ENABLED=True,
    )
    router = create_router()
    register_routes(
        router,
        providers=stacks["azure"].providers,
        strategies=SimpleNamespace(),
        settings=settings,
        semaphore_factory=lambda: __import__("asyncio").Semaphore(2),
        stacks=stacks,
        default_stack="azure",
    )
    app = FastAPI()
    app.include_router(router)

    with TestClient(app) as client:
        response = client.post("/v1/runs", json={
            "question": "Schreib einen Satz.", "mode": "agent_kernel", "autonomy": "autonomous", "stack": "anthropic",
        })
        assert response.status_code == 202, response.text
        assert wait_status(client, response.json()["run_id"], {"completed", "failed"})["status"] == "completed"

    assert len(chosen.chat_calls) == 2
    assert default.chat_calls == []


def test_the_api_answers_for_the_stacks_it_announces():
    """Where the capabilities announce stacks, GET /v1/stacks lists them; the interface polls it otherwise for good."""
    from fastapi.testclient import TestClient

    from inqtrix.server.app import create_app

    with TestClient(create_app(settings=_settings(llm_providers=["azure", "anthropic"]))) as client:
        announced = client.get("/v1/capabilities").json()["features"]["multi_stack"]
        listed = client.get("/v1/stacks")

    assert announced is True
    assert listed.status_code == 200, listed.text
    assert listed.json()["default"] == "azure"
    assert [stack["name"] for stack in listed.json()["stacks"]] == ["azure", "anthropic"]


def test_a_model_outside_the_stack_of_a_run_is_refused():
    """The picker offers only what the stack offers, and the admission refuses what it does not."""
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from inqtrix.server.routes import create_router, register_routes
    from inqtrix.server.stacks import StackBundle
    from inqtrix.settings import AgentPlatformSettings, ModelSettings, StorageSettings
    from tests.agents.test_kernel_skills import ScriptedToolLLM, _text_turn

    stacks = {}
    for name, tiers in (("azure", AZURE), ("anthropic", ANTHROPIC)):
        llm = ScriptedToolLLM([_text_turn("Fertig.")])
        llm.models = ModelSettings(
            reasoning_model=tiers["high_model"],
            tier_high_model=tiers["high_model"],
            tier_mid_model=tiers["mid_model"],
            tier_fast_model=tiers["fast_model"],
        )
        stacks[name] = StackBundle(providers=SimpleNamespace(llm=llm, search=None), strategies=SimpleNamespace())
    settings = Settings(storage=StorageSettings(backend="memory", database_url=""))
    settings.agent_platform = AgentPlatformSettings(
        INQTRIX_AGENT_ALLOW_VOLATILE=True, INQTRIX_AGENT_KERNEL_ENABLED=True,
    )
    router = create_router()
    register_routes(
        router,
        providers=stacks["azure"].providers,
        strategies=SimpleNamespace(),
        settings=settings,
        semaphore_factory=lambda: __import__("asyncio").Semaphore(2),
        stacks=stacks,
        default_stack="azure",
    )
    app = FastAPI()
    app.include_router(router)

    def submit(model: str):
        return client.post("/v1/runs", json={
            "question": "Schreib einen Satz.", "mode": "agent_kernel", "autonomy": "autonomous",
            "stack": "anthropic", "agent_overrides": {"model": model},
        })

    with TestClient(app) as client:
        foreign = submit(AZURE["high_model"])
        own = submit(ANTHROPIC["mid_model"])

    assert foreign.status_code == 400, foreign.text
    assert "anthropic" in foreign.text and AZURE["high_model"] in foreign.text
    assert own.status_code == 202, own.text


def test_the_kernel_asks_its_own_model_whether_it_can_call_tools():
    """A stack may offer a model its adapter cannot run the kernel on; the run's model decides, not the default."""
    from tests.agents.test_kernel_skills import ScriptedToolLLM, make_client, wait_status

    class ToolsOnlyOnTheDefault(ScriptedToolLLM):
        def supports_tool_calls(self, *, model: str | None = None) -> bool:
            return model in (None, "high-model")

    llm = ToolsOnlyOnTheDefault([])
    client = make_client(llm)
    with client:
        response = client.post("/v1/runs", json={
            "question": "Schreib einen Satz.", "mode": "agent_kernel", "autonomy": "autonomous",
            "agent_overrides": {"model": "plain-model"},
        })
        assert response.status_code == 202, response.text
        failed = wait_status(client, response.json()["run_id"], {"failed", "completed"})

    assert failed["status"] == "failed"
    assert "plain-model" in failed["error"]["message"]
    assert llm.chat_calls == []
