"""Checkpointer wiring for agent runs.

Checkpoints retain resumable messages, tool state and cumulative usage. The
kernel preserves product originals in the control store before clearing this
execution state; an archival failure must retain the checkpoint.

Explicit run deletion calls strict cache cleanup inside the run store's owner
and terminal-state gate, before removing the run anchor. A cache failure leaves
the anchor available for retry. Terminal runs cannot resume, so a retry remains
safe even if cache deletion succeeded before a metadata transaction failed.
Session aggregate deletion uses the same strict checkpointer operation.

Postgres deployments get the langgraph ``AsyncPostgresSaver`` on its OWN
psycopg ``AsyncConnectionPool`` (the checkpointer tables are library-owned via
``setup()``, deliberately NOT managed by Alembic — noted in migration 0030).
The saver binds the loop it is built on, so the process owner opens it on the
process loop before anything runs and closes it there. Until the kernel runs
on the loop, its threads use the saver's sync methods, which LangGraph hands
to that loop; on the loop thread itself a sync call would be refused or block
the loop, so none runs there.

The volatile escape (``INQTRIX_AGENT_ALLOW_VOLATILE``) uses langgraph's
``InMemorySaver``: interrupted runs then die with the process — the
container logs a WARNING and capabilities report ``agent.durable: false``
so nothing degrades silently.

Both savers load only LangGraph's safe types plus :data:`CHECKPOINT_TYPES`,
whatever ``LANGGRAPH_STRICT_MSGPACK`` says. Anything else loads as raw data,
is logged and counted, and the kernel stops a run whose checkpoint held it.
"""

from __future__ import annotations

import logging
import threading
from asyncio import sleep
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from inqtrix.harness.contracts.errors import CheckpointOrderUnsafe
from inqtrix.harness.contracts.ports import RunAttemptFenced, ensure_run_attempt
from inqtrix.harness.contracts.segments import CHECKPOINT_CLAIM, CheckpointClaim
from inqtrix.settings import DEFAULT_DATABASE_APP_ROLE

log = logging.getLogger(__name__)

_TICKS_PER_SECOND = 10_000_000  # UUID timestamps use 100 ns units.
_MAX_CLOCK_WAIT_SECONDS = 1

_ASYNCPG_ONLY_QUERY_PARAMS = frozenset(
    {
        "prepared_statement_cache_size",
        "statement_cache_size",
    }
)
"""URL query parameters only the asyncpg dialect understands. libpq
rejects unknown URI parameters outright ("invalid URI query parameter"),
so they must not survive the scheme swap. The bundled pgbouncer URL
appends ``prepared_statement_cache_size=0`` — asyncpg's transaction-
pooling mitigation; the psycopg pool gets the equivalent through its
``prepare_threshold=0`` connect kwarg instead."""


CHECKPOINT_TYPES: frozenset[tuple[str, str]] = frozenset()
"""Types beyond LangGraph's safe set (``SAFE_MSGPACK_TYPES``) a checkpoint may hold.

Empty: the kernel keeps plain data and LangChain messages in its state, and
every checkpoint its tests write and the stored ones read back with nothing
outside the safe set. The list is part of the workflow fingerprint; changing
it is a contract break."""

_blocked_types: ContextVar[list[tuple[str, str]] | None] = ContextVar(
    "inqtrix_blocked_checkpoint_types", default=None
)
_watch_lock = threading.Lock()
_watching = False


def _on_serde_event(event: Any) -> None:
    kind = event.get("kind")
    if kind not in ("msgpack_blocked", "msgpack_method_blocked"):
        return
    module, name = str(event.get("module", "")), str(event.get("name", ""))
    log.warning(
        "A checkpoint holds the type %r.%r outside the allowed list; it loads as raw data.",
        module,
        name,
    )
    from inqtrix.observability.metrics_defs import active_metrics

    metrics = active_metrics()
    if metrics is not None:
        metrics.count_blocked_checkpoint_type("method" if kind == "msgpack_method_blocked" else "type")
    collector = _blocked_types.get()
    if collector is not None:
        collector.append((module, name))


def checkpoint_serializer() -> Any:
    """The serializer of both savers: the safe types plus :data:`CHECKPOINT_TYPES`."""
    from langgraph.checkpoint.serde.event_hooks import register_serde_event_listener
    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

    global _watching
    with _watch_lock:
        if not _watching:
            register_serde_event_listener(_on_serde_event)
            _watching = True
    return JsonPlusSerializer(allowed_msgpack_modules=sorted(CHECKPOINT_TYPES))


