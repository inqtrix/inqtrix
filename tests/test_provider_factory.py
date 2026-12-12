"""Env-driven provider factory (``create_providers``, ``create_profile_providers``).

These tests pin the provider profiles as the only env path to an LLM
(``INQTRIX_LLM_PROVIDERS``, the first the default), the shared search axis
(``INQTRIX_SEARCH_PROVIDER``), the fail-loud behaviour on missing credentials
(no silent fallback), and the model-knob passthrough that feeds
``models_catalog`` in ``GET /v1/stacks``. Explicit constructor args are passed so the tests
are independent of any ``.env``.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from inqtrix.model_routing import resolve_model
from inqtrix.providers import NO_LLM_PROVIDER, create_profile_providers, create_providers
from inqtrix.runtime_logging import unwrap_provider
from inqtrix.settings import (
    AgentSettings,
    AnthropicProfileSettings,
    AzureProfileSettings,
    BedrockProfileSettings,
    ProviderSettings,
    Settings,
)

_CREDENTIALS: dict[str, dict[str, Any]] = {
    "azure": {"azure_openai_endpoint": "https://t.openai.azure.com/", "azure_openai_api_key": "k"},
    "anthropic": {"anthropic_api_key": "k"},
    "bedrock": {"aws_region": "eu-central-1"},
}
_PROFILES = {
    "azure": AzureProfileSettings,
    "anthropic": AnthropicProfileSettings,
    "bedrock": BedrockProfileSettings,
}


def _settings(
    llm: str = "azure",
    *,
    high: str = "H",
    mid: str = "M",
    fast: str = "F",
    picker: list[str] | None = None,
    agent: AgentSettings | None = None,
    **providers: Any,
) -> Settings:
    """Settings with one listed LLM provider, its credentials and its profile, all explicit."""
    profile = _PROFILES[llm](high_model=high, mid_model=mid, fast_model=fast, picker_models=picker or [])
    fields: dict[str, Any] = {
        "providers": ProviderSettings(llm_providers=[llm], **{**_CREDENTIALS[llm], **providers}),
        f"{llm}_profile": profile,
    }
    if agent is not None:
        fields["agent"] = agent
    return Settings(**fields)


def _label(provider: object) -> str:
    """The class of the backend behind the provider's shells, as the health payload names it."""
    return type(unwrap_provider(provider)).__name__


def test_the_factory_builds_the_default_profile_with_perplexity() -> None:
    settings = Settings(
        providers=ProviderSettings(llm_providers=["anthropic", "azure"], **_CREDENTIALS["azure"], anthropic_api_key="k"),
        anthropic_profile=AnthropicProfileSettings(high_model="claude-opus-4-8", mid_model="m", fast_model="f"),
        azure_profile=AzureProfileSettings(high_model="gpt-6.1-terra", mid_model="m", fast_model="f"),
    )

    ctx = create_providers(settings)

    assert _label(ctx.llm) == "AnthropicLLM"
    assert _label(ctx.search) == "PerplexitySearch"
    assert ctx.llm.models.reasoning_model == "claude-opus-4-8"


def test_without_a_listed_provider_the_factory_names_the_form() -> None:
    settings = Settings(providers=ProviderSettings(llm_providers=[]))

    with pytest.raises(RuntimeError) as refused:
        create_providers(settings)

    assert str(refused.value) == NO_LLM_PROVIDER


def test_provider_carries_default_model_context_window_from_card() -> None:
    ctx = create_providers(_settings("anthropic", high="claude-opus-4-8"))
    # The provider knows its real context window (from the model card), so the
    # editor stops assuming a tiny default and over-truncating report context,
    # and the graph capacity check sees the window.
    assert ctx.llm.context_window_tokens == 1_000_000


def test_provider_context_window_unset_for_uncarded_model() -> None:
    ctx = create_providers(_settings(high="some-private-model"))
    # An unknown model leaves the window unset (the documented unknown-window
    # path), never a guessed default.
    assert ctx.llm.context_window_tokens is None


@pytest.mark.parametrize(
    ("llm", "expected"),
    [("anthropic", "AnthropicLLM"), ("azure", "AzureOpenAILLM"), ("bedrock", "BedrockLLM")],
)
def test_each_profile_builds_its_provider(llm: str, expected: str) -> None:
    contexts = create_profile_providers(_settings(llm))
    assert list(contexts) == [llm]
    assert _label(contexts[llm].llm) == expected


@pytest.mark.parametrize(
    ("search", "expected"),
    [
        ({"search_provider": "perplexity"}, "PerplexitySearch"),
        (
            {
                "search_provider": "azure_foundry",
                "azure_ai_project_endpoint": "https://p.services.ai.azure.com/api/projects/p",
                "web_search_agent_name": "web-search",
                "azure_ai_project_api_key": "k",
            },
            "AzureFoundryWebSearch",
        ),
    ],
)
def test_search_axis_dispatch(search: dict[str, Any], expected: str) -> None:
    ctx = create_providers(_settings(**search))
    assert _label(ctx.search) == expected


def test_any_profile_pairs_with_any_search_provider() -> None:
    """An LLM and a search provider from different vendors compose freely."""
    ctx = create_providers(
        _settings(
            "anthropic",
            search_provider="azure_foundry",
            azure_ai_project_endpoint="https://p.services.ai.azure.com/api/projects/p",
            web_search_agent_name="web-search",
            azure_ai_project_api_key="k",
        )
    )
    assert _label(ctx.llm) == "AnthropicLLM"
    assert _label(ctx.search) == "AzureFoundryWebSearch"


