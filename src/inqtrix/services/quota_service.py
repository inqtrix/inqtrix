"""Quota enforcement service — admission, recording, and the UI view.

Constructor-first, injected into the cost-incurring surfaces by the
container for metered users. Authorization stays
in the AuthorizationService; this service answers a different question —
how much, not who.

A native root books its run unit in the queue transaction through
``run_quota``. Other costs have separate admission and accounting:
  * ``check`` runs BEFORE the cost in the async request layer and
    raises :class:`QuotaExceeded` (HTTP 429) when the action would
    cross the user's effective limit.
  * ``record`` books the actual cost AFTER the fact. Most surfaces are
    synchronous-in-an-async-route and record inline. Native runs charge
    the current actor once, together with the segment settlement.

Unscoped principals (anonymous/static) are never metered: every entry
resolves them to ``None`` and short-circuits, so existing deployments
stay byte-identical even where no user identity is available.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Sequence

from inqtrix import aio
from inqtrix.auth.log_redaction import pseudonymous_log_reference
from inqtrix.quota.memory import MemoryQuotaStore
from inqtrix.quota.models import (
    DEFAULT_USER_ID,
    STOCK_PERIOD,
    DimensionUsage,
    QuotaDimension,
    QuotaExceeded,
    QuotaSubject,
    RunQuota,
    StockLifecycleState,
    current_period_start,
    effective_limit,
    period_end,
)

if TYPE_CHECKING:
    from inqtrix.auth.principal import Principal
    from inqtrix.quota.ports import QuotaStore
    from inqtrix.settings import QuotaSettings

log = logging.getLogger(__name__)

_UNSCOPED_KINDS = frozenset({"anonymous", "static"})

#: dimension -> (QuotaSettings default field, ceiling field)
_ENV_FIELDS: dict[QuotaDimension, tuple[str, str]] = {
    QuotaDimension.RUNS: ("runs_default", "runs_max"),
    QuotaDimension.LLM_TOKENS: ("llm_tokens_default", "llm_tokens_max"),
    QuotaDimension.EMBEDDING_TOKENS: (
        "embedding_tokens_default",
        "embedding_tokens_max",
    ),
    QuotaDimension.STORED_BYTES: (
        "stored_bytes_default",
        "stored_bytes_max",
    ),
}


def _active_period(dimension: QuotaDimension, now: float) -> float:
    return STOCK_PERIOD if dimension.is_stock else current_period_start(now)


class QuotaService:
    """Per-user usage admission + accounting over a :class:`QuotaStore`."""

    def __init__(
        self,
        *,
        store: "QuotaStore",
        settings: "QuotaSettings",
        clock=None,
    ) -> None:
        self._store = store
        self._settings = settings
        # Injectable clock keeps the month-window tests deterministic.
        self._clock = clock

    # -- quota-account resolution ---------------------------------------- #

    def subject_for(self, principal: "Principal | None") -> QuotaSubject | None:
        """The canonical quota account, or ``None`` when exempt.

        Anonymous/static principals (and a missing principal) are never
        metered — the single bypass site for the whole service.
        """
        if principal is None or principal.kind in _UNSCOPED_KINDS:
            return None
        if principal.user_id is None:
            return None
        return QuotaSubject(tenant_id=principal.tenant_id, user_id=principal.user_id)

    def _now(self) -> float:
        import time

        return self._clock() if self._clock is not None else time.time()

    def _env(self, dimension: QuotaDimension) -> tuple[int, int]:
        default_field, ceiling_field = _ENV_FIELDS[dimension]
        return (
            int(getattr(self._settings, default_field)),
            int(getattr(self._settings, ceiling_field)),
        )

    def _resolve_limit(
        self,
        dimension: QuotaDimension,
        limits: dict[uuid.UUID | None, dict[QuotaDimension, int]],
        user_id: uuid.UUID,
    ) -> int | None:
        env_default, env_ceiling = self._env(dimension)
        return effective_limit(
            override=limits.get(user_id, {}).get(dimension),
            tenant_default=limits.get(DEFAULT_USER_ID, {}).get(dimension),
            env_default=env_default,
            env_ceiling=env_ceiling,
        )

    # -- admission + accounting ------------------------------------------ #

    async def check(
        self,
        principal: "Principal | None",
        dimension: QuotaDimension,
        amount: int = 1,
    ) -> int | None:
        """Check admission and return the unspent allowance from the same read.

        Raise :class:`QuotaExceeded` if *amount* would exceed the limit.
        An exempt principal or an unlimited dimension returns ``None``.
        """
        subject = self.subject_for(principal)
        if subject is None:
            return
        now = self._now()
        usage, limits = await self._store.read_usage_with_limits(
            tenant_id=subject.tenant_id,
            subject_user_ids=[subject.user_id],
            limit_subject_user_ids=[subject.user_id, DEFAULT_USER_ID],
            dimensions=[dimension],
            now=now,
        )
        return self._check_amount(subject, now, dimension, usage[subject.user_id][dimension], limits, amount)

    def memory_segment_charge(self, subject: QuotaSubject):
        """Bind the in-process quota counters to the actor starting this execution."""
        from functools import partial

        if not isinstance(self._store, MemoryQuotaStore):
            raise TypeError("In-process run accounting requires the in-process quota store.")
        return partial(self._store.charge_segment, subject)

    def run_quota(self, principal: "Principal | None") -> RunQuota | None:
        """Bind the account and month once. The submitting store supplies the actual counts."""
        subject = self.subject_for(principal)
        if subject is None:
            return None
        now = self._now()

        def check(used: int, limits: dict[uuid.UUID | None, dict[QuotaDimension, int]]) -> None:
            self._check_amount(subject, now, QuotaDimension.RUNS, used, limits, 1)

        local = self._store.admit_run if isinstance(self._store, MemoryQuotaStore) else None
        return RunQuota(subject, now, check, local)

    def _check_amount(
        self, subject: QuotaSubject, now: float, dimension: QuotaDimension, used: int,
        limits: dict[uuid.UUID | None, dict[QuotaDimension, int]], amount: int,
    ) -> int | None:
        limit = self._resolve_limit(dimension, limits, subject.user_id)
        if limit is not None and used + amount > limit:
            # No silent fallbacks: every block is
            # visible in the log, at parity with the per-run token-budget
            # abort. The actor is a process-local pseudonym, never a UUID.
            log.warning(
                "Quota-Block: dimension=%s used=%d limit=%d actor_ref=%s",
                dimension.value,
                used,
                limit,
                pseudonymous_log_reference("usr", subject.user_id),
            )
            raise QuotaExceeded(
                dimension=dimension,
                limit=limit,
                used=used,
                reset_at=period_end(_active_period(dimension, now)),
            )
        return None if limit is None else limit - used

    async def record(
        self,
        principal: "Principal | None",
        dimension: QuotaDimension,
        amount: int,
    ) -> None:
        """Book *amount* against the caller's counter (no-op when
        exempt, or when *amount* is 0)."""
        subject = self.subject_for(principal)
        if subject is None or amount == 0:
            return
        await self._record_subject(subject, dimension, amount)

    async def record_for_subject(
        self,
        subject: QuotaSubject | None,
        dimension: QuotaDimension,
        amount: int,
    ) -> None:
        """Book *amount* against an EXPLICIT subject, not the caller.

        Used for stock attribution: stored bytes belong to a file's
        OWNER, so an upload charges and a delete frees the owner's
        counter even when a different member performs the delete. A
        negative *amount* releases stock (the store clamps at zero).
        No-op for a missing subject or a zero amount.
        """
        if subject is None or amount == 0:
            return
        await self._record_subject(subject, dimension, amount)

    async def record_for_subject_once(
        self,
        subject: QuotaSubject | None,
        dimension: QuotaDimension,
        amount: int,
        *,
        adjustment_id: str,
    ) -> None:
        """Apply a retry-safe lifecycle adjustment and propagate store failure.

        Durable upload, deletion, and indexing operations share an idempotency
        key with their aggregate or immutable revision so a crash between the
        receipt and terminal state cannot double-book usage.
        """

        if subject is None or amount == 0:
            return
        await self._store.add_usage_once(
            adjustment_id=adjustment_id,
            tenant_id=subject.tenant_id,
            subject_user_id=subject.user_id,
            dimension=dimension,
            period_start=_active_period(dimension, self._now()),
            amount=amount,
        )

    async def set_stock_for_subject(
        self,
        subject: QuotaSubject,
        dimension: QuotaDimension,
        *,
        stock_key: str,
        amount: int,
    ) -> StockLifecycleState:
        """Converge one live resource's contribution to a stock dimension."""

        return await self._store.reconcile_stock(
            stock_key=stock_key,
            tenant_id=subject.tenant_id,
            subject_user_id=subject.user_id,
            dimension=dimension,
            desired_amount=amount,
            tombstone=False,
        )

    async def tombstone_stock_for_subject(
        self,
        subject: QuotaSubject,
        dimension: QuotaDimension,
        *,
        stock_key: str,
    ) -> StockLifecycleState:
        """Release and permanently fence one resource stock lifecycle."""

        return await self._store.reconcile_stock(
            stock_key=stock_key,
            tenant_id=subject.tenant_id,
            subject_user_id=subject.user_id,
            dimension=dimension,
            desired_amount=0,
            tombstone=True,
        )

    async def stock_state(
        self,
        *,
        tenant_id: str,
        stock_key: str,
    ) -> StockLifecycleState | None:
        """Read the canonical resource-level truth for a stock key."""

        return await self._store.read_stock(
            stock_key=stock_key,
            tenant_id=tenant_id,
        )

    async def _record_subject(
        self, subject: QuotaSubject, dimension: QuotaDimension, amount: int
    ) -> None:
        """Book *amount* into the store as a NON-FATAL side-effect.

        Accounting must never destroy the primary result: a completed,
        already-paid-for run/answer is worth more than a precise counter.
        A store failure is therefore logged loudly (No Silent Fallbacks)
        and swallowed — an unrecorded spend is a recoverable gap; a lost
        result is not. Admission (:meth:`check`) still raises; only the
        post-hoc recording is best-effort.
        """
        try:
            await self._store.add_usage(
                tenant_id=subject.tenant_id,
                subject_user_id=subject.user_id,
                dimension=dimension,
                period_start=_active_period(dimension, self._now()),
                amount=amount,
            )
        except Exception as exc:  # noqa: BLE001 — recording is non-fatal
            log.warning(
                "Quota charge failed (consumption not charged): dimension=%s amount=%d "
                "actor_ref=%s error_type=%s",
                dimension.value,
                amount,
                pseudonymous_log_reference("usr", subject.user_id),
                type(exc).__name__,
            )

    async def record_subject(
        self, subject: QuotaSubject | None, dimension: QuotaDimension, amount: int
    ) -> None:
        """Book *amount* against *subject* on the process loop; the run segment's booking.

        No-op for an exempt subject or a zero amount. The store write
        logs failures without interrupting completed work. The blocking
        caller still needs a working bridge to the process loop.
        """
        if subject is None or amount == 0:
            return
        await self._record_subject(subject, dimension, amount)

    def record_blocking(
        self, subject: QuotaSubject | None, dimension: QuotaDimension, amount: int
    ) -> None:
        """:meth:`record_subject` from a thread that waits for the write on the process loop."""
        if subject is None or amount == 0:
            return
        aio.call_from_thread(self.record_subject(subject, dimension, amount))

    def record_blocking_once(
        self,
        subject: QuotaSubject | None,
        dimension: QuotaDimension,
        amount: int,
        *,
        adjustment_id: str,
    ) -> None:
        """Durably apply a retry-safe lifecycle adjustment.

        Unlike ordinary telemetry-style recording, this method propagates a
        store failure: the owning operation remains retryable until its work
        and quota receipt agree.
        """

        if subject is None or amount == 0:
            return

        async def _record() -> None:
            await self.record_for_subject_once(
                subject,
                dimension,
                amount,
                adjustment_id=adjustment_id,
            )

        aio.call_from_thread(_record())

    def tombstone_stock_blocking(
        self,
        subject: QuotaSubject,
        dimension: QuotaDimension,
        *,
        stock_key: str,
    ) -> StockLifecycleState:
        """Synchronous worker bridge for a durable stock tombstone."""

        return aio.call_from_thread(
            self.tombstone_stock_for_subject(
                subject,
                dimension,
                stock_key=stock_key,
            )
        )

    def stock_state_blocking(
        self,
        *,
        tenant_id: str,
        stock_key: str,
    ) -> StockLifecycleState | None:
        """Synchronous worker bridge for stock residual verification."""

        return aio.call_from_thread(self.stock_state(tenant_id=tenant_id, stock_key=stock_key))

    # -- the UI / admin view --------------------------------------------- #

    async def usage_for(
        self,
        subject: QuotaSubject,
        dimensions: Sequence[QuotaDimension] | None = None,
    ) -> list[DimensionUsage]:
        """Resolved usage per dimension for one subject (the meter +
        admin row source). One batched read regardless of dimension
        count."""
        dims = list(dimensions) if dimensions is not None else list(QuotaDimension)
        now = self._now()
        usage, limits = await self._store.read_usage_with_limits(
            tenant_id=subject.tenant_id,
            subject_user_ids=[subject.user_id],
            limit_subject_user_ids=[subject.user_id, DEFAULT_USER_ID],
            dimensions=dims,
            now=now,
        )
        return [
            DimensionUsage(
                dimension=dimension,
                used=usage[subject.user_id][dimension],
                limit=self._resolve_limit(dimension, limits, subject.user_id),
                period_start=_active_period(dimension, now),
            )
            for dimension in dims
        ]

    # -- the admin view + mutations -------------------------------------- #

    async def admin_snapshot(self, tenant_id: str) -> dict:
        """The full admin overview for one tenant.

        One snapshot the admin panel renders directly: the operator
        ceilings (read-only bounds) and env defaults per dimension, the
        admin-set tenant default ("for all"), and one row per metered
        user (those with usage or an override; users on the plain default
        need no row). Each user row carries, per dimension,
        the current usage, the raw per-user override (``None`` = none),
        and the resolved effective limit. One user enumeration plus one
        batched read (usage + limits) regardless of user count.

        The caller (the admin router) enriches users with display
        name/email; this service stays identity-agnostic.
        """
        dims = list(QuotaDimension)
        now = self._now()
        subs = await self._store.list_subjects(tenant_id=tenant_id)
        usage, limits = await self._store.read_usage_with_limits(
            tenant_id=tenant_id,
            subject_user_ids=subs,
            limit_subject_user_ids=[*subs, DEFAULT_USER_ID],
            dimensions=dims,
            now=now,
        )
        default_raw = limits.get(DEFAULT_USER_ID, {})
        env = {d: self._env(d) for d in dims}
        return {
            "dimensions": [d.value for d in dims],
            "stock_dimensions": [d.value for d in dims if d.is_stock],
            "ceilings": {d.value: env[d][1] for d in dims},
            "env_defaults": {d.value: env[d][0] for d in dims},
            "tenant_default": {d.value: default_raw.get(d) for d in dims},
            "subjects": [
                {
                    "user_id": sub,
                    "dimensions": {
                        d.value: {
                            "used": usage.get(sub, {}).get(d, 0),
                            "override": limits.get(sub, {}).get(d),
                            "limit": effective_limit(
                                override=limits.get(sub, {}).get(d),
                                tenant_default=default_raw.get(d),
                                env_default=env[d][0],
                                env_ceiling=env[d][1],
                            ),
                            "period_start": _active_period(d, now),
                        }
                        for d in dims
                    },
                }
                for sub in subs
            ],
        }

    async def set_limit_for(
        self,
        *,
        tenant_id: str,
        subject_user_id: uuid.UUID | None,
        dimension: QuotaDimension,
        value: int,
        set_by_user_id: uuid.UUID,
    ) -> None:
        """Upsert one limit (a per-user override, or the tenant default
        when *subject_user_id* is ``DEFAULT_USER_ID``). ``0`` is an explicit
        unlimited; the operator ceiling still clamps at read time."""
        await self._store.set_limit(
            tenant_id=tenant_id,
            subject_user_id=subject_user_id,
            dimension=dimension,
            value=value,
            set_by_user_id=set_by_user_id,
        )

    async def clear_limit_for(
        self,
        *,
        tenant_id: str,
        subject_user_id: uuid.UUID | None,
        dimension: QuotaDimension,
    ) -> None:
        """Drop one limit row so it falls back to the next layer."""
        await self._store.clear_limit(
            tenant_id=tenant_id,
            subject_user_id=subject_user_id,
            dimension=dimension,
        )

    async def reset_for(
        self,
        *,
        tenant_id: str,
        subject_user_id: uuid.UUID,
        dimension: QuotaDimension,
    ) -> None:
        """Zero one user's CURRENT-window flow usage (admin reset).

        Raises ``ValueError`` for a stock dimension (the store enforces
        it): stock is freed by deletion, never reset.
        """
        await self._store.reset_usage(
            tenant_id=tenant_id,
            subject_user_id=subject_user_id,
            dimension=dimension,
            now=self._now(),
        )
