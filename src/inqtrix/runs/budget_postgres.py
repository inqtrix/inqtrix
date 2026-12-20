"""Persist the harness's segment transitions in the run's deployment tenant."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from inqtrix.harness.contracts.budget import (
    BudgetAccount, BudgetExtension, BudgetLimits, BudgetMeter, RootBudget, SegmentLease, SegmentSettlement, UsageReceipt,
)
from inqtrix.harness.contracts.ports import BudgetTransitions, RunAttemptFenced
from inqtrix.quota.models import QuotaSubject, current_period_start, segment_charges
from inqtrix.runs.records import RunStatus, TERMINAL_RUN_STATUSES, WAITING_RUN_STATUSES
from inqtrix.storage.budget_orm import run_budget_accounts as accounts
from inqtrix.storage.db import tenant_session
from inqtrix.storage.identity_orm import users
from inqtrix.storage.quota_postgres import add_usage_once_in
from inqtrix.storage.runs_orm import runs


def _account(row: Mapping[str, Any]) -> BudgetAccount:
    """Load the held amounts with their owner, without reconstructing any lost measurements."""
    lease = row["leased"]
    if lease is not None:
        lease = SegmentLease(
            run_id=row["run_id"], segment_id=row["lease_segment_id"], attempt=row["lease_attempt"], **lease,
        )
    children = row["children_carved"]
    spent = row["committed"]
    return BudgetAccount(
        run_id=row["run_id"], root_run_id=row["root_run_id"], tier=row["tier"], limits=row["limits"],
        parent_run_id=row["parent_run_id"], depth=row["depth"], folded=row["status"] == "folded",
        children_carved=children.get("amounts", {}), carved_tokens=children.get("tokens", 0),
        children_started=row["children_started"], children_active=row["children_active"],
        lease=lease, committed=spent["amounts"], held=spent.get("held", {}), lost_token_bounds=spent["lost_token_bounds"],
        unallocated_tokens=spent["unallocated_tokens"], last_settlement=row["last_settlement"],
        unknown_calls=row["unknown_calls"], unknown_leases=row["unknown_leases"], cost_known=row["cost_known"],
        human_waits_open=row["human_waits_open"], human_wait_since=row["human_wait_since"],
        deadline_at=row["deadline_at"], hard_deadline_at=row["hard_deadline_at"],
    )


def _committed(account: BudgetAccount) -> dict[str, Any]:
    return {
        "amounts": dict(account.committed), "held": dict(account.held),
        "lost_token_bounds": dict(account.lost_token_bounds),
        "unallocated_tokens": account.unallocated_tokens,
    }


def _changes(account: BudgetAccount) -> dict[str, Any]:
    lease = account.lease
    last = account.last_settlement
    return {
        "status": "folded" if account.folded else "open",
        "children_carved": (
            {"amounts": dict(account.children_carved), "tokens": account.carved_tokens}
            if account.children_carved else {}
        ),
        "children_started": account.children_started,
        "children_active": account.children_active,
        "committed": _committed(account),
        "leased": lease.model_dump(mode="json", include={"amounts", "total_tokens"}) if lease else None,
        "lease_segment_id": lease.segment_id if lease else None,
        "lease_attempt": lease.attempt if lease else None,
        "last_settlement": last.model_dump(mode="json") if last else None,
        "unknown_calls": account.unknown_calls,
        "unknown_leases": account.unknown_leases,
        "cost_known": account.cost_known,
        "deadline_at": account.deadline_at,
        "hard_deadline_at": account.hard_deadline_at,
    }


async def insert_root(db: AsyncSession, tenant_id: str, run_id: str, budget: RootBudget) -> BudgetAccount:
    """Create the account in the caller's run-admission transaction."""
    account = budget.account(run_id)
    await db.execute(accounts.insert().values(
        tenant_id=tenant_id, run_id=run_id, root_run_id=run_id, tier=account.tier,
        limits=account.limits.model_dump(mode="json"),
    ))
    return account


async def _write_tree(db: AsyncSession, tenant_id: str, changes: Mapping[str, BudgetAccount]) -> None:
    for rid, account in changes.items():
        await db.execute(update(accounts).where(
            accounts.c.tenant_id == tenant_id, accounts.c.run_id == rid,
        ).values(**_changes(account)))