def test_search_timeout_and_foundry_concurrency_reach_provider() -> None:
    """The env/settings bridge must not fall back to provider literals."""
    settings = _settings(
        search_provider="azure_foundry",
        azure_ai_project_endpoint="https://p.services.ai.azure.com/api/projects/p",
        web_search_agent_name="web-search",
        azure_ai_project_api_key="k",
        azure_foundry_max_concurrency=7,
        agent=AgentSettings(search_timeout=777),
    )

    ctx = create_providers(settings)

    assert ctx.search._timeout == 777
    assert ctx.search.max_search_concurrency == 7


def test_the_search_model_reaches_perplexity() -> None:
    ctx = create_providers(_settings(search_model="sonar-custom"))
    assert unwrap_provider(ctx.search).search_model == "sonar-custom"


def test_missing_anthropic_key_fails_loud(caplog: pytest.LogCaptureFixture) -> None:
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        create_providers(_settings("anthropic", anthropic_api_key=""))
    assert any("ANTHROPIC_API_KEY" in r.message for r in caplog.records)


def test_missing_azure_key_fails_loud() -> None:
    with pytest.raises(RuntimeError, match="AZURE_OPENAI_API_KEY"):
        create_providers(_settings(azure_openai_api_key=""))


def test_missing_foundry_key_fails_loud() -> None:
    settings = _settings(
        search_provider="azure_foundry",
        azure_ai_project_endpoint="https://p.services.ai.azure.com/api/projects/p",
        web_search_agent_name="web-search",
        azure_ai_project_api_key="",
    )
    with pytest.raises(RuntimeError, match="AZURE_AI_PROJECT_API_KEY"):
        create_providers(settings)


def test_missing_foundry_config_fails_loud() -> None:
    settings = _settings(search_provider="azure_foundry", azure_ai_project_endpoint="", web_search_agent_name="")
    with pytest.raises(RuntimeError, match="AZURE_AI_PROJECT_ENDPOINT"):
        create_providers(settings)


def test_unknown_selectors_are_rejected_at_settings_construction() -> None:
    with pytest.raises(ValidationError):
        ProviderSettings(llm_providers=["bogus"])
    with pytest.raises(ValidationError):
        ProviderSettings(search_provider="brave")  # reserved, not implemented


def test_profile_knobs_reach_the_provider() -> None:
    """Tier models and picker models must propagate so /v1/stacks stays correct."""
    ctx = create_providers(
        _settings(
            "anthropic",
            high="claude-opus-4-8",
            mid="claude-sonnet-4-6",
            fast="claude-haiku-4-5",
            picker=["claude-opus-4-8", "claude-sonnet-4-6"],
        )
    )
    assert resolve_model("answer", ctx.llm.models) == "claude-opus-4-8"
    assert resolve_model("classify", ctx.llm.models) == "claude-haiku-4-5"
    assert ctx.llm.selectable_models == ["claude-opus-4-8", "claude-sonnet-4-6"]


def test_blank_temperature_env_is_treated_as_unset() -> None:
    # "present but empty" must not crash Settings() construction.
    assert ProviderSettings(temperature="").temperature is None
    assert ProviderSettings(temperature="0.7").temperature == pytest.approx(0.7)


def test_perplexity_empty_key_allowed_at_factory_time() -> None:
    """Perplexity stays lenient (historical first-call-failure contract):
    an empty key builds the provider without a startup error, unlike the
    fail-loud behaviour for a listed anthropic/azure/bedrock provider."""
    settings = _settings()
    settings = settings.model_copy(
        update={"server": settings.server.model_copy(update={"perplexity_api_key": "", "perplexity_base_url": ""})}
    )
    ctx = create_providers(settings)
    assert _label(ctx.search) == "PerplexitySearch"


def test_an_inapplicable_knob_is_named_not_dropped(caplog: pytest.LogCaptureFixture) -> None:
    ctx = create_providers(_settings("anthropic", token_budget_parameter="max_tokens"))
    assert _label(ctx.llm) == "AnthropicLLM"
    assert any("INQTRIX_TOKEN_BUDGET_PARAMETER" in r.message for r in caplog.records)


def test_absent_provider_group_falls_back_to_the_field_default() -> None:
    """The no-group fallback must BE the field's default, not equal it.

    Checked at the call site, because value equality proves nothing here:
    a literal ``6`` restored at the call site still equals the field's
    current default, so an assertion on the value alone goes green on
    exactly the regression it names. What must hold is that the fallback
    is derived, so it follows the field the day the field changes.
    """
    import ast
    import inspect

    from inqtrix import providers as module

    tree = ast.parse(inspect.getsource(module._make_azure_foundry))
    fallbacks = [
        node.args[2]
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_sel"
        and len(node.args) == 3
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == "azure_foundry_max_concurrency"
    ]
    assert len(fallbacks) == 1, "expected exactly one concurrency lookup"
    fallback = fallbacks[0]
    assert not isinstance(fallback, ast.Constant), (
        "the fallback is a literal again: it is a second default that keeps "
        "the old number the day the field changes"
    )
    assert (
        isinstance(fallback, ast.Call)
        and isinstance(fallback.func, ast.Name)
        and fallback.func.id == "_field_default"
    )


def test_the_derived_fallback_follows_the_field(monkeypatch) -> None:
    """And it must follow a CHANGED default, which is the whole point."""
    from inqtrix.providers import _field_default
    from inqtrix.settings import ProviderSettings

    attr = "azure_foundry_max_concurrency"
    field = ProviderSettings.model_fields[attr]
    monkeypatch.setattr(field, "default", 4321)
    assert _field_default(attr) == 4321
