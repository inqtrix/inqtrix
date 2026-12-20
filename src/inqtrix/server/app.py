"""FastAPI application factory with optional Baukasten injection and lifespan."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import asynccontextmanager
from functools import partial
from typing import TYPE_CHECKING, Any, AsyncIterator, Awaitable

from fastapi import FastAPI, Request
from fastapi.telemetry import TelemetryConfig
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import IntegrityError

from inqtrix import aio
from inqtrix.auth.api_key import build_auth_provider
from inqtrix.storage.db import resolve_process_engine
from inqtrix.providers.base import ProviderContext
from inqtrix.server.body_models import install_body_schemas
from inqtrix.server.routes import create_router, register_routes
from inqtrix.server.security import make_cors_middleware_kwargs
from inqtrix.runtime_logging import unwrap_provider
from inqtrix.services.health_service import provider_ready
from inqtrix.settings import Settings
from inqtrix.strategies import StrategyContext, create_default_strategies, resolve_claim_extract_model

if TYPE_CHECKING:
    from inqtrix.auth.principal import AuthProvider
    from inqtrix.storage.object_store import ObjectStore

log = logging.getLogger(__name__)


def db_integrity_response(request: Request, exc: IntegrityError):
    """Map a DB constraint violation to a typed 4xx, or re-raise it.

    The app-wide Baukasten backstop (installed in both app factories by
    :func:`install_db_integrity_handler`) so
    a concurrent-write race in ANY store degrades gracefully and visibly
    instead of as an opaque 500 with a stack trace — without a
    flickenteppich of per-route try/except. Deliberately NARROW: only the
    two client-attributable SQLSTATEs are mapped; every other
    ``IntegrityError`` (check-constraint 23514, not-null 23502, a
    serialization failure, or a genuine data bug) is RE-RAISED so it
    still surfaces as a 500 with its traceback (No Silent Fallbacks —
    masking those behind a polite 409 would hide real faults). Routes
    that already catch their own domain conflicts (editor patches,
    artifact CAS, share) never let the ``IntegrityError`` escape and so
    never reach here. asyncpg exposes the SQLSTATE on ``exc.orig`` as
    ``.sqlstate`` (``.pgcode`` on the psycopg checkpointer path).
    """
    from inqtrix.services.request_parsing import error_response

    orig = getattr(exc, "orig", None)
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    log.warning(
        "Database integrity violation sqlstate=%s method=%s",
        code,
        request.method,
    )
    if code == "23505":  # unique_violation
        return error_response(
            409,
            "The record already exists or violates a uniqueness constraint.",
            "conflict",
        )
    if code == "23503":  # foreign_key_violation
        return error_response(
            400,
            "A referenced record is missing or invalid.",
            "invalid_request_error",
        )
    raise exc


def install_db_integrity_handler(app: FastAPI) -> None:
    """Answer a constraint violation of any route through :func:`db_integrity_response`.

    Every app factory installs it, so the single-stack and the multi-stack
    server answer the same write race alike.
    """

    @app.exception_handler(IntegrityError)
    async def _db_integrity_handler(request: Request, exc: IntegrityError):
        return db_integrity_response(request, exc)


_PLACEHOLDER_SECRET_MARKER = "CHANGE_ME"

FASTAPI_TELEMETRY: TelemetryConfig = {"tracing": False, "metrics": False, "logs": False}
"""FastAPI's own telemetry stays off in both servers.