async def change_human_wait(
    db: AsyncSession, tenant_id: str, transitions: BudgetTransitions, run_id: str, now: float, *, entering: bool, budget_extension: BudgetExtension | None,
) -> None:
    """The run path is locked. Only the root account changes, in this same transaction."""
    member = accounts.alias()
    root = select(member.c.root_run_id).where(
        member.c.tenant_id == tenant_id, member.c.run_id == run_id,
    ).scalar_subquery()
    row = (await db.execute(select(accounts).where(
        accounts.c.tenant_id == tenant_id, accounts.c.run_id == root,
    ).with_for_update())).mappings().one_or_none()
    if row is not None:
        clock = transitions.human_wait(_account(row), entering, now, budget_extension)
        await db.execute(update(accounts).where(
            accounts.c.tenant_id == tenant_id, accounts.c.run_id == clock.run_id,
        ).values(
            **({"limits": clock.limits.model_dump(mode="json")} if budget_extension is not None else {}),
            human_waits_open=clock.human_waits_open, human_wait_since=clock.human_wait_since,
            deadline_at=clock.deadline_at, hard_deadline_at=clock.hard_deadline_at,
        ))


async def insert_child(
    db: AsyncSession, tenant_id: str, transitions: BudgetTransitions, root_id: str, parent_id: str,
    child_id: str, batch_size: int,
) -> None:
    """The parent run lock and origin check precede allocation in the same transaction."""
    rows = (await db.execute(select(accounts).where(
        accounts.c.tenant_id == tenant_id, accounts.c.run_id.in_((root_id, parent_id)),
    ).order_by(accounts.c.depth).with_for_update())).mappings()
    changes = transitions.open_child({row["run_id"]: _account(row) for row in rows}, parent_id, child_id, batch_size)
    child = changes.pop(child_id)
    await _write_tree(db, tenant_id, changes)
    await db.execute(accounts.insert().values(
        tenant_id=tenant_id, run_id=child_id, root_run_id=child.root_run_id, parent_run_id=parent_id,
        depth=child.depth, tier=child.tier, limits=child.limits.model_dump(mode="json"),
    ))


async def end_budget(
    db: AsyncSession, tenant_id: str, transitions: BudgetTransitions, run_id: str,
) -> list[tuple[BudgetAccount, str, dict[str, Any] | None]]:
    """Fold the locked lineage and return changed live ancestors for the same transaction."""
    path = select(accounts.c.run_id, accounts.c.parent_run_id).where(
        accounts.c.tenant_id == tenant_id, accounts.c.run_id == run_id,
    ).cte(recursive=True)
    path = path.union_all(select(accounts.c.run_id, accounts.c.parent_run_id).where(
        accounts.c.tenant_id == tenant_id, accounts.c.run_id == path.c.parent_run_id,
    ))
    rows = (await db.execute(
        select(accounts, runs.c.status.label("run_status"), runs.c.snapshot["budget"].label("previous_budget"))
        .join(runs, (runs.c.run_id == accounts.c.run_id) & (runs.c.tenant_id == accounts.c.tenant_id))
        .where(accounts.c.tenant_id == tenant_id, accounts.c.run_id.in_(select(path.c.run_id)))
        .order_by(accounts.c.depth).with_for_update(of=accounts)
    )).mappings().all()
    if rows:
        ended = {row["run_id"] for row in rows if row["run_status"] in TERMINAL_RUN_STATUSES}
        changes = transitions.end_run({row["run_id"]: _account(row) for row in rows}, run_id, ended.__contains__)
        await _write_tree(db, tenant_id, changes)
        return [
            (changes[row["run_id"]], row["run_status"], row["previous_budget"]) for row in rows
            if row["run_id"] in changes and row["run_id"] not in ended
        ]
    return []


