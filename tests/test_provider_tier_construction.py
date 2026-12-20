"""Tier configuration via provider constructors and the env bridge.

Each provider accepts tier / per-node model args and forwards them into its
internal ``ModelSettings`` (read by the runtime through ``providers.llm.models``
and resolved by ``inqtrix.model_routing``). ``create_providers`` carries the env
tier fields from ``Settings`` into the constructed provider.
"""

from __future__ import annotations

from typing import Any, Callable

import pytest

from inqtrix.model_routing import describe_resolution
from inqtrix.providers import create_providers
from inqtrix.providers.anthropic import AnthropicLLM
from inqtrix.providers.azure import AzureOpenAILLM
from inqtrix.providers.bedrock import BedrockLLM
from inqtrix.settings import AzureProfileSettings, ProviderSettings, Settings


def _azure(**kwargs) -> AzureOpenAILLM:
    return AzureOpenAILLM(azure_endpoint="https://t.openai.azure.com/", api_key="k", **kwargs)


def _anthropic(**kwargs) -> AnthropicLLM:
    return AnthropicLLM(api_key="k", **kwargs)


def _bedrock(**kwargs) -> BedrockLLM:
    return BedrockLLM(**kwargs)


def test_anthropic_constructor_routes_tiers_and_overrides() -> None:
    llm = AnthropicLLM(
        api_key="k",
        default_model="R",
        tier_high_model="H",
        tier_mid_model="M",
        tier_fast_model="F",
        tier_high_effort="medium",
        answer_model="OVERRIDE",
    )
    assert describe_resolution("answer", llm.models)["model"] == "OVERRIDE"  # per-node beats tier
    assert describe_resolution("plan", llm.models)["model"] == "M"
    assert describe_resolution("evaluate", llm.models)["model"] == "M"
    assert describe_resolution("classify", llm.models)["model"] == "F"
    assert describe_resolution("direct_chat", llm.models)["model"] == "M"
    assert describe_resolution("answer", llm.models)["effort"] == "medium"
    assert describe_resolution("classify", llm.models)["effort"] == ""  # fast tier effort unset


def test_azure_constructor_routes_tiers() -> None:
    llm = _azure(default_model="R", tier_high_model="gpt5", tier_fast_model="gpt5-mini")
    assert describe_resolution("answer", llm.models)["model"] == "gpt5"
    assert describe_resolution("classify", llm.models)["model"] == "gpt5-mini"


def test_bedrock_claim_extract_uses_fast_tier_when_set() -> None:
    # Regression: pinning claim_extract to default_model would shadow the
    # fast tier on Bedrock's highest-volume node.
    llm = BedrockLLM(default_model="R", tier_fast_model="bfast")
    assert describe_resolution("claim_extract", llm.models)["model"] == "bfast"


@pytest.mark.parametrize("factory", [_azure, _anthropic, _bedrock])
def test_provider_constructors_expose_direct_chat_tiers(
    factory: Callable[..., Any],
) -> None:
    llm = factory(
        default_model="R",
        tier_high_model="H",
        tier_mid_model="M",
        tier_fast_model="F",
        tier_high_effort="medium",
        tier_mid_effort="none",
        tier_fast_effort="low",
    )

    assert describe_resolution("direct_chat", llm.models, requested_tier="high")["model"] == "H"
    assert describe_resolution("direct_chat", llm.models, requested_tier="high")["effort"] == "medium"
    assert describe_resolution("direct_chat", llm.models, requested_tier="mid")["model"] == "M"
    assert describe_resolution("direct_chat", llm.models, requested_tier="mid")["effort"] == "none"
    assert describe_resolution("direct_chat", llm.models, requested_tier="fast")["model"] == "F"
    assert describe_resolution("direct_chat", llm.models, requested_tier="fast")["effort"] == "low"


@pytest.mark.parametrize("factory", [_azure, _anthropic, _bedrock])
def test_provider_constructors_keep_direct_chat_override_authoritative(
    factory: Callable[..., Any],
) -> None:
    llm = factory(
        default_model="R",
        direct_chat_model="PINNED",
        tier_high_model="H",
        tier_mid_model="M",
        tier_fast_model="F",
        tier_fast_effort="none",
    )

    assert describe_resolution("direct_chat", llm.models, requested_tier="fast")["model"] == "PINNED"
    assert describe_resolution("direct_chat", llm.models, requested_tier="fast")["effort"] == "none"


def test_bedrock_claim_extract_falls_back_to_reasoning_without_tier() -> None:
    llm = BedrockLLM(default_model="R")
    assert describe_resolution("claim_extract", llm.models)["model"] == "R"
    assert llm.models.effective_claim_extract_model == "R"


def test_bedrock_explicit_claim_extract_override_wins() -> None:
    llm = BedrockLLM(default_model="R", claim_extract_model="explicit", tier_fast_model="bfast")
    assert describe_resolution("claim_extract", llm.models)["model"] == "explicit"


def test_no_tiers_means_everything_uses_reasoning_model() -> None:
    # Backward-compat: with nothing but default_model set, every node resolves
    # to it and effort stays unset (inherit provider default).
    llm = _azure(default_model="only")
    for node in ("classify", "plan", "evaluate", "answer", "claim_extract", "direct_chat"):
        assert describe_resolution(node, llm.models)["model"] == "only"
        assert describe_resolution(node, llm.models)["effort"] == ""


def test_create_providers_maps_the_profile_tiers() -> None:
    settings = Settings(
        providers=ProviderSettings(
            llm_providers=["azure"],
            azure_openai_endpoint="https://t.openai.azure.com/",
            azure_openai_api_key="k",
        ),
        azure_profile=AzureProfileSettings(high_model="H", mid_model="M", fast_model="F", high_effort="high"),
    )
    providers = create_providers(settings)
    models = providers.llm.models
    assert describe_resolution("answer", models)["model"] == "H"
    assert describe_resolution("plan", models)["model"] == "M"
    assert describe_resolution("claim_extract", models)["model"] == "F"
    assert describe_resolution("answer", models)["effort"] == "high"