From 0.165 on an app records spans, metrics and logs of every request by
itself once a tracer provider is set, which the observability setup does for
its own traces; that would add a second record of each request beside the
spans the tracing legend describes.
"""


def _placeholder_secret_fields(settings: Settings) -> list[str]:
    """Env names of secret settings still holding a ``CHANGE_ME`` placeholder.

    Returns the variable NAMES only, never the value. Lets the app factories
    warn loudly at startup so a placeholder secret (the values shipped in
    ``deploy/.env.stack.example``) cannot be deployed silently
    (no silent fallbacks).
    """
    candidates = {
        "INQTRIX_SESSION_SECRET": settings.auth.session_secret,
        "INQTRIX_PAT_PEPPER": settings.auth.pat_pepper,
        "INQTRIX_PSEUDONYM_PEPPER": settings.auth.pseudonym_pepper,
        "INQTRIX_SERVER_API_KEY": settings.server.api_key,
        "INQTRIX_DATABASE_URL": settings.storage.database_url,
        "INQTRIX_OIDC_CLIENT_SECRET": settings.auth.oidc_client_secret,
        "INQTRIX_GATEWAY_SHARED_SECRET": settings.auth.gateway_shared_secret,
        "INQTRIX_SCIM_TOKEN": settings.auth.scim_token,
    }
    return [
        name
        for name, value in candidates.items()
        if isinstance(value, str)
        and _PLACEHOLDER_SECRET_MARKER in value.upper()
    ]


@asynccontextmanager
async def process_loop_lifespan(settings: Settings) -> AsyncIterator[None]:
    """Make uvicorn's loop the process loop for as long as the app serves.

    Everything else in the lifespan may hand work to a lane, so this comes first
    and ends last, whatever startup does.
    """
    loop = asyncio.get_running_loop()
    aio.configure_loop(
        loop,
        blocking_workers=settings.queue.blocking_pool_size,
        provider_workers=settings.queue.provider_pool_size,
        # Threads start on demand. A queue leaves this process only the short sync
        # services of its requests; without one it runs the job bodies too.
        legacy_segment_workers=(
            (settings.server.run_max_concurrent or settings.server.max_concurrent)
            + settings.knowledge.reindex_max_concurrent
            + settings.server.deletion_max_concurrent
            + settings.server.upload_max_concurrent
            + settings.queue.blocking_pool_size
        ),
    )
    from inqtrix.server.container import provider_capacity

    try:
        async with provider_capacity(settings):
            yield
    finally:
        aio.close_loop(loop)


def job_stores(container: Any) -> list[Any]:
    """The stores of the four job kinds this process serves."""
    return [
        store
        for store in (
            getattr(container, "run_store", None),
            getattr(getattr(container, "indexing_service", None), "job_store", None),
            getattr(getattr(container, "asset_deletion_service", None), "operation_store", None),
            getattr(getattr(container, "upload_operation_service", None), "operations", None),
        )
        if store is not None
    ]


async def start_job_stores(container: Any) -> None:
    """Let each store settle what the previous process left behind.

    Without a queue worker the run store's restart sweep ends every open
    run an earlier process created, a parked one's included, whatever its
    workflow binding: none of them can go on, because their work lived in
    that process. With a queue worker the worker ends parked runs its
    binding no longer lets resume.
    """
    for store in job_stores(container):
        start = getattr(store, "astart", None)
        if start is not None:
            await start()


PERIODIC_SWEEPS = (
    "upload_reconciler",
    "indexing_auto_resumer",
    "run_retention_sweep",
    "run_recovery_sweep",
    "indexing_retention_sweep",
    "indexing_recovery_sweep",
)
"""What a serving process runs on a clock: upload recovery, the resume of
dependency pauses, and the sweeps of the job stores, whose retention and
recovery of lost executions no read runs."""


def start_periodic_sweeps(container: Any) -> None:
    """Start the sweeps whatever the state of the database.

    A database blip during boot must not disable them for the whole process
    lifetime: each pass degrades to a WARNING on storage errors and succeeds on
    its own once the database returns. Accepted trade-off: unlike the queue-mode
    worker, which fences every claim transaction on the schema head and re-runs
    the full database contract probe on a coalesced interval, a reconciler pass
    may resume previously accepted uploads while the boot contract check still
    fails against a DML-compatible schema.
    """
    for name in PERIODIC_SWEEPS:
        sweep = getattr(container, name, None)
        if sweep is not None:
            sweep.start()


async def close_periodic_sweeps(container: Any) -> None:
    """Stop the sweeps, before the stores they use; a pass gets a moment to finish."""
    for name in PERIODIC_SWEEPS:
        sweep = getattr(container, name, None)
        if sweep is not None:
            await sweep.aclose()


def _vector_write_slots(settings: Settings) -> int:
    """Jobs that may each hold a connection across a vector write here: with no queue, this process runs them."""
    if not settings.knowledge.enabled or settings.queue.backend == "valkey":
        return 0
    return settings.knowledge.reindex_max_concurrent + settings.server.deletion_max_concurrent


async def _close_at_shutdown(what: str, closing: Awaitable[Any]) -> None:
    """One failing close must not leave what comes after it running."""
    try:
        await closing
    except Exception as exc:  # noqa: BLE001 - shutdown goes on, visibly
        log.warning("Closing the %s failed at shutdown (error_type=%s).", what, type(exc).__name__)


async def close_job_store(store: Any) -> None:
    """Close one job store; an in-memory store has nothing to close."""
    close = getattr(store, "aclose", None)
    if close is not None:
        await close()


def warn_placeholder_secrets(settings: Settings) -> None:
    """Flag any secret still left at its CHANGE_ME placeholder.

    Both app factories call this: a placeholder secret is a silent insecurity,
    so it must be visible at startup. Names only, never the value.
    """
    placeholder_secrets = _placeholder_secret_fields(settings)
    if placeholder_secrets:
        log.warning(
            "INSECURE: %d secret(s) still hold a CHANGE_ME placeholder value "
            "(%s); set real secrets before production.",
            len(placeholder_secrets),
            ", ".join(placeholder_secrets),
        )


async def close_provider_clients(container: Any) -> None:
    """Close the HTTP clients the provider adapters built on this loop, once per adapter.

    The adapters of every stack are reached through their wrappers, embedding
    and reranking clients through the knowledge service; an adapter without loop-bound clients
    has nothing to close.
    """
    contexts = [getattr(container, "providers", None)]
    contexts += [
        getattr(bundle, "providers", None)
        for bundle in (getattr(container, "stacks", None) or {}).values()
    ]
    providers = [
        provider
        for context in contexts
        for provider in (getattr(context, "llm", None), getattr(context, "search", None))
    ]
    knowledge = getattr(getattr(container, "knowledge_service", None), "knowledge", None)
    providers.extend(getattr(knowledge, name, None) for name in ("embeddings", "reranker"))
    closed: set[int] = set()
    for provider in providers:
        adapter = unwrap_provider(provider)
        close = getattr(adapter, "aclose", None)
        if close is None or id(adapter) in closed:
            continue
        closed.add(id(adapter))
        await _close_at_shutdown(f"{type(adapter).__name__} client", close())


@asynccontextmanager
async def serving_lifespan(
    app: FastAPI,
    *,
    settings: Settings,
    starting: Callable[[], None],
    stopping: Callable[[], None],
) -> AsyncIterator[None]:
    """The lifespan of both app factories: the process loop around the application.

    *starting* and *stopping* write the factory's own status lines; startup and
    teardown are otherwise the same for every serving process.
    """
    async with process_loop_lifespan(settings), _application_lifespan(
        app, settings, starting=starting, stopping=stopping
    ):
        yield


@asynccontextmanager
async def _application_lifespan(
    app: FastAPI,
    settings: Settings,
    *,
    starting: Callable[[], None],
    stopping: Callable[[], None],
) -> AsyncIterator[None]:
    # Startup — the status line names what serves, so operators can confirm
    # the deployment took effect without grepping a separate log file. How
    # the process logs is the entry point's status line.
    starting()
    from inqtrix.services.system_runtime import database_runtime_contract_ready

    container = app.state.container
    database_ready = await database_runtime_contract_ready(container)
    app.state.database_contract_ready = database_ready
    checkpointer = getattr(container, "agent_checkpointer", None)
    if checkpointer is not None:
        # The saver binds this loop, and the stores' first retention pass may
        # delete threads. Without a ready database its tables stay unchecked.
        await checkpointer.aopen(set_up=database_ready)
    if database_ready:
        await start_job_stores(container)
    else:
        log.warning(
            "Database runtime contract is not ready; business routes "
            "remain gated until /readyz verifies the migrated schema "
            "and restricted application role."
        )
    if settings.storage.backend == "postgres":
        # The engines have been built by now, so the count comes from
        # what exists rather than from a list kept by hand.
        from inqtrix.storage.connection_budget import report_connection_budget

        await report_connection_budget(
            database_url=settings.storage.database_url,
            process_label="API process",
            pool_size=settings.storage.pool_size,
            pool_max_overflow=settings.storage.pool_max_overflow,
            # The agent checkpointer speaks a different driver and keeps
            # its own pool, so no engine count can see it.
            extra_connections=(
                checkpointer.max_connections if checkpointer is not None else 0
            ),
            extra_label="agent checkpointer",
            vector_write_slots=_vector_write_slots(settings),
        )
    if database_ready and settings.sharing.restrict_to_workspace_members:
        from inqtrix.services.workspace_administration import (
            ensure_workspace_share_reconciliation,
        )

        revoked = await ensure_workspace_share_reconciliation(
            app,
            getattr(container, "workspace_admin", None),
            tenant_id="default",
        )
        if revoked:
            log.warning(
                "Workspace-Share-Reconciliation revoked %d invalid "
                "active share(s) before readiness.",
                revoked,
            )
        else:
            log.info("Workspace-Share-Reconciliation completed without changes.")
    start_periodic_sweeps(container)
    # A channel across processes reads the wakes of the others on this loop;
    # the channel of one process has nothing to start.
    start_live_channel = getattr(getattr(container, "live_channel", None), "start", None)
    if start_live_channel is not None:
        start_live_channel()
    from inqtrix.usage.recorder import active_usage_recorder

    started_usage_recorder = active_usage_recorder()
    if started_usage_recorder is not None:
        started_usage_recorder.start()
    try:
        yield
    finally:
        stopping()
        # Flush the last span batch before the process dies — the
        # documented span-loss window of BatchSpanProcessor.
        from inqtrix.observability.otel import shutdown_tracing

        await aio.run_blocking(shutdown_tracing)
        container = getattr(app.state, "container", None)
        await _close_at_shutdown("periodic sweeps", close_periodic_sweeps(container))
        # Closing waits for the store's segments, and those need this loop to
        # finish.
        for store in job_stores(container):
            await _close_at_shutdown("job store", close_job_store(store))
        # The end of a segment may outlive it: its thread closes after the
        # terminal write, and the checkpointer below must still be open.
        from inqtrix.services.run_service import drain_segment_rest

        await _close_at_shutdown("segment rest", drain_segment_rest())
        # The last commits of the segments have published their wakes by now.
        close_live_channel = getattr(getattr(container, "live_channel", None), "aclose", None)
        if close_live_channel is not None:
            await _close_at_shutdown("live channel", close_live_channel())
        # Usage-ledger recorder: flush the remaining rows.
        from inqtrix.usage.recorder import set_active_usage_recorder

        usage_recorder = active_usage_recorder()
        if usage_recorder is not None:
            await _close_at_shutdown("usage ledger", usage_recorder.aclose())
            set_active_usage_recorder(None)
        collaboration_service = getattr(container, "editor_collaboration_service", None)
        if collaboration_service is not None:
            await _close_at_shutdown("collaboration service", collaboration_service.aclose())
        # The auth provider releases the HTTP clients of its identity
        # provider; they reopen on use if the lifespan starts again.
        close_auth = getattr(getattr(container, "auth_provider", None), "aclose", None)
        if close_auth is not None:
            await _close_at_shutdown("auth provider", close_auth())
        # No segment runs any more, so no provider call needs its client.
        await close_provider_clients(container)
        # Everything that used the engine has stopped by now.
        engine = getattr(container, "database_engine", None)
        if engine is not None:
            await _close_at_shutdown("database engine", engine.dispose())
        # The agent checkpointer holds its own psycopg pool, which no
        # engine disposal reaches; it closes on the loop it opened on.
        checkpointer = getattr(container, "agent_checkpointer", None)
        if checkpointer is not None:
            await _close_at_shutdown("agent checkpointer", checkpointer.aclose())
        # Last: request code still unwinding above may hand work to a
        # lane, and a closed executor would reject it. Nothing here
        # depends on the lanes, so releasing them at the end is free.
        lanes = getattr(container, "execution_lanes", None)
        if lanes is not None:
            lanes.close()


def create_app(
    *,
    settings: Settings | None = None,
    providers: ProviderContext | None = None,
    strategies: StrategyContext | None = None,
    auth_provider: "AuthProvider | None" = None,
    object_store_impl: "ObjectStore | None" = None,
) -> FastAPI:
    """Build the Inqtrix FastAPI app with optional Baukasten injection.

    Resolution order (precedence high → low):

    1. ``providers`` injected (Baukasten mode) — when supplied, no
       stack is built from the profiles for the LLM/search slot,
       and the caller is fully responsible for provider construction.
       This is the path used by the ``examples/webserver_stacks/*.py``
       scripts.
    2. Explicit ``settings`` without ``providers`` — one stack per
       provider ``INQTRIX_LLM_PROVIDERS`` lists, built from the supplied
       settings; the start fails when none is listed.
    3. Pure env-var configuration via ``Settings()`` as the final fallback.

    ``strategies`` is optional in every mode; when ``None``,
    :func:`inqtrix.strategies.create_default_strategies` is invoked with
    the resolved LLM provider so existing default heuristics stay intact.

    Args:
        settings: Pre-built :class:`Settings`. When ``None``, env
            resolution via :class:`Settings` applies.
        providers: Pre-built :class:`ProviderContext`. When supplied,
            the injected providers are used verbatim (Baukasten injection).
        strategies: Pre-built :class:`StrategyContext`. When ``None``,
            defaults are derived from the resolved LLM provider.

    Returns:
        A fully-wired :class:`FastAPI` instance with all routes
        registered, an ASGI ``lifespan`` context attached for startup
        health-probe and shutdown logging, and the OpenAPI document
        served only with ``INQTRIX_ENABLE_OPENAPI``; it describes the
        typed request bodies (:func:`~inqtrix.server.body_models.install_body_schemas`).

    Example:
        Library / env-only mode (current default ``python -m inqtrix``)::

            from inqtrix.server import create_app
            app = create_app()

        Baukasten injection from a webserver-stack example::

            from inqtrix import AnthropicLLM, PerplexitySearch
            from inqtrix.providers.base import ProviderContext
            from inqtrix.server import create_app
            from inqtrix.settings import Settings

            providers = ProviderContext(
                llm=AnthropicLLM(api_key="...", default_model="claude-sonnet-4-6"),
                search=PerplexitySearch(api_key="..."),
            )
            app = create_app(settings=Settings(), providers=providers)
    """
    if providers is not None:
        if settings is None:
            settings = Settings()
    elif settings is not None:
        pass
    else:
        settings = Settings()

    # Install the instance-wide pseudonym key so every subject reference
    # in logs (and later traces/audit correlation) is stable across the
    # API server, the workers, and restarts. An empty pepper keeps the
    # historical per-process references and logs one WARNING.
    from inqtrix.auth.log_redaction import configure_stable_pseudonyms
    configure_stable_pseudonyms(settings.auth.pseudonym_pepper)

    # Tracing (INQTRIX_TRACING): off by default; local/file/otlp install
    # the process-global tracer provider (idempotent across create_app
    # calls; a missing extra degrades loudly to off).
    from inqtrix.observability.otel import setup_tracing
    setup_tracing(settings, service_role="api")

    # Resolve providers — injected wins over env-driven defaults.
    stacks: dict[str, Any] | None = None
    default_stack = ""
    if providers is None:
        from inqtrix.server.stacks import stacks_from_settings

        # Each listed provider is a stack; the default stack's providers and
        # strategies serve what no request routes to a stack.
        stacks, default_stack = stacks_from_settings(settings)
        providers = stacks[default_stack].providers
        if strategies is None:
            strategies = stacks[default_stack].strategies
    else:
        # Injected providers get the SAME instrumentation as built ones:
        # observability that depends on how a provider was constructed
        # is observability an operator cannot rely on. The wrappers are
        # idempotent, so an already-wrapped context passes through.
        from inqtrix.providers import instrument_providers

        providers = instrument_providers(providers, settings)

    # Resolve strategies — injected wins, otherwise defaults from LLM.
    # The claim_extract_model is resolved Constructor-First from the provider's
    # own models attribute.
    if strategies is None:
        strategies = create_default_strategies(
            settings.agent,
            llm=providers.llm,
            claim_extract_model=resolve_claim_extract_model(providers.llm),
            claim_extract_timeout=settings.agent.claim_extract_timeout,
        )

    # Lazy semaphore (event loop may not exist yet)
    _semaphore: asyncio.Semaphore | None = None

    def semaphore_factory() -> asyncio.Semaphore:
        nonlocal _semaphore
        if _semaphore is None:
            _semaphore = asyncio.Semaphore(settings.server.max_concurrent)
        return _semaphore


    # Run-store selection (memory default, durable opt-in) happens in
    # the container's build_run_store bridge so the Postgres backends
    # share one engine; nothing is built here.

    # Resolve opt-in security layers (all default to disabled). The auth
    # provider honours INQTRIX_AUTH_MODE with explicit-wins semantics and
    # raises at startup on contradictory configuration instead of guessing.
    # An injected auth provider wins over env-driven mode resolution — the
    # replacement seam for a custom AuthProvider (no need to edit the
    # build_auth_provider dispatch). See how-to/writing-a-custom-auth-provider.
    auth_provider = auth_provider or build_auth_provider(settings)
    database_engine = resolve_process_engine(auth_provider, settings.storage)
    warn_placeholder_secrets(settings)
    cors_kwargs = make_cors_middleware_kwargs(settings.server)
    api_key_active = auth_provider.mode == "apikey"
    cors_active = cors_kwargs is not None

    llm_label = type(unwrap_provider(providers.llm)).__name__
    search_label = type(unwrap_provider(providers.search)).__name__

    def _log_starting() -> None:
        # Provider identity, reachability and the behavioural envelope.
        log.info(
            "Inqtrix server starting | llm=%s ready=%s | search=%s ready=%s "
            "| report_profile=%s | max_concurrent=%d | run_max_concurrent=%d "
            "| run_queue_max_size=%d | run_completed_ttl_seconds=%d "
            "| api_key_gate=%s | auth_mode=%s | cors=%s",
            llm_label,
            provider_ready(providers.llm, label=llm_label),
            search_label,
            provider_ready(providers.search, label=search_label),
            settings.agent.report_profile,
            settings.server.max_concurrent,
            settings.server.run_max_concurrent or settings.server.max_concurrent,
            settings.server.run_queue_max_size,
            settings.server.run_completed_ttl_seconds,
            "on" if api_key_active else "off",
            auth_provider.mode,
            "on" if cors_active else "off",
        )

    def _log_stopping() -> None:
        log.info("Inqtrix server stopping | llm=%s | search=%s", llm_label, search_label)

    # Usage ledger: the provider wrappers feed llm_usage rows through the
    # process recorder; the lifespan finally closes it. Installed BEFORE the
    # routes, because the usage read surface resolves the recorder while it
    # is being built — a dependency created after its consumer silently
    # leaves that surface unmounted.
    from inqtrix.usage.recorder import install_usage_recorder

    install_usage_recorder(settings, engine=database_engine)

    # Fresh router per create_app() call to avoid duplicate route handlers
    app_router = create_router()

    container = register_routes(
        app_router,
        providers=providers,
        strategies=strategies,
        settings=settings,
        semaphore_factory=semaphore_factory,
        auth_provider=auth_provider,
        stacks=stacks,
        default_stack=default_stack,
        object_store_impl=object_store_impl,
        database_engine=database_engine,
    )
    # The stack list is the one source of model data. Injected providers are listed
    # as one stack, ``default``; their requests keep the single-stack path.
    from inqtrix.server.stacks import StackBundle, mount_stack_discovery

    mount_stack_discovery(
        app_router,
        stacks=stacks if stacks is not None else {"default": StackBundle(providers=providers, strategies=strategies)},
        default_stack=default_stack if stacks is not None else "default",
        settings=settings,
    )

    enable_openapi = settings.server.enable_openapi
    app = FastAPI(
        title="Inqtrix Research Agent",
        docs_url="/docs" if enable_openapi else None,
        redoc_url="/redoc" if enable_openapi else None,
        openapi_url="/openapi.json" if enable_openapi else None,
        lifespan=partial(
            serving_lifespan, settings=settings, starting=_log_starting, stopping=_log_stopping
        ),
        telemetry=FASTAPI_TELEMETRY,
    )
    if cors_kwargs is not None:
        app.add_middleware(CORSMiddleware, **cors_kwargs)

    install_db_integrity_handler(app)
    app.include_router(app_router)
    install_body_schemas(app)
    app.state.container = container

    from inqtrix.auth.principal_generation import (
        install_principal_generation_error_handler,
    )

    install_principal_generation_error_handler(app)

    from inqtrix.server.database_gate import install_database_contract_gate

    install_database_contract_gate(app, container=container)

    from inqtrix.server.metrics import setup_metrics

    setup_metrics(app, container=container, settings=settings)

    # Registered LAST: Starlette inserts each middleware in front of the
    # previous ones, so the last one added runs outermost. The request id
    # then wraps every other middleware, including the database gate's
    # 503, and its context reset is the final thing that runs. The
    # proxy-hops policy is the SAME one the login throttle trusts (XFF
    # from the right).
    from inqtrix.server.request_context import RequestContextMiddleware

    app.add_middleware(
        RequestContextMiddleware,
        trusted_proxy_hops=settings.auth.trusted_proxy_hops,
    )

    return app