class PostgresBudgetLedger:
    """One short transaction per lease change or fold, using the process engine.

    The host supplies the same pure transitions as the memory store. No
    transaction remains open while the provider runs or a user decides.
    """

    def __init__(
        self, *, factory: async_sessionmaker[AsyncSession], tenant_id: str, app_role: str, transitions: BudgetTransitions,
        subject: QuotaSubject | None,
    ) -> None:
        if subject is not None and subject.tenant_id != tenant_id:
            raise ValueError("The quota subject and budget must share a tenant.")
        self._subject = subject
        self._factory = factory
        self._tenant = tenant_id
        self._role = app_role
        self._transitions = transitions

    def _session(self) -> AbstractAsyncContextManager[AsyncSession]:
        return tenant_session(self._factory, tenant_id=self._tenant, app_role=self._role)

    def _key(self, run_id: str):
        return (accounts.c.tenant_id == self._tenant) & (accounts.c.run_id == run_id)

    async def open_root_in(
        self, db: AsyncSession, run_id: str, tier: str, limits: BudgetLimits,
    ) -> BudgetAccount:
        """Insert in the same tenant transaction as run admission."""
        return await insert_root(db, self._tenant, run_id, RootBudget(tier=tier, limits=limits))

    async def open_root(self, run_id: str, tier: str, limits: BudgetLimits) -> BudgetAccount:
        async with self._session() as db:
            return await self.open_root_in(db, run_id, tier, limits)

    async def snapshot(self, run_id: str) -> BudgetAccount:
        async with self._session() as db:
            row = (await db.execute(select(accounts).where(self._key(run_id)))).mappings().one_or_none()
        if row is None:
            raise KeyError(run_id)
        return _account(row)

    async def _charge(self, db: AsyncSession, settlement: SegmentSettlement, now: float) -> None:
        subject = self._subject
        if subject is None or not (charges := segment_charges(settlement)):
            return
        # The original actor can have left the run while it was parked.
        # Serialize with erasure so a late fold cannot recreate deleted counters.
        actor = await db.scalar(select(users.c.id).where(
            users.c.tenant_id == self._tenant, users.c.id == subject.user_id,
            users.c.erasure_operation_id.is_(None),
        ).with_for_update(read=True))
        if actor is None:
            return
        window = current_period_start(now)
        for key, dimension, amount in charges:
            await add_usage_once_in(
                db, adjustment_id=key, tenant_id=self._tenant, subject_user_id=actor,
                dimension=dimension, period_start=window, amount=amount, now=now,
            )

    async def _change(
        self, run_id: str, segment_id: str, attempt: int, transition: Callable[[BudgetAccount], BudgetAccount],
        *, started_at: float | None = None, closed_at: float | None = None,
    ) -> BudgetAccount:
        async with self._session() as db:
            # Claims and terminal writes lock the run before the account. In
            # particular a takeover fences the old writer even before the
            # successor acquires its own lease.
            owner = (await db.execute(select(
                runs.c.attempt, runs.c.current_segment_id, runs.c.status,
            ).where(runs.c.tenant_id == self._tenant, runs.c.run_id == run_id).with_for_update())).one_or_none()
            # Parking precedes closing. A human response can even queue
            # the next segment before the old one has finished booking.
            # Only the leased owner may fold; nobody may grow that lease.
            if owner is None or owner.attempt != attempt or not (
                (owner.status == RunStatus.RUNNING and owner.current_segment_id == segment_id)
                or (closed_at is not None and (owner.status in WAITING_RUN_STATUSES or owner.status == RunStatus.QUEUED))
            ):
                raise RunAttemptFenced(
                    expected_attempt=attempt, current_attempt=owner.attempt if owner else None,
                    status=owner.status if owner else "missing",
                )
            row = (await db.execute(select(accounts).where(
                self._key(run_id), accounts.c.status == "open",
            ).with_for_update())).mappings().one_or_none()
            if row is None:
                raise KeyError(run_id)
            before = _account(row)
            after = transition(before)
            if after != before:
                values = _changes(after)
                if after.limits != before.limits:
                    values["limits"] = after.limits.model_dump(mode="json")
                if started_at is not None and row["started_at"] is None:
                    values["started_at"] = started_at
                await db.execute(update(accounts).where(self._key(run_id)).values(**values))
                if closed_at is not None:
                    assert after.last_settlement is not None
                    await self._charge(db, after.last_settlement, closed_at)
            if after.parent_run_id is not None and closed_at is None:
                # Read only on a child lease or extension. Never persist a copy of the root clock.
                clock = (await db.execute(select(
                    accounts.c.deadline_at, accounts.c.hard_deadline_at, accounts.c.human_wait_since,
                ).where(self._key(after.root_run_id)))).mappings().one()
                return after.model_copy(update=clock)
            return after

    async def lease_segment(
        self, run_id: str, segment_id: str, attempt: int, *, now: float, remaining_tokens: int | None = None,
    ) -> BudgetAccount:
        return await self._change(
            run_id, segment_id, attempt,
            lambda account: self._transitions.lease_segment(account, segment_id, attempt, now, remaining_tokens), started_at=now,
        )

    async def extend_lease(self, lease: SegmentLease, required: Mapping[BudgetMeter, int]) -> BudgetAccount:
        return await self._change(
            lease.run_id, lease.segment_id, lease.attempt,
            lambda account: self._transitions.extend_lease(account, lease, required),
        )

    async def fold_segment(
        self, lease: SegmentLease, receipts: Sequence[UsageReceipt], *, now: float,
    ) -> BudgetAccount:
        return await self._change(
            lease.run_id, lease.segment_id, lease.attempt,
            lambda account: self._transitions.fold_segment(account, lease, receipts), closed_at=now,
        )