@contextmanager
def blocked_checkpoint_types() -> Iterator[list[tuple[str, str]]]:
    """Collect the types a checkpoint load in this context left as raw data."""
    collector: list[tuple[str, str]] = []
    token = _blocked_types.set(collector)
    try:
        yield collector
    finally:
        _blocked_types.reset(token)


def _psycopg_conninfo(database_url: str) -> str:
    """Translate the app's SQLAlchemy/asyncpg URL into libpq conninfo.

    Swaps the dialect scheme and drops asyncpg-only query parameters;
    everything else (host, credentials, libpq parameters such as
    ``sslmode``) passes through unchanged. Without the drop, the first
    agent run on a pgbouncer-fronted deployment fails at pool open while
    the Agent Desk stays visible — the gate never connects.
    """
    conninfo = database_url.replace("postgresql+asyncpg://", "postgresql://")
    parts = urlsplit(conninfo)
    if not parts.query:
        return conninfo
    kept = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key not in _ASYNCPG_ONLY_QUERY_PARAMS
    ]
    return urlunsplit(parts._replace(query=urlencode(kept)))


def _has_thread(mode: str, never_claimed: bool) -> bool:
    """Whether a run of *mode* may have a checkpoint thread to delete.

    Every mode whose runs are or were agent runs keeps its threads deletable,
    retired modes included. A run that was never claimed has no thread.
    """
    from inqtrix.constants import AGENT_RUN_MODE_IDS

    return mode in AGENT_RUN_MODE_IDS and not never_claimed


def _cleanup_failed(exc: Exception) -> Exception:
    from inqtrix.exceptions import RunCleanupFailed

    log.warning("Run checkpoint cleanup failed; the run is retained (error_type=%s).", type(exc).__name__)
    return RunCleanupFailed("Run cleanup failed; the run is retained for retry.")


def cleanup_run_checkpoint(
    handle: "CheckpointerHandle | None",
    run_id: str,
    mode: str,
    *,
    never_claimed: bool = False,
) -> None:
    """Remove agent execution caches inside an already-authorized delete gate.

    The in-process run store's cleanup: sync like that store, which may run on
    the loop thread; its volatile saver needs no loop. A run that was never
    claimed needs no checkpoint store. Without the flag the run is taken as
    claimed: a caller that cannot tell deletes, or fails visibly.

    Raises:
        RunCleanupFailed: The thread of a claimed agent run could not be
            deleted; the run is retained for retry.
    """
    if not _has_thread(mode, never_claimed):
        return
    try:
        if handle is None:
            raise RuntimeError("Agent checkpoint store is unavailable.")
        handle.delete_thread_strict(run_id)
    except Exception as exc:
        raise _cleanup_failed(exc) from exc


async def acleanup_run_checkpoint(
    handle: "CheckpointerHandle | None",
    run_id: str,
    mode: str,
    *,
    never_claimed: bool = False,
) -> None:
    """:func:`cleanup_run_checkpoint` for the durable run store, awaited on the process loop.

    Raises:
        RunCleanupFailed: The thread of a claimed agent run could not be
            deleted; the run is retained for retry.
    """
    if not _has_thread(mode, never_claimed):
        return
    try:
        if handle is None:
            raise RuntimeError("Agent checkpoint store is unavailable.")
        await handle.adelete_thread_strict(run_id)
    except Exception as exc:
        raise _cleanup_failed(exc) from exc


@asynccontextmanager
async def _claimed_connection(pool: Any, app_role: str, config: dict[str, Any]) -> AsyncIterator[Any]:
    """Hold the run against takeover or deletion through this one saver write.

    Run rows are read as the restricted application role. The library then
    writes its own tables under the connection's original role. Both operations
    share the outer transaction, including when a pooler owns the connection.
    """
    from inqtrix.storage.db import TENANT_GUC, validate_tenant_scope

    values = config.get("configurable", {})
    claim = values.get(CHECKPOINT_CLAIM)
    if (not isinstance(claim, CheckpointClaim) or claim.run_id != values.get("thread_id")
            or type(claim.attempt) is not int or claim.attempt < 1 or not claim.tenant_id):
        raise RunAttemptFenced(expected_attempt=0, current_attempt=None, status="missing_claim")
    validate_tenant_scope(claim.tenant_id, app_role)
    async with pool.connection() as conn, conn.transaction():
        if app_role:
            # Capture before switching roles, even when the pool has a configured initial role.
            prior = await (await conn.execute("SELECT current_setting('role')")).fetchone()
            await conn.execute(
                "SELECT set_config('role', %s, true), set_config(%s, %s, true)",
                (app_role, TENANT_GUC, claim.tenant_id),
            )
        else:
            await conn.execute("SELECT set_config(%s, %s, true)", (TENANT_GUC, claim.tenant_id))
        row = await (await conn.execute(
            "SELECT status, attempt, cancel_requested FROM runs "
            "WHERE tenant_id = %s AND run_id = %s FOR SHARE",
            (claim.tenant_id, claim.run_id),
        )).fetchone()
        ensure_run_attempt(
            status=row[0] if row else None, attempt=row[1] if row else None,
            cancel_requested=bool(row and row[2]), expected_attempt=claim.attempt, stop_allowed=True,
        )
        if app_role:
            await conn.execute("SELECT set_config('role', %s, true)", (prior[0],))
        yield conn


