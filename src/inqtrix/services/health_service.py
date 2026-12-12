"""Health and model-listing payload assembly.

The model names of every provider are reported by ``GET /v1/stacks``
(:mod:`inqtrix.server.stacks`); ``/health`` reports liveness and the
providers' readiness only.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from inqtrix.core.constants import MODEL_NAME
from inqtrix.legal import ai_disclosure_metadata, legal_metadata
from inqtrix.version import __display_version__
from inqtrix.runtime_logging import unwrap_provider
from inqtrix.settings import AgentSettings, Settings

if TYPE_CHECKING:
    from inqtrix.auth.principal import AuthProvider
    from inqtrix.providers.base import ProviderContext

log = logging.getLogger(__name__)



def provider_ready(provider: object, *, label: str) -> bool:
    """Probe the provider's ``is_available`` hook without raising."""
    try:
        checker = getattr(provider, "is_available", None)
        return bool(checker()) if callable(checker) else False
    except Exception as exc:  # noqa: BLE001 — health probes must not crash the endpoint
        log.warning(
            "Health check for %s failed (error_type=%s)",
            label,
            type(exc).__name__,
        )
        return False


class HealthService:
    """Build the ``/health`` and ``/v1/models`` payloads.

    Args:
        providers: The default provider bundle whose identity and
            readiness the health payload reports.
        settings: Root settings (report profile and risk threshold).
        auth_provider: The active auth provider; drives the
            ``auth_required`` flag and the additive ``auth_mode``
            field.
        stacks: Optional multi-stack registry, used to resolve the
            default stack's agent settings for the payload.
        default_stack: Name of the default stack when *stacks* is set.
    """

    def __init__(
        self,
        *,
        providers: "ProviderContext",
        settings: Settings,
        auth_provider: "AuthProvider",
        stacks: dict[str, Any] | None = None,
        default_stack: str = "",
    ) -> None:
        self._providers = providers
        self._settings = settings
        self._auth_provider = auth_provider
        self._stacks = stacks or {}
        self._default_stack = default_stack

    # -- helpers ----------------------------------------------------------- #

    def _health_agent_settings(self) -> AgentSettings:
        if self._stacks and self._default_stack in self._stacks:
            stack_bundle = self._stacks[self._default_stack]
            stack_settings = getattr(stack_bundle, "agent_settings", None)
            if stack_settings is not None:
                return stack_settings
        return self._settings.agent

    # -- payloads ----------------------------------------------------------- #

    def health_payload(self) -> tuple[int, dict[str, Any]]:
        """Build the liveness payload and its HTTP status code."""
        llm_label = type(unwrap_provider(self._providers.llm)).__name__
        search_label = type(unwrap_provider(self._providers.search)).__name__
        llm_ready = provider_ready(self._providers.llm, label=llm_label)
        search_ready = provider_ready(self._providers.search, label=search_label)
        status_code = 200 if llm_ready and search_ready else 503
        active_agent_settings = self._health_agent_settings()
        payload = {
            "status": "ok" if status_code == 200 else "degraded",
            "llm": {
                "provider": llm_label,
                "status": "ready" if llm_ready else "unavailable",
            },
            "search": {
                "provider": search_label,
                "status": "ready" if search_ready else "unavailable",
            },
            "testing_mode": active_agent_settings.testing_mode,
            "report_profile": str(active_agent_settings.report_profile),
            "high_risk_score_threshold": active_agent_settings.high_risk_score_threshold,
            "model_tier": active_agent_settings.model_tier,
            "auth_required": self._auth_provider.mode != "none",
            "auth_mode": self._auth_provider.mode,
            "version": __display_version__,
            "legal": legal_metadata(),
            "ai_disclosure": ai_disclosure_metadata(),
        }
        return status_code, payload

    @staticmethod
    def models_payload() -> dict[str, Any]:
        """Build the OpenAI-compatible ``/v1/models`` listing."""
        return {
            "object": "list",
            "data": [
                {
                    "id": MODEL_NAME,
                    "object": "model",
                    "created": 0,
                    "owned_by": "inqtrix",
                }
            ],
        }
