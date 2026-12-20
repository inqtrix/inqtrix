"""Run budgets. Only lease changes and the segment fold cross the storage boundary."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from uuid import uuid4

from inqtrix.harness.capacity import process_capacity
from inqtrix.harness.contracts.budget import (
    BudgetAccount, BudgetExtension, BudgetLimits, BudgetMeter, BudgetPurpose, BudgetView, MeterReading, Reservation, SegmentLease,
    SegmentSettlement, SettlementStatus, UsageReceipt, UsageStatus, current_budget_purpose,
)
from inqtrix.harness.contracts.errors import BudgetExhausted
from inqtrix.harness.contracts.model import counted_input_tokens
from inqtrix.harness.contracts.ports import BudgetLedgerPort, BudgetTransitions

_INPUT = BudgetMeter.INPUT_TOKENS
_OUTPUT = BudgetMeter.OUTPUT_TOKENS
_COST = BudgetMeter.COST_MICROS
_TIME = BudgetMeter.WALL_SECONDS
_TOKENS = (_INPUT, _OUTPUT)
_FINAL = {BudgetPurpose.ANSWER, BudgetPurpose.REVIEW, BudgetPurpose.JUDGE}
_AUXILIARY = {BudgetPurpose.RERANK, BudgetPurpose.EMBEDDING}
_CALL_METERS = (BudgetMeter.MODEL_CALLS, _INPUT, _OUTPUT, _COST, BudgetMeter.SEARCHES)
_FINALIZE_MARGIN_SECONDS = 30


@dataclass(frozen=True)
class PriceInput:
    """Full provider usage for the host's price function, including cache reads."""

    provider: str
    model: str | None
    purpose: BudgetPurpose
    prompt_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_creation_tokens: int | None = None


PriceFunction = Callable[[PriceInput], int | None]


def _tokens(amounts: Mapping[BudgetMeter, int]) -> int:
    return amounts.get(_INPUT, 0) + amounts.get(_OUTPUT, 0)