class CheckpointerHandle:
    """The checkpointer of a process plus its cleanup surface.

    The volatile saver is built on first use. The Postgres saver is opened on
    the process loop (:meth:`aopen`) by the process owner before anything runs,
    and closed there (:meth:`aclose`).

    Attributes:
        durable: Whether checkpoints survive a process restart.
    """

    def __init__(
        self, *, database_url: str | None, max_connections: int = 4, app_role: str = DEFAULT_DATABASE_APP_ROLE
    ) -> None:
        self._app_role = app_role
        self._database_url = database_url
        self._lock = threading.Lock()
        self._saver: Any = None
        self._pool: Any = None
        self.durable = database_url is not None
        # Server connections this handle may hold
        # (INQTRIX_AGENT_CHECKPOINTER_POOL_SIZE). Its own pool, on its
        # own driver: no engine count and no engine disposal reaches it,
        # so the number has to be readable from outside to appear in the
        # process connection budget at all. No clamp here: the settings
        # path is ge=1-validated loudly, and the volatile path passes 0
        # deliberately -- an InMemorySaver holds no server connections.
        self.max_connections = int(max_connections)

    async def aopen(self, *, set_up: bool = True) -> None:
        """Build the Postgres saver on the running loop and, with *set_up*, its tables.

        The saver reads the running loop in its constructor, so a build on any
        other thread would fail. Building needs no connection; the table setup
        does, so a process whose database is not ready leaves the tables to an
        earlier start. The setup takes a short connection of its own, so the
        pool holds none until the saver is used. Idempotent; the volatile saver
        needs nothing here.
        """
        if self._database_url is None or self._saver is not None:
            return
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from psycopg_pool import AsyncConnectionPool

        # The app's asyncpg URL becomes libpq conninfo (scheme and
        # asyncpg-only parameters); the pool is the saver's own.
        conninfo = _psycopg_conninfo(self._database_url)
        pool = AsyncConnectionPool(
            conninfo,
            min_size=0,
            max_size=self.max_connections,
            open=False,
            kwargs={"autocommit": True, "prepare_threshold": 0},
        )
        await pool.open()
        app_role = self._app_role

        class RunSaver(AsyncPostgresSaver):
            """The shared reader and the two attempt-bound entry points for graph writes."""

            async def aput(self, config, checkpoint, metadata, new_versions):
                async with _claimed_connection(self.conn, app_role, config) as connection:
                    writer = AsyncPostgresSaver(connection, serde=self.serde)
                    return await writer.aput(config, checkpoint, metadata, new_versions)

            async def aput_writes(self, config, writes, task_id, task_path=""):
                async with _claimed_connection(self.conn, app_role, config) as connection:
                    writer = AsyncPostgresSaver(connection, serde=self.serde)
                    await writer.aput_writes(config, writes, task_id, task_path)

        saver = RunSaver(pool, serde=checkpoint_serializer())
        with self._lock:
            self._pool, self._saver = pool, saver
        if set_up:
            # The library's documented setup path. Through the pool, the setup
            # connection stayed there unused until the pool shrank it at its
            # second check after max_idle: some twenty minutes in a process
            # that may never use the saver again.
            async with AsyncPostgresSaver.from_conn_string(conninfo) as setup_saver:
                await setup_saver.setup()

    async def ensure_checkpoint_order(self, checkpoint_id: str) -> None:
        """Let this process's checkpoint clock pass its predecessor once, before resuming.

        The Postgres saver selects the greatest id and pages deltas below it.
        LangGraph generates UUID6 values with a process-local increasing timestamp.
        A new process must establish that floor before it can extend the thread.
        A random suffix alone cannot establish the order.
        """
        if not self.durable:
            return
        from langgraph.checkpoint.base.id import UUID, uuid6

        try:
            prior = UUID(checkpoint_id)
        except ValueError as exc:
            raise CheckpointOrderUnsafe() from exc
        if prior.version != 6 or str(prior) != checkpoint_id:
            raise CheckpointOrderUnsafe()
        ticks = prior.time - uuid6().time + 1
        if ticks <= 0:
            return
        if ticks > _MAX_CLOCK_WAIT_SECONDS * _TICKS_PER_SECOND:
            raise CheckpointOrderUnsafe()
        await sleep(ticks / _TICKS_PER_SECOND)
        if uuid6().time <= prior.time:
            raise CheckpointOrderUnsafe()

    def saver(self) -> Any:
        """The checkpointer instance; the volatile one is built on first use."""
        with self._lock:
            if self._saver is not None:
                return self._saver
            if self._database_url is not None:
                raise RuntimeError("The agent checkpointer was not opened on the process loop.")
            from langgraph.checkpoint.memory import InMemorySaver

            log.warning(
                "Agent runs use a VOLATILE checkpointer "
                "(INQTRIX_AGENT_ALLOW_VOLATILE); interrupted runs do not survive a "
                "restart."
            )
            self._saver = InMemorySaver(serde=checkpoint_serializer())
            return self._saver

    def delete_thread_strict(self, thread_id: str) -> None:
        """Delete one checkpoint lineage or raise so a durable saga can retry."""

        saver = self.saver()
        saver.delete_thread(thread_id)
        remaining = saver.get_tuple(
            {"configurable": {"thread_id": thread_id}}
        )
        if remaining is not None:
            raise RuntimeError("checkpoint lineage remains after deletion")

    async def adelete_thread_strict(self, thread_id: str) -> None:
        """:meth:`delete_thread_strict` on the process loop."""
        saver = self.saver()
        await saver.adelete_thread(thread_id)
        remaining = await saver.aget_tuple({"configurable": {"thread_id": thread_id}})
        if remaining is not None:
            raise RuntimeError("checkpoint lineage remains after deletion")

    async def aclose(self) -> None:
        """Close the pool on the loop it was opened on; idempotent."""
        with self._lock:
            pool, self._pool, self._saver = self._pool, None, None
        if pool is not None:
            await pool.close()


