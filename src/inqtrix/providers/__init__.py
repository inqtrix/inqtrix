"""Provider package — factory for the env-configured provider stacks.

This package contains the abstract provider contracts (in ``base``),
concrete LLM providers (``anthropic``, ``azure``, ``bedrock``), and
concrete search providers (``perplexity``,
``azure_web_search``).

The factories live here because they instantiate concrete providers from
sub-modules — placing them in ``base`` would create a circular import.
They are the single env -> constructor bridge: they read
:class:`~inqtrix.settings.Settings` and build one LLM provider per profile
that ``INQTRIX_LLM_PROVIDERS`` lists, plus the one search provider
``INQTRIX_SEARCH_PROVIDER`` selects. Providers themselves never read
environment variables (constructor-first rule).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from inqtrix.providers.base import LLMProvider, ProviderContext, SearchProvider
    from inqtrix.settings import LLMProfileSettings, ProviderSettings, Settings

log = logging.getLogger(__name__)


def create_providers(settings: "Settings") -> "ProviderContext":
    """The provider pair of the default provider profile.

    Use this factory when the caller did not inject explicit provider
    instances into ``AgentConfig`` and the runtime should build them from
    environment-backed settings: the first provider ``INQTRIX_LLM_PROVIDERS``
    lists, built from its profile, paired with the shared search provider.
    The server builds every listed provider as a stack of its own
    (:func:`create_profile_providers`).

    Args:
        settings: Fully resolved runtime settings. ``settings.providers``
            names the LLM providers and supplies credentials and
            construction knobs; each listed provider's profile supplies its
            tier models; ``settings.server`` supplies the Perplexity
            endpoint and key; ``settings.agent`` supplies timeouts and
            search-cache sizing.

    Returns:
        ProviderContext: The default profile's LLM in ``llm`` and the
        shared search provider in ``search``.

    Raises:
        RuntimeError: If ``INQTRIX_LLM_PROVIDERS`` names no provider, a
            listed provider is missing a required credential, or an
            extra-headers setting is invalid.
    """
    return create_profile_providers(settings)[settings.providers.llm_providers[0]]


def create_search_provider(settings: "Settings") -> "SearchProvider":
    """The search provider ``INQTRIX_SEARCH_PROVIDER`` selects, for a caller that brings its own LLM.

    Raises:
        RuntimeError: If the selected search provider is missing a
            required credential or its extra-headers setting is invalid.
    """
    return _build_search_provider(settings, settings.providers)


NO_LLM_PROVIDER = (
    "INQTRIX_LLM_PROVIDERS names no LLM provider; set it to one or more of azure, anthropic, bedrock "
    "(the first is the default) and give each its tier models INQTRIX_<PROVIDER>_HIGH_MODEL, "
    "_MID_MODEL and _FAST_MODEL."
)
"""The start error of an installation without an LLM provider."""


def create_profile_providers(settings: "Settings") -> dict[str, "ProviderContext"]:
    """One provider context per LLM provider ``INQTRIX_LLM_PROVIDERS`` lists, in its order.

    Each LLM is built from its provider's profile. Search is no part of a profile:
    one search provider is built and shared. Every context is instrumented under
    its provider's name.

    Raises:
        RuntimeError: If no provider is listed (:data:`NO_LLM_PROVIDER`), or a
            listed provider is missing a required credential.
    """
    from inqtrix.providers.base import MAX_PROVIDER_ATTEMPTS, ProviderContext

    providers_cfg = settings.providers
    if not providers_cfg.llm_providers:
        raise RuntimeError(NO_LLM_PROVIDER)
    log.info(
        "CONFIG: AI operation policy reasoning=%ss editor=%ss search=%ss "
        "claim_extract=%ss research_run=%ss max_attempts=%s",
        settings.agent.reasoning_timeout,
        settings.agent.editor_assistant_timeout,
        settings.agent.search_timeout,
        settings.agent.claim_extract_timeout,
        settings.agent.max_total_seconds,
        MAX_PROVIDER_ATTEMPTS,
    )
    builders = {"azure": _make_azure_openai, "anthropic": _make_anthropic, "bedrock": _make_bedrock}
    search = _build_search_provider(settings, providers_cfg)
    contexts: dict[str, ProviderContext] = {}
    for name in providers_cfg.llm_providers:
        llm = builders[name](settings, providers_cfg, profile=settings.llm_profile(name))
        contexts[name] = instrument_providers(
            ProviderContext(llm=llm, search=search), settings, provider_name=name
        )
    return contexts


def instrument_providers(
    providers: ProviderContext,
    settings: "Settings",
    *,
    provider_name: str = "custom",
) -> ProviderContext:
    """Instrument a provider context and publish the content policy.

    ONE wrap point for every LLM and search call in the codebase
    (duration_ms on the response DTOs, gen_ai spans, call metrics,
    ledger rows, error visibility). Applies to BOTH origins — providers
    this module builds and providers a caller injects — because
    telemetry that depends on how the object was constructed is
    telemetry an operator cannot rely on.

    The same argument makes it the place for the untrusted-content rule:
    a guarantee that holds only for providers built one way is not a
    guarantee. The rule decorator sits OUTSIDE the tracing decorator:
    tracing records the prompt it is handed, so only a rule attached
    before it reaches the trace — and a trace that hides the rule makes a
    covered call look exactly like a bypass.

    Idempotent: each wrapper looks along the whole ``_provider`` chain
    and refuses to add a second layer, so calling this on an
    already-instrumented context — or on a provider an integrator traced
    beforehand — is a no-op. Without the observability extra the wrappers
    degrade to duration measurement.

    The factories that build or accept providers pass through here
    (:func:`create_providers`, ``create_app``, ``create_multi_stack_app``
    and the library route in ``inqtrix.agent``). The lower injection seams
    (``register_routes``, ``build_container``) take providers as given and
    expect them instrumented.
    """
    from inqtrix.observability.content import (
        build_content_policy,
        set_active_content_policy,
    )
    from inqtrix.providers.tracing import (
        instrument_llm,
        instrument_search,
    )
    from inqtrix.providers.base import (
        ProviderContext,
        with_untrusted_content_rule_provider,
    )

    policy = build_content_policy(settings)
    # Publish for deep call sites that cannot be threaded a policy (the
    # kernel tool boundary) — the whole process gates content on ONE
    # decision, built from the COMPOSED settings.
    set_active_content_policy(policy)
    llm = providers.llm
    search = providers.search
    if llm is not None:
        llm = with_untrusted_content_rule_provider(
            instrument_llm(llm, provider_name=provider_name, policy=policy)
        )
    if search is not None:
        search = instrument_search(search, policy=policy)
    return ProviderContext(llm=llm, search=search)


def _field_default(attr: str) -> Any:
    """Read a provider field's own default instead of restating it.

    A literal repeated at a call site is a second default: it keeps the old
    value silently the day the field changes.
    """
    from inqtrix.settings import ProviderSettings

    return ProviderSettings.model_fields[attr].default


def _sel(providers_cfg: "ProviderSettings | None", attr: str, default: Any) -> Any:
    """Read a provider-settings field, defaulting when the group is absent.

    A real ``Settings()`` always carries a populated ``providers`` group (its
    ``default_factory`` runs even under ``model_construct``), and the group's
    own defaults already reproduce the historical stack. This guard only
    matters when a caller explicitly passes ``settings.providers=None`` (or a
    settings object that never set the attribute): the absent value then
    falls back to the historical default rather than raising ``AttributeError``.
    """
    if providers_cfg is None:
        return default
    return getattr(providers_cfg, attr, default)


def _require(value: str, env_name: str, provider: str) -> str:
    """Return ``value`` or fail loudly (no silent fallback to another provider).

    Args:
        value: The resolved credential/setting.
        env_name: The env-var name to name in the error and warning.
        provider: The selected provider value, for the operator-facing message.

    Raises:
        RuntimeError: If ``value`` is empty.
    """
    if not value:
        log.warning(
            "CONFIG: selected provider '%s' requires %s but it is empty; "
            "failing loudly (no fallback to another provider).",
            provider,
            env_name,
        )
        raise RuntimeError(f"Selected provider '{provider}' requires {env_name}.")
    return value


def _warn_ignored(value: Any, env_name: str, provider: str) -> None:
    """Log a visible warning when a knob is set but the provider ignores it."""
    if value not in (None, "", []):
        log.warning(
            "CONFIG: %s is set but provider '%s' does not honour it; ignoring.",
            env_name,
            provider,
        )


_EXTRA_HEADER_SETTINGS = {
    "search": ("search_extra_headers", "INQTRIX_SEARCH_EXTRA_HEADERS"),
}


def _extra_headers(
    providers_cfg: "ProviderSettings | None", axis: str, provider: str
) -> dict[str, Any]:
    """The ``default_headers`` argument for the selected provider of *axis*.

    Raises:
        RuntimeError: If the setting is not a valid object of headers.
    """
    from inqtrix.providers.headers import configured_headers

    attr, env_name = _EXTRA_HEADER_SETTINGS[axis]
    headers = configured_headers(_sel(providers_cfg, attr, ""), setting=env_name, provider=provider)
    return {"default_headers": headers} if headers else {}


def _profile_model_kwargs(profile: "LLMProfileSettings") -> dict[str, Any]:
    """The model kwargs of one provider profile: its three tiers and nothing outside them.

    The high model is the provider's default; the role models stay empty, so every
    role resolves through its tier within the profile.
    """
    from inqtrix.model_cards import resolve_model_card

    kwargs: dict[str, Any] = {
        "default_model": profile.high_model,
        "classify_model": "",
        "claim_extract_model": "",
        "evaluate_model": "",
        "plan_model": "",
        "answer_model": "",
        "direct_chat_model": "",
        "tier_high_model": profile.high_model,
        "tier_mid_model": profile.mid_model,
        "tier_fast_model": profile.fast_model,
        "tier_high_effort": profile.high_effort,
        "tier_mid_effort": profile.mid_effort,
        "tier_fast_effort": profile.fast_effort,
    }
    card = resolve_model_card(profile.high_model)
    if card is not None:
        kwargs["context_window_tokens"] = card.context_window_tokens
    if profile.picker_models:
        kwargs["selectable_models"] = list(profile.picker_models)
    _warn_models_without_card(
        [value for key, value in kwargs.items() if key.endswith("_model")] + list(profile.picker_models)
    )
    return kwargs


def _llm_headers(provider: str, profile: "LLMProfileSettings") -> dict[str, Any]:
    """The ``default_headers`` of an LLM provider: its profile's ``INQTRIX_<PROVIDER>_EXTRA_HEADERS``.

    Raises:
        RuntimeError: If the setting is not a valid object of headers.
    """
    from inqtrix.providers.headers import configured_headers

    headers = configured_headers(
        profile.extra_headers, setting=f"INQTRIX_{provider.upper()}_EXTRA_HEADERS", provider=provider
    )
    return {"default_headers": headers} if headers else {}


_warned_without_card: set[str] = set()


def _warn_models_without_card(models: list[Any]) -> None:
    """Say once per model and process which configured model no card describes.

    Without a card a model has no known context window, prices or request
    rules: the OpenAI-compatible adapters send it over Chat Completions, and a
    GPT-6 or GPT-5.6 deployment then fails on every tool call that reasons.
    """
    from inqtrix.model_cards import resolve_model_card

    for model in sorted({str(name) for name in models if name}):
        if model in _warned_without_card or resolve_model_card(model) is not None:
            continue
        _warned_without_card.add(model)
        log.warning(
            "CONFIG: model %r has no model card: context window, prices and request rules are unknown, "
            "and OpenAI-compatible adapters send it over Chat Completions. Name the deployment or gateway "
            "alias after the model id (for example gpt-6.1-terra) so its card applies.",
            model,
        )


def _build_search_provider(
    settings: "Settings", providers_cfg: "ProviderSettings | None"
) -> "SearchProvider":
    """Dispatch the search axis selector to the matching ``_make_*`` builder."""
    selector = _sel(providers_cfg, "search_provider", "perplexity")
    if selector == "perplexity":
        return _make_perplexity(settings, providers_cfg)
    if selector == "azure_foundry":
        return _make_azure_foundry(settings, providers_cfg)
    if selector == "brave":
        log.warning(
            "CONFIG: INQTRIX_SEARCH_PROVIDER=brave is reserved but not "
            "implemented in this build."
        )
        raise RuntimeError(
            "INQTRIX_SEARCH_PROVIDER=brave is reserved but not implemented in "
            "this build; use perplexity or azure_foundry."
        )
    raise RuntimeError(
        f"Unknown INQTRIX_SEARCH_PROVIDER={selector!r}; "
        "expected one of perplexity, azure_foundry."
    )


def _make_anthropic(
    settings: "Settings",
    providers_cfg: "ProviderSettings | None",
    *,
    profile: "LLMProfileSettings",
) -> "LLMProvider":
    """Build the direct Anthropic provider from its *profile*; requires ``ANTHROPIC_API_KEY``."""
    from inqtrix.providers.anthropic import AnthropicLLM

    kwargs = _profile_model_kwargs(profile)
    kwargs["api_key"] = _require(
        _sel(providers_cfg, "anthropic_api_key", ""), "ANTHROPIC_API_KEY", "anthropic"
    )
    base_url = _sel(providers_cfg, "anthropic_base_url", "")
    if base_url:
        kwargs["base_url"] = base_url
    kwargs.update(_llm_headers("anthropic", profile))
    temperature = _sel(providers_cfg, "temperature", None)
    if temperature is not None:
        kwargs["temperature"] = temperature
    _warn_ignored(
        _sel(providers_cfg, "token_budget_parameter", ""),
        "INQTRIX_TOKEN_BUDGET_PARAMETER",
        "anthropic",
    )
    return AnthropicLLM(**kwargs)


def _make_azure_openai(
    settings: "Settings",
    providers_cfg: "ProviderSettings | None",
    *,
    profile: "LLMProfileSettings",
) -> "LLMProvider":
    """Build the Azure OpenAI provider from its *profile*; requires ``AZURE_OPENAI_API_KEY``."""
    from inqtrix.providers.azure import AzureOpenAILLM

    kwargs = _profile_model_kwargs(profile)
    kwargs["azure_endpoint"] = _require(
        _sel(providers_cfg, "azure_openai_endpoint", ""),
        "AZURE_OPENAI_ENDPOINT",
        "azure",
    )
    kwargs["api_key"] = _require(
        _sel(providers_cfg, "azure_openai_api_key", ""), "AZURE_OPENAI_API_KEY", "azure"
    )
    kwargs.update(_llm_headers("azure", profile))
    temperature = _sel(providers_cfg, "temperature", None)
    if temperature is not None:
        kwargs["temperature"] = temperature
    token_budget = _sel(providers_cfg, "token_budget_parameter", "")
    if token_budget:
        kwargs["token_budget_parameter"] = token_budget
    return AzureOpenAILLM(**kwargs)


def _make_bedrock(
    settings: "Settings",
    providers_cfg: "ProviderSettings | None",
    *,
    profile: "LLMProfileSettings",
) -> "LLMProvider":
    """Build the AWS Bedrock provider from its *profile* (Bedrock API key or boto3 credential chain)."""
    from inqtrix.providers.bedrock import BedrockLLM

    if profile.extra_headers.strip():
        log.warning(
            "CONFIG: INQTRIX_BEDROCK_EXTRA_HEADERS is set but provider 'bedrock' signs its calls "
            "through boto3 and sends no extra headers; failing loudly."
        )
        raise RuntimeError("INQTRIX_BEDROCK_EXTRA_HEADERS is not supported for the provider bedrock.")
    kwargs = _profile_model_kwargs(profile)
    api_key = _sel(providers_cfg, "aws_bearer_token_bedrock", "").strip() or None
    aws_profile = _sel(providers_cfg, "aws_profile", "") or None
    if api_key and aws_profile:
        log.warning(
            "CONFIG: AWS_PROFILE=%s is not used: AWS_BEARER_TOKEN_BEDROCK is set, "
            "so Bedrock calls authenticate with that API key.",
            aws_profile,
        )
        aws_profile = None
    kwargs.update(
        api_key=api_key,
        profile_name=aws_profile,
        region_name=_sel(providers_cfg, "aws_region", "eu-central-1"),
        timeout=settings.agent.reasoning_timeout,
    )
    temperature = _sel(providers_cfg, "temperature", None)
    if temperature is not None:
        kwargs["temperature"] = temperature
    _warn_ignored(
        _sel(providers_cfg, "token_budget_parameter", ""),
        "INQTRIX_TOKEN_BUDGET_PARAMETER",
        "bedrock",
    )
    return BedrockLLM(**kwargs)


def _make_perplexity(
    settings: "Settings", providers_cfg: "ProviderSettings | None"
) -> "SearchProvider":
    """Build the Perplexity search provider (default axis).

    Kept lenient on the key to preserve the historical default path
    byte-for-byte (an empty key fails on the first search call, as today),
    while ``search_preset``/``search_instructions`` become env-reachable.
    """
    from inqtrix.providers.perplexity import PerplexitySearch

    kwargs: dict[str, Any] = {
        "api_key": settings.server.perplexity_api_key,
        "base_url": settings.server.perplexity_base_url or None,
        "model": _sel(providers_cfg, "search_model", "") or None,
        "cache_maxsize": settings.agent.search_cache_maxsize,
        "cache_ttl": settings.agent.search_cache_ttl,
        "timeout": settings.agent.search_timeout,
    }
    preset = _sel(providers_cfg, "search_preset", "")
    if preset:
        kwargs["preset"] = preset
    instructions = _sel(providers_cfg, "search_instructions", "")
    if instructions:
        kwargs["instructions"] = instructions
    kwargs.update(_extra_headers(providers_cfg, "search", "perplexity"))
    return PerplexitySearch(**kwargs)


def _make_azure_foundry(
    settings: "Settings", providers_cfg: "ProviderSettings | None"
) -> "SearchProvider":
    """Build the Azure AI Foundry web-search provider; requires ``AZURE_AI_PROJECT_API_KEY``."""
    from inqtrix.providers.azure_web_search import AzureFoundryWebSearch

    kwargs: dict[str, Any] = {
        "project_endpoint": _require(
            _sel(providers_cfg, "azure_ai_project_endpoint", ""),
            "AZURE_AI_PROJECT_ENDPOINT",
            "azure_foundry",
        ),
        "agent_name": _require(
            _sel(providers_cfg, "web_search_agent_name", ""),
            "WEB_SEARCH_AGENT_NAME",
            "azure_foundry",
        ),
        "timeout": settings.agent.search_timeout,
        "max_concurrency": _sel(
            providers_cfg,
            "azure_foundry_max_concurrency",
            _field_default("azure_foundry_max_concurrency"),
        ),
    }
    agent_version = _sel(providers_cfg, "web_search_agent_version", "")
    if agent_version:
        kwargs["agent_version"] = agent_version
    kwargs["api_key"] = _require(
        _sel(providers_cfg, "azure_ai_project_api_key", ""),
        "AZURE_AI_PROJECT_API_KEY",
        "azure_foundry",
    )
    kwargs.update(_extra_headers(providers_cfg, "search", "azure_foundry"))
    _warn_ignored(_sel(providers_cfg, "search_preset", ""), "INQTRIX_SEARCH_PRESET", "azure_foundry")
    _warn_ignored(
        _sel(providers_cfg, "search_instructions", ""),
        "INQTRIX_SEARCH_INSTRUCTIONS",
        "azure_foundry",
    )
    return AzureFoundryWebSearch(**kwargs)