def _grant(available: int, required: int) -> int:
    """At least the required amount or a quarter of the free balance, rounded up."""
    return max(0, min(available, max(required, (available + 3) // 4)))


def _free(account: BudgetAccount, meter: BudgetMeter) -> int | None:
    limit = account.limits.limits.get(meter)
    if limit is None:
        return None
    return max(0, limit - account.committed.get(meter, 0) - account.lost_token_bounds.get(meter, 0)
               - account.children_carved.get(meter, 0))


def _free_tokens(account: BudgetAccount) -> int | None:
    limit = account.limits.total_tokens
    if limit is None:
        return None
    return max(0, limit - _tokens(account.committed) - account.unallocated_tokens - account.carved_tokens)


def lease_size(
    account: BudgetAccount, required: Mapping[BudgetMeter, int],
) -> tuple[dict[BudgetMeter, int], int | None]:
    """Grow only the scarce dimensions. An empty request on an open lease refreshes the clock."""
    lease = account.lease
    amounts = dict(lease.amounts) if lease else {}
    for meter in _CALL_METERS:
        free = _free(account, meter)
        if free is None:
            continue
        need = max(required.get(meter, 0), account.limits.reserve.get(meter, 0))
        held = amounts.get(meter, 0)
        if lease is None or need > held:
            amounts[meter] = held + _grant(free - held, need - held)
    total = _free_tokens(account)
    if total is not None:
        need = max(_tokens(required), _tokens(account.limits.reserve))
        held = (lease.total_tokens or 0) if lease else 0
        total = held + _grant(total - held, need - held) if lease is None or need > held else held
    return amounts, total


def _require_owner(account: BudgetAccount, lease: SegmentLease) -> None:
    if account.lease != lease:
        raise RuntimeError("The execution no longer owns this budget lease.")


def _settlement(lease: SegmentLease, receipts: Sequence[UsageReceipt] | None) -> SegmentSettlement:
    """Summarize measured amounts separately from the capacity held for missing data."""
    known: Counter[BudgetMeter] = Counter()
    held: Counter[BudgetMeter] = Counter()
    embeddings = 0
    if receipts is None:
        held.update(lease.amounts)
    else:
        for receipt in receipts:
            known.update(receipt.actual or {})
            held.update(receipt.charged)
            held.subtract(receipt.actual or {})
            embeddings += receipt.embedding_tokens
    return SegmentSettlement(
        run_id=lease.run_id, segment_id=lease.segment_id, attempt=lease.attempt,
        status=SettlementStatus.CHARGED_UNKNOWN if receipts is None else SettlementStatus.FOLDED,
        known=dict(known), unknown_charge=dict(+held),
        unallocated_tokens=(lease.total_tokens or 0) if receipts is None else 0,
        embedding_tokens=embeddings,
    )


def _finish(account: BudgetAccount, result: SegmentSettlement, *, unknown: int, priced: bool) -> BudgetAccount:
    lost = result.status is SettlementStatus.CHARGED_UNKNOWN
    held = Counter(result.unknown_charge)
    bounds = Counter(account.lost_token_bounds)
    if lost and account.limits.total_tokens is not None:
        # A joint grant is not the sum of its directional bounds. Keep each bound
        # for its own limit without reporting it as part of the measured split.
        for meter in _TOKENS:
            if meter in held:
                bounds[meter] += min(held.pop(meter), result.unallocated_tokens)
    return BudgetAccount.model_validate({
        **dict(account),
        "lease": None,
        "last_settlement": result,
        "committed": Counter(account.committed) + Counter(result.known) + held,
        "held": Counter(account.held) + held,
        "lost_token_bounds": bounds,
        "unallocated_tokens": account.unallocated_tokens + result.unallocated_tokens,
        "unknown_leases": account.unknown_leases + int(lost),
        "unknown_calls": account.unknown_calls + unknown,
        "cost_known": account.cost_known and priced,
    })


def lease_segment(
    account: BudgetAccount, segment_id: str, attempt: int, now: float, remaining_tokens: int | None = None,
) -> BudgetAccount:
    """Start the clock on the first claim. A takeover keeps its predecessor's identity."""
    if account.folded:
        raise RuntimeError("The budget account is closed.")
    last = account.last_settlement
    if last and attempt <= last.attempt:
        raise RuntimeError("The budget attempt has already ended.")
    if account.lease:
        if attempt <= account.lease.attempt:
            raise RuntimeError("The budget attempt is already leased.")
        account = _finish(account, _settlement(account.lease, None), unknown=0, priced=False)
    if account.parent_run_id is None and account.last_settlement is None:
        exploration = account.limits.exploration_seconds
        hard = account.limits.hard_wall_seconds
        initial = account.limits.limits.get(_TIME)
        if initial is not None:
            hard = initial if hard is None else min(hard, initial)
        account = account.model_copy(update=dict(
            deadline_at=None if exploration is None else now + exploration,
            hard_deadline_at=None if hard is None else now + hard,
        ))
    if remaining_tokens is not None and account.parent_run_id is None:
        # Past work is already in both the ledger and the monthly counter.
        # Apply the current actor's balance to future work only.
        limit = account.limits.total_tokens
        bound = _tokens(account.committed) + account.unallocated_tokens + remaining_tokens
        if limit is None or bound < limit:
            account = account.model_copy(update={"limits": account.limits.model_copy(update={"total_tokens": bound})})
    amounts, total = lease_size(account, {})
    lease = SegmentLease(
        run_id=account.run_id, segment_id=segment_id, attempt=attempt, amounts=amounts, total_tokens=total,
    )
    return account.model_copy(update={"lease": lease})


def extend_lease(account: BudgetAccount, lease: SegmentLease, required: Mapping[BudgetMeter, int]) -> BudgetAccount:
    _require_owner(account, lease)
    amounts, total = lease_size(account, required)
    updated = SegmentLease(
        run_id=lease.run_id, segment_id=lease.segment_id, attempt=lease.attempt, amounts=amounts, total_tokens=total,
    )
    return account.model_copy(update={"lease": updated})


def fold_segment(account: BudgetAccount, lease: SegmentLease, receipts: Sequence[UsageReceipt]) -> BudgetAccount:
    last = account.last_settlement
    if last and (last.run_id, last.segment_id, last.attempt) == (lease.run_id, lease.segment_id, lease.attempt):
        if last.status is SettlementStatus.FOLDED:
            if last != _settlement(lease, receipts):
                raise ValueError("The settlement conflicts with the stored execution.")
            return account
    _require_owner(account, lease)
    return _finish(
        account, _settlement(lease, receipts),
        unknown=sum(item.status is UsageStatus.UNKNOWN for item in receipts),
        priced=all(item.cost_known for item in receipts),
    )


def child_limits(parent: BudgetAccount, batch_size: int) -> BudgetLimits:
    """Divide sixty percent of uncommitted capacity among the assignments."""
    if batch_size < 1:
        raise ValueError("A delegation needs at least one assignment.")

    def share(free: int, leased: int, reserve: int) -> int:
        return max(0, free - leased - reserve) * 3 // (5 * batch_size)

    lease = parent.lease
    held = lease.amounts if lease else {}
    reserve = parent.limits.reserve
    limits = {
        meter: share(free, held.get(meter, 0), reserve.get(meter, 0))
        for meter in _CALL_METERS
        if (free := _free(parent, meter)) is not None
    }
    total = _free_tokens(parent)
    if total is not None:
        total = share(total, (lease.total_tokens or 0) if lease else 0, _tokens(reserve))
    return BudgetLimits(limits=limits, ceilings=limits, total_tokens=total)


def open_child(
    accounts: Mapping[str, BudgetAccount], parent_id: str, child_id: str, batch_size: int,
) -> dict[str, BudgetAccount]:
    """The host has resolved the origin key and holds the lineage until it publishes these rows."""
    parent = accounts[parent_id]
    root = accounts[parent.root_run_id]
    if parent.folded or root.folded or child_id in accounts:
        raise RuntimeError("The child cannot be attached to this account.")
    transfer = parent.parent_run_id is not None and not parent.children_carved
    active = root.children_active + (0 if transfer else 1)
    for meter, limit, required in (
        (BudgetMeter.CHILDREN, root.limits.limits.get(BudgetMeter.CHILDREN), root.children_started + 1),
        (BudgetMeter.CHILDREN_PARALLEL, root.limits.children_parallel, active),
        (BudgetMeter.DELEGATION_DEPTH, root.limits.delegation_depth, parent.depth + 1),
    ):
        if limit is not None and required > limit:
            raise BudgetExhausted(meter, limit, required)
    limits = child_limits(parent, batch_size)
    child = BudgetAccount(
        run_id=child_id, root_run_id=root.run_id, parent_run_id=parent_id, depth=parent.depth + 1,
        tier=root.tier, limits=limits,
    )
    carved = Counter(parent.children_carved)
    carved.update(limits.limits)
    carved[BudgetMeter.CHILDREN] += 1
    changes = {child_id: child, parent_id: BudgetAccount.model_validate({
        **dict(parent), "children_carved": carved, "carved_tokens": parent.carved_tokens + (limits.total_tokens or 0),
    })}
    changes[root.run_id] = changes.get(root.run_id, root).model_copy(update={
        "children_started": root.children_started + 1, "children_active": active,
    })
    return changes


def end_run(
    accounts: Mapping[str, BudgetAccount], run_id: str, terminal: Callable[[str], bool],
) -> dict[str, BudgetAccount]:
    """Return a finished branch once. A cancelled ancestor waits for its last descendant's spend."""
    current = accounts[run_id]
    if current.folded:
        return {}
    root = accounts[current.root_run_id]
    active = root.children_active
    changes: dict[str, BudgetAccount] = {}
    while True:
        if current.lease:
            current = _finish(current, _settlement(current.lease, None), unknown=0, priced=False)
            changes[current.run_id] = current
        if current.children_carved:
            break
        changes[current.run_id] = current.model_copy(update={"folded": True})
        if current.parent_run_id is None:
            break
        parent = accounts[current.parent_run_id]
        carved = Counter(parent.children_carved)
        carved.subtract(current.limits.limits)
        carved[BudgetMeter.CHILDREN] -= 1
        parent = BudgetAccount.model_validate({
            **dict(parent), "children_carved": {m: n for m, n in carved.items() if n},
            "carved_tokens": parent.carved_tokens - (current.limits.total_tokens or 0),
            "committed": Counter(parent.committed) + Counter(current.committed),
            "held": Counter(parent.held) + Counter(current.held),
            "lost_token_bounds": Counter(parent.lost_token_bounds) + Counter(current.lost_token_bounds),
            "unallocated_tokens": parent.unallocated_tokens + current.unallocated_tokens,
            "unknown_calls": parent.unknown_calls + current.unknown_calls,
            "unknown_leases": parent.unknown_leases + current.unknown_leases,
            "cost_known": parent.cost_known and current.cost_known,
        })
        changes[parent.run_id] = parent
        active -= 1
        if parent.parent_run_id and not parent.children_carved:
            active += 1
        if not terminal(parent.run_id):
            break
        current = parent
    if active != root.children_active:
        changes[root.run_id] = changes.get(root.run_id, root).model_copy(update={"children_active": active})
    return changes


def human_wait(root: BudgetAccount, entering: bool, now: float, extension: BudgetExtension | None = None) -> BudgetAccount:
    """Pause the tree once, from the first human wait to the last reply or cancellation."""
    count = root.human_waits_open
    if entering:
        return root.model_copy(update={
            "human_waits_open": count + 1, "human_wait_since": root.human_wait_since if count else now,
        })
    if not count or root.human_wait_since is None:
        raise RuntimeError("The tree has no open human wait.")
    if extension is not None:
        meter, target = extension
        current, ceiling = root.limits.extension_range(meter)
        if current is None or ceiling is None or not current < target <= ceiling:
            raise ValueError(f"Invalid extension for {meter}.")
        if meter == "tokens":
            limits = root.limits.model_copy(update={"run_token_ceiling": target, "total_tokens": target})
        else:
            limits = BudgetLimits.model_validate({**dict(root.limits), "limits": {**root.limits.limits, meter: target}})
        updates = {"limits": limits}
        if meter is _TIME:
            if root.hard_deadline_at is None:
                raise ValueError("The active clock has not started.")
            updates["hard_deadline_at"] = root.hard_deadline_at + (target - current)
        root = root.model_copy(update=updates)
    if count > 1:
        return root.model_copy(update={"human_waits_open": count - 1})
    return _clock_at(root, now).model_copy(update={"human_waits_open": 0, "human_wait_since": None})


def _clock_at(account: BudgetAccount, now: float) -> BudgetAccount:
    """Include the open interval only as far as this read, without moving the stored deadline."""
    if account.human_wait_since is None:
        return account
    delta = max(0.0, now - account.human_wait_since)
    return account.model_copy(update={
        "deadline_at": None if account.deadline_at is None else account.deadline_at + delta,
        "hard_deadline_at": None if account.hard_deadline_at is None else account.hard_deadline_at + delta,
    })


BUDGET_TRANSITIONS = BudgetTransitions(human_wait, open_child, end_run, lease_segment, extend_lease, fold_segment)


@dataclass(eq=False, slots=True)
class InMemoryBudgetLedger:
    """Segment views share the accounts, never the active actor's quota binding."""

    _accounts: dict[str, BudgetAccount] = field(default_factory=dict, repr=False)
    _charge: Callable[[SegmentSettlement, float], None] | None = field(default=None, repr=False)

    lock: AbstractContextManager = field(default_factory=nullcontext, repr=False)

    def for_segment(self, charge: Callable[[SegmentSettlement, float], None] | None) -> InMemoryBudgetLedger:
        """Bind the launching actor once, even if somebody else resumes before the fold."""
        return replace(self, _charge=charge)

    async def open_root(self, run_id: str, tier: str, limits: BudgetLimits) -> BudgetAccount:
        if run_id in self._accounts:
            raise ValueError("This run already has a budget account.")
        account = BudgetAccount(run_id=run_id, root_run_id=run_id, tier=tier, limits=limits)
        self._accounts[run_id] = account
        return account

    async def snapshot(self, run_id: str) -> BudgetAccount:
        return self._accounts[run_id]

    async def lease_segment(
        self, run_id: str, segment_id: str, attempt: int, *, now: float, remaining_tokens: int | None = None,
    ) -> BudgetAccount:
        with self.lock:
            account = lease_segment(self._accounts[run_id], segment_id, attempt, now, remaining_tokens)
            self._accounts[run_id] = account
            return self._with_tree_clock(account)

    async def extend_lease(self, lease: SegmentLease, required: Mapping[BudgetMeter, int]) -> BudgetAccount:
        with self.lock:
            account = extend_lease(self._accounts[lease.run_id], lease, required)
            self._accounts[lease.run_id] = account
            return self._with_tree_clock(account)

    def _with_tree_clock(self, account: BudgetAccount) -> BudgetAccount:
        if account.parent_run_id is None:
            return account
        root = self._accounts[account.root_run_id]
        return account.model_copy(update={
            "deadline_at": root.deadline_at, "hard_deadline_at": root.hard_deadline_at,
            "human_wait_since": root.human_wait_since,
        })

    async def fold_segment(
        self, lease: SegmentLease, receipts: Sequence[UsageReceipt], *, now: float,
    ) -> BudgetAccount:
        with self.lock:
            before = self._accounts[lease.run_id]
            account = fold_segment(before, lease, receipts)
            assert account.last_settlement is not None
            if account is not before:
                if self._charge is not None:
                    self._charge(account.last_settlement, now)
                self._accounts[lease.run_id] = account
            return account


def _validate_amounts(*values: int | None) -> None:
    if any(v is not None and (type(v) is not int or v < 0) for v in values):
        raise ValueError("Budget quantities must be nonnegative integers.")


def _cost(price_fn: PriceFunction | None, usage: PriceInput) -> int | None:
    cost = price_fn(usage) if price_fn else None
    _validate_amounts(cost)
    return cost


def _estimate(
    usage: PriceInput, price_fn: PriceFunction | None, *, fee: int | None, maximum: int | None,
    model_ceiling: int | None, money_limited: bool,
) -> dict[BudgetMeter, int]:
    purpose = usage.purpose
    amounts: dict[BudgetMeter, int] = {}
    if purpose not in _AUXILIARY:
        amounts[BudgetMeter.SEARCHES if purpose is BudgetPurpose.SEARCH else BudgetMeter.MODEL_CALLS] = 1
        amounts[_INPUT] = usage.prompt_tokens
        amounts[_OUTPUT] = usage.output_tokens
    if purpose is BudgetPurpose.SEARCH:
        # A hosted agent can spend much more than the tokens of the caller's query.
        if fee is None and model_ceiling is None and _cost(price_fn, usage) is None:
            return amounts
        if model_ceiling is None or (fee is not None and maximum is None):
            if money_limited:
                raise BudgetExhausted(_COST, None, 0, detail_code="price_unknown")
        if model_ceiling is not None or maximum is not None:
            amounts[_COST] = (model_ceiling or 0) + (fee or 0) * (maximum or 0)
    else:
        cost = _cost(price_fn, usage)
        if cost is not None:
            amounts[_COST] = cost
        elif money_limited and purpose not in _AUXILIARY:
            raise BudgetExhausted(_COST, None, 0, detail_code="price_unknown")
    return amounts


def charge_for(
    ticket: Reservation, price_fn: PriceFunction | None, *, input_tokens: int | None,
    output_tokens: int | None, sent: bool, cache_read_tokens: int, cache_creation_tokens: int | None,
    search_tool_calls: int | None, output_final: bool, response_model: str,
) -> UsageReceipt:
    """Retain measured components on partial replies, holding only the unknown remainder."""
    _validate_amounts(input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens, search_tool_calls)
    if cache_read_tokens + (cache_creation_tokens or 0) > (input_tokens or 0):
        raise ValueError("Cache reads and writes cannot exceed the full input.")
    model = response_model or ticket.model
    details = dict(
        reservation_id=ticket.reservation_id, purpose=ticket.purpose, provider=ticket.provider, model=model,
        cache_read_tokens=cache_read_tokens, cache_creation_tokens=cache_creation_tokens,
        search_tool_calls=search_tool_calls,
    )
    reported = any(v is not None for v in (input_tokens, output_tokens, search_tool_calls))
    if not sent and not reported:
        return UsageReceipt(**details, status=UsageStatus.RELEASED, actual=None, charged={}, cost_known=True)
    purpose = ticket.purpose
    auxiliary = purpose in _AUXILIARY
    complete = input_tokens is not None and (output_tokens is not None or auxiliary)
    usage = PriceInput(
        ticket.provider, model, purpose, input_tokens or 0, output_tokens or 0,
        cache_read_tokens, cache_creation_tokens,
    )
    actual: dict[BudgetMeter, int] = {}
    if reported and not auxiliary:
        actual[BudgetMeter.SEARCHES if purpose is BudgetPurpose.SEARCH else BudgetMeter.MODEL_CALLS] = 1
        if input_tokens is not None:
            actual[_INPUT] = counted_input_tokens(usage)
        if output_tokens is not None:
            actual[_OUTPUT] = output_tokens
    model_cost = _cost(price_fn, usage) if complete else None
    fee = ticket.search_fee_micros
    fee_known = fee is None or search_tool_calls is not None
    cost_known = model_cost is not None and fee_known and output_final
    if model_cost is not None or (fee is not None and search_tool_calls is not None):
        actual[_COST] = (model_cost or 0) + (fee or 0) * (search_tool_calls or 0)
    charged = {**ticket.amounts, **actual}
    if not cost_known and _COST in ticket.amounts:
        reserved_fee = (fee or 0) * (ticket.max_search_calls or 0)
        charged[_COST] = actual.get(_COST, 0)
        if model_cost is None:
            charged[_COST] += ticket.amounts[_COST] - reserved_fee
        if not fee_known:
            charged[_COST] += reserved_fee
    if not output_final:
        # The stream reported a cumulative lower bound before it broke.
        for meter in (_OUTPUT, _COST):
            if meter in ticket.amounts:
                charged[meter] = max(ticket.amounts[meter], charged[meter])
    unknown = not complete or not output_final or not fee_known or (_COST in ticket.amounts and not cost_known)
    return UsageReceipt(
        **details, status=UsageStatus.UNKNOWN if unknown else UsageStatus.KNOWN,
        actual=actual if reported else None, charged=charged, cost_known=cost_known,
        embedding_tokens=usage.prompt_tokens if purpose is BudgetPurpose.EMBEDDING else 0,
        over_reservation=any(value > ticket.amounts[m] for m, value in charged.items() if m in ticket.amounts),
    )


def admit(
    account: BudgetAccount, required: Mapping[BudgetMeter, int], *, now: float,
    exploring: bool, finalize_at: float | None,
) -> BudgetExhausted | None:
    """The candidate includes usage, outstanding requests and any protected reserve."""
    lease = account.lease
    if lease is None:
        raise RuntimeError("The account has no budget lease.")
    hard = account.hard_deadline_at
    if hard is not None and now >= hard:
        return BudgetExhausted(_TIME, hard, now)
    if exploring and finalize_at is not None and now >= finalize_at:
        return BudgetExhausted(_TIME, finalize_at, now, soft=True)
    return _amount_refusal(account, required, exploring, lease)


def _amount_refusal(
    account: BudgetAccount, required: Mapping[BudgetMeter, int], exploring: bool, lease: SegmentLease | None,
) -> BudgetExhausted | None:
    """Check a segment's lease or, before replenishment, the available account balance."""
    for meter, need in required.items():
        share = lease.amounts.get(meter) if lease else _free(account, meter)
        if share is not None and need > share:
            # A segment lease is only part of the allowance. An extension must
            # cover earlier segments and the work still held by children too.
            if meter is _COST:
                prior = account.committed.get(meter, 0) + account.children_carved.get(meter, 0)
                return BudgetExhausted(meter, account.limits.limits[meter], prior + need, soft=exploring)
            return BudgetExhausted(meter, share, need, soft=exploring)
    total = lease.total_tokens if lease else _free_tokens(account)
    if total is not None and _tokens(required) > total:
        prior = _tokens(account.committed) + account.unallocated_tokens + account.carved_tokens
        return BudgetExhausted(_INPUT, account.limits.total_tokens, prior + _tokens(required), soft=exploring)
    return None


class AccountGuard:
    """One leased segment on the process loop. Only replenishment can suspend admission."""

    def __init__(
        self, ledger: BudgetLedgerPort, account: BudgetAccount, *, clock: Callable[[], float],
        reasoning_timeout: float | None, price_fn: PriceFunction | None,
    ) -> None:
        self._ledger = ledger
        self._account = _clock_at(account, clock())
        self._loop = asyncio.get_running_loop()
        self.capacity = process_capacity()
        self.indexing = False
        self._extend = asyncio.Lock()
        self._clock = clock
        self._margin = 0 if reasoning_timeout is None else reasoning_timeout + _FINALIZE_MARGIN_SECONDS
        self._price = price_fn
        self._pending: dict[str, Reservation] = {}
        self._waiters: dict[str, asyncio.Task] = {}
        self._drained: asyncio.Event | None = None
        self._spent: Counter[BudgetMeter] = Counter()
        self._reserved: Counter[BudgetMeter] = Counter()
        self._held: Counter[BudgetMeter] = Counter()
        self._unknown = 0
        self._priced = True
        self._receipts: list[UsageReceipt] = []
        self._over: BudgetMeter | None = None
        self._warned_unattributed = False
        self._closed = False

    @classmethod
    async def start(
        cls, ledger: BudgetLedgerPort, run_id: str, segment_id: str, attempt: int, *,
        clock: Callable[[], float] = time.time, reasoning_timeout: float | None = 0,
        price_fn: PriceFunction | None = None, remaining_tokens: int | None = None,
    ) -> AccountGuard:
        account = await ledger.lease_segment(run_id, segment_id, attempt, now=clock(), remaining_tokens=remaining_tokens)
        return cls(ledger, account, clock=clock, reasoning_timeout=reasoning_timeout, price_fn=price_fn)

    @property
    def limits(self) -> BudgetLimits:
        return self._account.limits

    def remaining_seconds(self, *, exploring: bool = False) -> float | None:
        """Time available to an admitted attempt, fixed when the transport takes its deadline."""
        deadline = self.finalize_at() if exploring else self._account.hard_deadline_at
        return None if deadline is None else max(0.0, deadline - self._clock())

    @property
    def limits_generation(self) -> bool:
        """Immutable settings, also read while preparing a route on an executor thread."""
        limits = self._account.limits
        return limits.total_tokens is not None or any(
            limits.limits.get(m) is not None for m in (_OUTPUT, _COST)
        )

    @property
    def lease(self) -> SegmentLease:
        lease = self._account.lease
        if lease is None:
            raise RuntimeError("The account has no budget lease.")
        return lease

    def _check(self) -> None:
        if asyncio.get_running_loop() is not self._loop:
            raise RuntimeError("A budget guard belongs to its owning event loop.")
        if self._closed:
            raise RuntimeError("The budget lease is closed.")

    def headroom(self, meter: BudgetMeter) -> int | None:
        """Planning estimate only. A claim must still acquire the capacity it needs."""
        self._check()
        available = _free(self._account, meter)
        if available is not None:
            available -= self._spent[meter] + self._reserved[meter]
        total = _free_tokens(self._account)
        if meter in _TOKENS and total is not None:
            remaining = total - _tokens(self._spent) - _tokens(self._reserved)
            available = remaining if available is None else min(available, remaining)
        return None if available is None else max(0, available)

    def finalize_at(self) -> float | None:
        hard = self._account.hard_deadline_at
        soft = self._account.deadline_at
        if hard is None:
            return soft
        return hard - self._margin if soft is None else min(soft, hard - self._margin)

    def _check_admission(
        self, amounts: Mapping[BudgetMeter, int], exploring: bool,
    ) -> tuple[dict[BudgetMeter, int], BudgetExhausted | None]:
        self._check()
        self._check_dispatch()
        if self._over is not None:
            raise BudgetExhausted(self._over, self.lease.amounts.get(self._over), self._spent[self._over])
        reserve = self._account.limits.reserve if exploring else {}
        required = {
            m: self._spent[m] + self._reserved[m] + amount + reserve.get(m, 0)
            for m, amount in amounts.items()
        }
        verdict = admit(
            self._account, required, now=self._clock(), exploring=exploring, finalize_at=self.finalize_at(),
        )
        return required, verdict

    async def _replenish(self, amounts: Mapping[BudgetMeter, int], exploring: bool) -> None:
        async with self._extend:
            required, refusal = self._check_admission(amounts, exploring)
            refreshed = False
            while refusal is not None:
                if refusal.meter is _TIME:
                    if refreshed:
                        raise refusal
                elif not self._account.children_carved:
                    blocked = _amount_refusal(self._account, required, exploring, lease=None)
                    if blocked is not None:
                        raise blocked
                previous = self.lease
                clock_only = refusal.meter is _TIME
                account = await self._ledger.extend_lease(previous, {} if clock_only else required)
                self._check()
                self._account = _clock_at(account, self._clock())
                refreshed = True
                # Fast admissions need no lock. They may have changed what is
                # needed during the await. A clock refresh grants no capacity.
                updated, failure = self._check_admission(amounts, exploring)
                if failure is not None and not clock_only and (updated == required or self.lease == previous):
                    raise failure
                required, refusal = updated, failure

    async def reserve_call(
        self, *, purpose: BudgetPurpose, provider: str, model: str | None,
        est_input_tokens: int, max_output_tokens: int, search_fee_micros: int | None = None,
        max_search_calls: int | None = None, max_model_cost_micros: int | None = None,
    ) -> Reservation:
        self._check()
        _validate_amounts(est_input_tokens, max_output_tokens, search_fee_micros, max_search_calls, max_model_cost_micros)
        amounts = _estimate(
            PriceInput(provider, model, purpose, est_input_tokens, max_output_tokens), self._price,
            fee=search_fee_micros, maximum=max_search_calls, model_ceiling=max_model_cost_micros,
            money_limited=_COST in self.lease.amounts,
        )
        # A summary preparing an answer may use its reserve, but every
        # attempt must leave room for the answer itself. Charge only the summary.
        demand = amounts
        exploring = purpose not in _FINAL
        if purpose is BudgetPurpose.COMPACTION and current_budget_purpose() is BudgetPurpose.ANSWER:
            exploring = False
            demand = {**amounts, BudgetMeter.MODEL_CALLS: amounts[BudgetMeter.MODEL_CALLS] + 1}
        _, refusal = self._check_admission(demand, exploring)
        if refusal is not None:
            await self._replenish(demand, exploring)
        ticket = Reservation(
            reservation_id=uuid4().hex, segment_id=self.lease.segment_id, attempt=self.lease.attempt,
            provider=provider, model=model, purpose=purpose, amounts=amounts,
            search_fee_micros=search_fee_micros, max_search_calls=max_search_calls,
        )
        if purpose is BudgetPurpose.UNATTRIBUTED and not self._warned_unattributed:
            self._warned_unattributed = True
            logging.getLogger(__name__).warning("Provider attempt has no declared purpose; charging unattributed exploration.")
        self._pending[ticket.reservation_id] = ticket
        self._reserved.update(ticket.amounts)
        return ticket

    def _check_dispatch(self) -> None:
        if self._drained is not None:
            raise asyncio.CancelledError

    @contextmanager
    def capacity_wait(self, reservation: Reservation) -> Iterator[Callable[[], None]]:
        """Scope cancellation to admission, never the transport or its caller's later work."""
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("Capacity admission requires a running task.")
        self._waiters[reservation.reservation_id] = task
        try:
            yield self._check_dispatch
        finally:
            del self._waiters[reservation.reservation_id]
            if self._drained is not None and not self._waiters:
                self._drained.set()

    def settle_call(
        self, reservation: Reservation, *, input_tokens: int | None, output_tokens: int | None,
        sent: bool, cache_read_tokens: int = 0, cache_creation_tokens: int | None = None,
        search_tool_calls: int | None = None, output_final: bool = True, response_model: str = "",
    ) -> UsageReceipt:
        self._check()
        if self._pending.get(reservation.reservation_id) != reservation:
            raise ValueError("The reservation is not pending on this lease.")
        receipt = charge_for(
            reservation, self._price, input_tokens=input_tokens, output_tokens=output_tokens, sent=sent,
            cache_read_tokens=cache_read_tokens, cache_creation_tokens=cache_creation_tokens,
            search_tool_calls=search_tool_calls, output_final=output_final, response_model=response_model,
        )
        del self._pending[reservation.reservation_id]
        self._reserved.subtract(reservation.amounts)
        self._spent.update(receipt.charged)
        if receipt.status is UsageStatus.UNKNOWN:
            self._unknown += 1
            self._held.update(receipt.charged)
            self._held.subtract(receipt.actual or {})
        self._priced &= receipt.cost_known
        self._receipts.append(receipt)
        # Only a broken ceiling blocks further work. Input and its price are
        # estimates; the next admission already includes the measured charge.
        if receipt.over_reservation:
            search = reservation.purpose is BudgetPurpose.SEARCH
            # A hosted search without a sent output cap reserves zero, not a ceiling.
            cap = reservation.amounts.get(_OUTPUT, 0)
            output_over = (not search or cap > 0) and receipt.charged.get(_OUTPUT, 0) > cap
            if output_over and (_OUTPUT in self.lease.amounts or self.lease.total_tokens is not None):
                self._over = _OUTPUT
            elif (search or output_over) and _COST in self.lease.amounts:
                ceiling = reservation.amounts.get(_COST)
                if ceiling is not None and receipt.charged.get(_COST, 0) > ceiling:
                    self._over = _COST
        return receipt

    def view(self, tools: MeterReading | None = None) -> BudgetView:
        """Read the settled work in this lease without replaying receipts or querying storage."""
        return BudgetView.from_account(
            self._account, now=self._clock(), spent=self._spent, held=self._held,
            unknown=self._unknown, priced=self._priced, tools=tools,
        )

    async def fold(self) -> SegmentSettlement:
        """The actor's own share of the settled segment."""
        account = await self.fold_snapshot()
        assert account.last_settlement is not None
        return account.last_settlement

    async def fold_snapshot(self) -> BudgetAccount:
        """Return the committed account from the write, without a second database read."""
        if not self._closed:
            self._check()
            # A thread can request cancellation before its coroutine has returned
            # the unsent reservation. Let those handlers settle on this loop first.
            if self._waiters:
                if asyncio.current_task() in self._waiters.values():
                    raise RuntimeError("A capacity waiter cannot close its own budget.")
                if self._drained is None:
                    self._drained = asyncio.Event()
                    for task in self._waiters.values():
                        if not task.cancelling():
                            task.cancel()
                await self._drained.wait()
            for item in list(self._pending.values()):
                self.settle_call(item, input_tokens=None, output_tokens=None, sent=True)
            self._closed = True
        return await self._ledger.fold_segment(self.lease, self._receipts, now=self._clock())