def build_checkpointer_handle(settings: Any) -> CheckpointerHandle | None:
    """Settings bridge deciding whether agent runs are set up on this server.

    Returns ``None`` when they are not: agent features switched off, the
    checkpointer libraries missing (the ``agent`` extra), or neither Postgres
    nor the volatile escape — the container surfaces that as
    ``features.agent_desk: false``, and the kernel does not register.
    """
    if not settings.agent_platform.enabled:
        log.info(
            "Agent runs disabled: INQTRIX_AGENT_ENABLED=false; "
            "features.agent_desk remains false."
        )
        return None
    if settings.storage.backend == "postgres" and settings.storage.database_url.strip():
        try:
            import langgraph.checkpoint.postgres.aio  # noqa: F401
            import psycopg_pool  # noqa: F401
        except ImportError:
            log.warning(
                "Agent runs disabled: the 'agent' extra is not installed (uv sync "
                "--extra agent); features.agent_desk remains false."
            )
            return None
        return CheckpointerHandle(
            app_role=settings.storage.app_role,
            database_url=settings.storage.database_url,
            max_connections=settings.agent_platform.checkpointer_pool_size,
        )
    if settings.agent_platform.allow_volatile:
        try:
            import langgraph.checkpoint.memory  # noqa: F401
        except ImportError:
            log.warning(
                "Agent runs disabled: langgraph checkpointer could not be "
                "imported; features.agent_desk remains false."
            )
            return None
        return CheckpointerHandle(database_url=None, max_connections=0)
    log.warning(
        "Agent runs disabled: no durable checkpointer because "
        "INQTRIX_STORAGE_BACKEND is not 'postgres' (or INQTRIX_DATABASE_URL is empty) "
        "and INQTRIX_AGENT_ALLOW_VOLATILE is false. Set "
        "INQTRIX_STORAGE_BACKEND=postgres or enable the volatile opt-in for Agent Desk;"
        " features.agent_desk remains false."
    )
    return None
