"""Capability manifest endpoint: clients discover features, never hardcode.

Unauthenticated by design, like ``/health``, ``/v1/models``, and
``/v1/stacks``: the UI needs the manifest before
any credential prompt, and the payload exposes only feature/algorithm
identity — no secrets, no per-deployment internals beyond what
``/health`` already reveals.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter
from inqtrix.services.provider_budget import initial_wall_seconds
from inqtrix.services.session_titler import title_capability

from inqtrix.services.attached_report_resolver import (
    MAX_ATTACHED_REPORTS,
)
from inqtrix.agents.report_requirement import (
    MAX_COMPOSED_REQUIREMENT_CHARS,
    REPORT_GUIDANCE_MAX_CHARS,
    REPORT_RULE_IDS_MAX,
)
from inqtrix.auth.principal import COOKIE_SESSION_MODES
from inqtrix.agents.presets import tiers_manifest
from inqtrix.embedding_cards import build_embedding_catalog
from inqtrix.harness.contracts.events import EVENT_CONTRACT_VERSION
from inqtrix.knowledge.profiles import (
    EVIDENCE_K_MAX,
    KnowledgeProfile,
    build_profile_manifest,
)
from inqtrix.project.agent_inputs import MAX_INPUTS, MAX_INPUT_BYTES, MAX_INPUT_SOURCES, MAX_TOTAL_INPUT_BYTES
from inqtrix.providers.base import MAX_PROVIDER_ATTEMPTS
from inqtrix.services.request_parsing import (
    editor_wait_seconds,
    request_timeout_seconds,
    text_wait_seconds,
)
from inqtrix.services.system_runtime import (
    KNOWLEDGE_REASON_OPERATOR_DISABLED,
    knowledge_availability,
    runtime_feature_overrides,
    system_runtime_payload_checked,
)

if TYPE_CHECKING:
    from inqtrix.server.container import AppContainer


def _permission_mode_entry(mode: str, catalog: object) -> dict[str, object]:
    """What one autonomy mode gates, derived from the ENFORCING rules (:func:`inqtrix.harness.permission_mode_entry`).

    Raises:
        RuntimeError: There is no catalog; without it only the kernel's own two tools would be
            published as gated.
    """
    from inqtrix.harness import permission_mode_entry

    if catalog is None:
        raise RuntimeError("The published gates need the catalog that declares the model's tools.")
    return permission_mode_entry(mode, catalog)


def _tool_manifest(catalog: object) -> list[dict[str, object]]:
    """Every tool and operation as the interface reads them, from the catalog the kernel binds.

    Raises:
        RuntimeError: There is no catalog; without it only the kernel's own two tools
            would be published.
    """
    from inqtrix.harness import tool_manifest

    if catalog is None:
        raise RuntimeError("The published tools need the catalog that declares the model's tools.")
    return tool_manifest(catalog)


def _event_manifest(catalog: object) -> list[dict[str, object]]:
    """Every run event type of the harness and of every plugin, built here or not, as the interface reads them.

    Raises:
        RuntimeError: There is no catalog; without it a client would know no plugin's types.
    """
    if catalog is None:
        raise RuntimeError("The published event types need the catalog that declares every plugin.")
    return catalog.event_catalog().manifest()


def _streams(llm: object) -> bool:
    """Whether *llm* delivers a turn of its default model while the model writes; a provider without a stream does not."""
    supports_streaming = getattr(llm, "supports_streaming", None)
    return bool(supports_streaming()) if callable(supports_streaming) else False


def live_text_by_stack(container: object) -> dict[str, bool]:
    """Whether each stack shows an agent run's answer while its model writes it, by stack name.

    A run that names no stack runs on ``default``, the providers the server serves without a stack. A stack whose
    model delivers a turn only as a whole sends its text at the end of the turn: a client says so instead of waiting
    for live text that cannot come.
    """
    stacks = getattr(container, "stacks", None) or {}
    live = {name: _streams(bundle.providers.llm) for name, bundle in stacks.items()}
    live.setdefault("default", _streams(container.providers.llm))
    return live


def source_control(
    source_id: str,
    *,
    registered: bool,
    available: bool,
    reason_code: str | None,
) -> dict[str, object]:
    """One composer source control with an honest availability and reason.

    ``registered`` is the runtime registry (the capability exists);
    ``available``/``reason_code`` come from the source's own availability
    derivation (:func:`knowledge_availability` for project knowledge). A
    source is available only when both hold; otherwise ``reason_code``
    says why so the client can explain instead of hiding the control or,
    worse, advertising a dead one.
    """
    effective = registered and available
    reason = (
        None
        if effective
        else (reason_code or KNOWLEDGE_REASON_OPERATOR_DISABLED)
        if registered
        else KNOWLEDGE_REASON_OPERATOR_DISABLED
    )
    return {
        "id": source_id,
        "default": "available",
        "available": effective,
        "reason_code": reason,
    }


def build_router(container: "AppContainer") -> APIRouter:
    """Bind the capability manifest route against the container."""
    router = APIRouter()
    registry = container.registry
    settings = container.settings
    knowledge_service = container.knowledge_service

    @router.get("/v1/capabilities")
    async def capabilities():
        runtime = await system_runtime_payload_checked(container)
        feature_overrides = runtime_feature_overrides(runtime)
        knowledge_enabled = feature_overrides.get("knowledge", False)
        knowledge_available, knowledge_reason = await knowledge_availability(
            container, vector_store_available=knowledge_enabled
        )
        files_enabled = feature_overrides.get("files", False)
        capability_ids = (
            {spec.operation_id for spec in container.plugin_registry.operations()}
            if container.plugin_registry is not None
            else set()
        )
        instant_search = "web.search.instant"
        knowledge_search = "knowledge.search"
        web_source_available = instant_search in capability_ids
        knowledge_source_available = knowledge_search in capability_ids
        collaboration_service = container.editor_collaboration_service
        offered_autonomy_modes = (
            ("strict", "balanced", "autonomous")
            if settings.agent_platform.allow_autonomous
            else ("strict", "balanced")
        )
        sharing_settings = getattr(settings, "sharing", None)
        guest_link_settings = getattr(settings, "editor_guest_links", None)
        sharing_available = bool(container.share_service is not None)
        sharing_configured = bool(
            getattr(sharing_settings, "enabled", sharing_available)
        )
        collaboration_configured = bool(
            getattr(
                settings.collaboration,
                "enabled",
                collaboration_service is not None,
            )
        )
        collaboration_available = bool(
            collaboration_service is not None
            and await collaboration_service.service_available()
        )
        guest_links_configured = bool(
            getattr(guest_link_settings, "enabled", False)
        )
        guest_links_available = bool(
            getattr(container, "editor_guest_link_service", None) is not None
            and sharing_available
            and collaboration_available
        )

        def feature_status(
            *,
            configured: bool,
            available: bool,
            unavailable_reason: str,
        ) -> dict[str, object]:
            if available:
                return {
                    "configured": True,
                    "available": True,
                    "state": "enabled",
                    "reason_code": None,
                }
            return {
                "configured": configured,
                "available": False,
                "state": "degraded" if configured else "disabled",
                "reason_code": (
                    unavailable_reason if configured else "operator_disabled"
                ),
            }

        sharing_reason = (
            "auth_mode_unsupported"
            if getattr(
                getattr(container, "auth_provider", None),
                "mode",
                "none",
            )
            not in COOKIE_SESSION_MODES
            else "postgres_required"
            if settings.storage.backend != "postgres"
            else "service_unreachable"
        )
        collaboration_reason = (
            "postgres_required"
            if settings.storage.backend != "postgres"
            else "auth_mode_unsupported"
            if getattr(
                getattr(container, "auth_provider", None),
                "mode",
                "none",
            )
            not in COOKIE_SESSION_MODES
            else "service_unreachable"
        )
        guest_links_reason = (
            "sharing_required"
            if not sharing_available
            else "collaboration_required"
            if not collaboration_available
            else "https_required"
            if (
                not str(
                    getattr(settings.server, "public_base_url", "")
                ).lower().startswith("https://")
                # The explicit insecure-HTTP opt-in serves guest links
                # over http — reporting https_required then would make
                # the FE hide a feature the server actually provides.
                and not settings.editor_guest_links.allow_insecure_http
            )
            else "service_unreachable"
        )
        payload = {
            "session_titles": {
                "enabled": settings.server.session_titles_enabled,
                **title_capability(
                    container.providers.llm, enabled=settings.server.session_titles_enabled,
                ),
            },
            "algorithms": registry.manifest(),
            # The run event contract this server speaks. A client compares
            # it before it replays a run: the stream's live marker carries it
            # too, but only after the replay and never for a finished run.
            "event_contract_version": EVENT_CONTRACT_VERSION,
            # Every run event type, from the catalog the stores write against:
            # a client applies none it does not find here, and shows a type
            # it has no handler for as its entry presents it.
            "events": _event_manifest(container.tool_catalog),
            "features": {
                "knowledge": knowledge_enabled,
                "embedding_provider": feature_overrides.get(
                    "embedding_provider", knowledge_enabled
                ),
                "openapi": settings.server.enable_openapi,
                # Whether GET /v1/stacks exists. Every host with stacks mounts
                # it (the multi-stack factory, and the server with listed
                # LLM providers), so a browser that probes blindly guarantees one
                # 404 per page load in every single-stack deployment — and a
                # console with a guaranteed error in it stops being read.
                "multi_stack": getattr(container, "stacks", None) is not None,
                "files": files_enabled,
                # Server-side document parsing is pure MarkItDown CPU work with
                # no vector-store dependency, so it is advertised at the top
                # level (not inside the knowledge block) and stays available on
                # a transient vector-store outage. The browser gates its upload
                # parse on this; the GET /v1/files/{id}/text endpoint mirrors it.
                "document_parser": feature_overrides.get("document_parser", False),
                "sharing": sharing_available,
                # Browsers sync rules against this surface — only a
                # DURABLE store may advertise it (a volatile store
                # reads as "everything deleted" after a restart).
                "prompt_templates": (
                    container.prompt_template_service is not None
                    and container.prompt_template_service.durable
                ),
                # Skills follow the same durable-store rule.
                "skills": (
                    container.skill_service is not None
                    and container.skill_service.durable
                ),
                # Per-user quotas are enforced — the UI shows the meter
                # and (for owners) the admin panel only when this is on.
                "quota": container.quota_service is not None,
                # The project-persistence tier (chat/editor/assets/vector-index)
                # is server-durable — the frontend may move its local project
                # to the server only when this is on (a volatile store
                # would read as "everything deleted" after a restart, the
                # same rule as prompt_templates).
                "project_persistence": (
                    container.chat_history_service is not None
                    and container.chat_history_service.durable
                ),
                "collaboration": collaboration_available,
                "editor_guest_links": guest_links_available,
                "editor_guest_link_stats": bool(
                    guest_links_available
                    and bool(getattr(guest_link_settings, "stats_enabled", False))
                ),
                # The agent's operation tools come from the one plugin
                # catalog the kernel calls through. This is on when at least
                # one operation is registered.
                "agent_tools": bool(capability_ids),
                # The Agent Desk: agent runs are set up on this server (a
                # checkpoint store exists). It shows where it showed before
                # and names why it is blocked when the kernel is missing.
                "agent_desk": getattr(container, "agent_checkpointer", None) is not None,
                # The cognitive kernel is true only when the registration
                # gate passed (rollout switch AND
                # checkpointer AND native tool calling) — frontends
                # feature-detect mode=agent_kernel through this flag.
                "agent_kernel": "agent_kernel" in container.registry.ids(),
            },
            "collaboration": {
                "configured": collaboration_configured,
                "service_available": collaboration_available,
                "transport_path": "/collaboration",
                "protocol_version": settings.collaboration.protocol_version,
                "schema_version": settings.collaboration.schema_version,
                "mode": "single_replica",
            },
            "feature_status": {
                # Why knowledge is unavailable: switched off by the operator
                # or its store not answering -- a client names that reason
                # instead of offering anything it cannot back.
                "knowledge": feature_status(
                    configured=knowledge_service is not None,
                    available=knowledge_available,
                    unavailable_reason=knowledge_reason or "",
                ),
                "sharing": feature_status(
                    configured=sharing_configured,
                    available=sharing_available,
                    unavailable_reason=sharing_reason,
                ),
                "collaboration": feature_status(
                    configured=collaboration_configured,
                    available=collaboration_available,
                    unavailable_reason=collaboration_reason,
                ),
                "editor_guest_links": feature_status(
                    configured=guest_links_configured,
                    available=guest_links_available,
                    unavailable_reason=guest_links_reason,
                ),
                # Report the registration decision even when configuration enables the kernel.
                "agent_kernel": feature_status(
                    configured=bool(settings.agent_platform.kernel_enabled),
                    available="agent_kernel" in container.registry.ids(),
                    unavailable_reason=(
                        getattr(container, "kernel_gate_reason", "")
                        or "unknown"
                    ),
                ),
                "editor_guest_link_stats": feature_status(
                    configured=(
                        guest_links_configured
                        and bool(
                            getattr(guest_link_settings, "stats_enabled", False)
                        )
                    ),
                    available=bool(
                        guest_links_available
                        and bool(
                            getattr(guest_link_settings, "stats_enabled", False)
                        )
                    ),
                    unavailable_reason=(
                        "guest_links_required"
                        if not guest_links_available
                        else "operator_disabled"
                    ),
                ),
            },
            # The desk reads agent limits and vocabulary from this
            # contract instead of hardcoding them.
            "agent": {
                "budget": {
                    "max_cost_micros_per_run": settings.agent_platform.max_cost_micros_per_run,
                    "unpriced_exclusions": ["search", "embedding", "rerank"],
                    "initial_wall_seconds": initial_wall_seconds(settings.agent_platform.max_wall_seconds_per_run),
                    "max_wall_seconds_per_run": settings.agent_platform.max_wall_seconds_per_run,
                    "excludes_human_wait": True,
                },
                "autonomy_modes": list(offered_autonomy_modes),
                "default_autonomy": settings.agent_platform.default_autonomy,
                # The kernel once it actually registered, otherwise none: a
                # client that reads this field never submits a mode the server
                # would refuse; the kernel's reason stands under
                # feature_status.agent_kernel.
                "default_mode": (
                    "agent_kernel"
                    if "agent_kernel" in container.registry.ids()
                    else None
                ),
                # The composer renders the two-mode Ask/Auto presets
                # and maps them onto the
                # UNCHANGED wire vocabulary above. advanced_autonomy=True
                # republishes the legacy three-way control instead.
                "mode_presets": [
                    preset
                    for preset in (
                        {"id": "ask", "autonomy": "balanced"},
                        {"id": "auto", "autonomy": "autonomous"},
                    )
                    if preset["autonomy"] in offered_autonomy_modes
                ],
                "tiers": tiers_manifest(
                    container.tool_catalog, maximum=container.resolver.max_tier,
                    token_cap=settings.quota.max_tokens_per_run, cost_cap=settings.agent_platform.max_cost_micros_per_run,
                ),
                "default_tier": container.resolver.default_tier,
                "advanced_autonomy": (
                    settings.agent_platform.advanced_autonomy
                ),
                # Result requirement: published == enforced. The
                # composer renders THESE numbers instead of repeating
                # the server's constants, so a text the surface accepts
                # is never one the server refuses. ``max_rules`` counts
                # distinct rules;
                # ``max_composed_chars`` is the ceiling of the composed
                # block, checked against each template's published
                # ``composed_chars`` before the submit.
                "report_requirement": {
                    "max_chars": REPORT_GUIDANCE_MAX_CHARS,
                    "max_rules": REPORT_RULE_IDS_MAX,
                    "max_composed_chars": MAX_COMPOSED_REQUIREMENT_CHARS,
                },
                # Attached research reports: published == enforced,
                # so the composer disables the fourth chip instead of the
                # server refusing the submission afterwards.
                "inputs": {
                    "max_messages": MAX_INPUTS,
                    "max_message_bytes": MAX_INPUT_BYTES,
                    "max_total_bytes": MAX_TOTAL_INPUT_BYTES,
                    "max_sources": MAX_INPUT_SOURCES,
                    "max_followup_characters": settings.agent.max_question_length,
                },
                "attached_reports": {"max_reports": MAX_ATTACHED_REPORTS},
                "limits": {
                    "tokens": {
                        "enabled": settings.quota.max_tokens_per_run > 0,
                        "limit": max(0, settings.quota.max_tokens_per_run),
                        "ceiling": max(0, settings.quota.max_tokens_per_run),
                        "recoverable": False,
                        "extendable": False,
                        "reason": "operator_ceiling_exactly_once_required",
                    },
                    # The bounds of every document analysis, whoever runs
                    # it; the same settings the executor applies.
                    "document_analysis": {
                        "documents_per_analysis": settings.agent_platform.document_analysis_max_documents,
                        "document_windows_per_analysis": settings.agent_platform.document_analysis_max_windows,
                        "document_windows_per_run": settings.agent_platform.document_analysis_max_windows_per_run,
                    },
                    "research": {
                        "rounds": settings.agent.max_rounds,
                    },
                },
                "durable": settings.storage.backend == "postgres",
                # Every tool and operation the model's tools are made of, with how
                # the interface shows each; ``available`` says whether this server
                # built its plugin. A stored run's rows read their wording here
                # even where the plugin is not built.
                "tools": [
                    {**entry, "available": entry["id"] in capability_ids}
                    for entry in _tool_manifest(container.tool_catalog)
                ],
                # What each permission mode actually gates — generated
                # from the enforcing source (the operations' approval rules), so
                # published == enforced and the composer's run overview
                # cannot drift from the runtime or promise what the runtime
                # does not do.
                "permission_modes": {
                    mode: _permission_mode_entry(mode, container.tool_catalog)
                    for mode in offered_autonomy_modes
                },
                # Only skill limits are exposed here. The skill list itself
                # comes from the authenticated GET /v1/skills — this
                # endpoint is unauthenticated and must never leak
                # titles or labels.
                "skills": {
                    "max_attached": (
                        settings.agent_platform.skills_max_attached
                    ),
                    "disclosure_budget_chars": (
                        settings.agent_platform.skills_disclosure_budget_chars
                    ),
                },
                # The session knowledge switch: `knowledge_filters.scope =
                # "all"` is accepted and pinned to every collection the
                # caller may see (an unscoped principal keeps its tenant-wide
                # view). Older servers omit the flag.
                "knowledge_scope_all": True,
                # Whether a run on each stack shows its answer while the model
                # writes it; the desk says "without live text" where not.
                "live_text": live_text_by_stack(container),
                # Composer source controls.
                # Availability is derived from the SAME registries runtime
                # dispatch uses, so the desk never advertises a dead control.
                "source_controls": [
                    source_control(
                        "web",
                        registered=web_source_available,
                        available=True,
                        reason_code=None,
                    ),
                    # The registry says the tool exists; the shared
                    # derivation (service wired AND store answering) says
                    # whether it works — the same derivation the run
                    # admission applies, so the desk never advertises a
                    # control whose first use is refused.
                    source_control(
                        "knowledge",
                        registered=knowledge_source_available,
                        available=knowledge_available,
                        reason_code=knowledge_reason,
                    ),
                ],
            },
            # Effective HTTP wait deadlines (seconds) the browser must NOT
            # abort before. Derived from the SAME helpers the editor/text/chat
            # routes enforce, so the published value provably equals what
            # actually runs — the client derives its own AbortController
            # timeout from these instead of hardcoding one (which would
            # silently cap a raised server-side timeout). Plain integers from
            # non-secret settings, consistent with this endpoint's contract.
            "timeouts": {
                "editor_wait_seconds": editor_wait_seconds(settings.agent),
                "chat_wait_seconds": request_timeout_seconds(settings.agent),
                "text_wait_seconds": text_wait_seconds(settings.agent),
                "reasoning_operation_seconds": settings.agent.reasoning_timeout,
                "editor_operation_seconds": (
                    settings.agent.editor_assistant_timeout
                ),
                "search_operation_seconds": settings.agent.search_timeout,
                "claim_extract_operation_seconds": (
                    settings.agent.claim_extract_timeout
                ),
                "research_run_seconds": settings.agent.max_total_seconds,
                "max_attempts": MAX_PROVIDER_ATTEMPTS,
            },
        }
        if files_enabled:
            payload["files"] = {
                "max_file_bytes": settings.storage.max_file_bytes,
            }
        if knowledge_enabled:
            context = knowledge_service.knowledge
            payload["features"]["hybrid_retrieval"] = feature_overrides.get(
                "hybrid_retrieval", False
            )
            payload["features"]["reranker"] = feature_overrides.get(
                "reranker", False
            )
            payload["features"]["contextual_retrieval"] = (
                context.contextualizer is not None
            )
            embeddings = context.embeddings
            # The store's lexical-branch language is the single truth for both
            # the normalized mode (bm25/off) and the language code.
            sparse_language = getattr(context.store, "sparse_language", None)
            payload["knowledge"] = {
                "default_embedding_model": embeddings.default_model,
                "embedding_catalog": build_embedding_catalog(
                    embeddings.selectable_embedding_models
                    or [embeddings.default_model]
                ),
                "default_top_k": knowledge_service.knowledge.default_top_k,
                # Hard ceiling on the FINAL evidence count (``final_k``), so a
                # client can bound its ``final_k`` override field to the same
                # cap the algorithm clamps to.
                "evidence_k_max": EVIDENCE_K_MAX,
                # Keyword (BM25) retrieval is language-bound and never
                # cross-lingual; the cross-lingual lever is a multilingual
                # cross-encoder reranker. Static facts so the UI can show the
                # limitation honestly instead of silently expecting more.
                "sparse_mode": "bm25" if sparse_language is not None else "off",
                "sparse_language": sparse_language,
                "sparse_multilingual": False,
                "cross_lingual_recommendation": "reranker",
                # Configured vector backend NAME (e.g. "qdrant"), a
                # descriptive label for retrieval-source displays — not a
                # reachability claim (that stays with the system-runtime
                # probes).
                "vector_backend": settings.knowledge.vector_backend,
            }
            if container.knowledge_ceiling is not None:
                # The SAME ceiling instance the algorithm runs against
                # — the manifest must describe what would actually
                # execute, including operator degradation per profile.
                payload["knowledge"]["profiles"] = build_profile_manifest(
                    container.knowledge_ceiling
                )
                payload["knowledge"]["default_profile"] = (
                    KnowledgeProfile.STANDARD.value
                )
                payload["knowledge"]["reranker_provider"] = (
                    settings.knowledge.reranker_provider
                )
        return payload

    return router
