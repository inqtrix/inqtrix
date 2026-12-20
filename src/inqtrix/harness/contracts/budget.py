"""Immutable budget snapshots and the per-attempt contract shared by providers and hosts."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Any, Literal, Protocol, runtime_checkable

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PlainSerializer, model_validator

from inqtrix.harness.contracts.capacity import CapacityGate


class BudgetMeter(StrEnum):
    MODEL_CALLS = "model_calls"
    INPUT_TOKENS = "input_tokens"
    OUTPUT_TOKENS = "output_tokens"
    COST_MICROS = "cost_micros"
    SEARCHES = "searches"
    TOOL_CALLS = "tool_calls"
    CHILDREN = "children"
    CHILDREN_PARALLEL = "children_parallel"
    DELEGATION_DEPTH = "delegation_depth"
    WALL_SECONDS = "wall_seconds"


BudgetExtension = tuple[BudgetMeter | Literal["tokens"], int]
"""The meter and target explicitly approved for a resume."""


class BudgetPurpose(StrEnum):
    AGENT_TURN = "agent_turn"
    ANSWER = "answer"
    REVIEW = "review"
    JUDGE = "judge"
    PLANNING = "planning"
    EXTRACTION = "extraction"
    RERANK = "rerank"
    EMBEDDING = "embedding"
    SEARCH = "search"
    COMPACTION = "compaction"
    MEMORY = "memory"
    UNATTRIBUTED = "unattributed"


def require_budget_purpose(value: object, owner: str) -> None:
    """Reserve unattributed usage for missing runtime context, never a declaration."""
    if not isinstance(value, BudgetPurpose) or value is BudgetPurpose.UNATTRIBUTED:
        raise ValueError(f"{owner} needs a concrete budget purpose")


class UsageStatus(StrEnum):
    KNOWN = "known"
    UNKNOWN = "unknown"
    RELEASED = "released"


class SettlementStatus(StrEnum):
    FOLDED = "folded"
    CHARGED_UNKNOWN = "charged_unknown"


# Frozen models alone still let a reader edit their dictionaries.
Count = Annotated[int, Field(strict=True, ge=0)]
Amounts = Annotated[
    Mapping[BudgetMeter, Count], AfterValidator(MappingProxyType), PlainSerializer(dict, return_type=dict),
]
Bounds = Annotated[
    Mapping[BudgetMeter, Count | None], AfterValidator(MappingProxyType), PlainSerializer(dict, return_type=dict),
]


class _Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", validate_default=True, allow_inf_nan=False)


class BudgetCheckpoint(_Contract):
    """Ask before more work on this root. An earlier stop never raises its ceiling."""

    meter: Literal[BudgetMeter.MODEL_CALLS, BudgetMeter.TOOL_CALLS, BudgetMeter.COST_MICROS]
    value: int = Field(strict=True, gt=0)


class BudgetLimits(_Contract):
    """Missing and null limits are unbounded. Zero is a real limit inside the harness."""

    limits: Bounds = Field(default_factory=dict)
    ceilings: Bounds = Field(default_factory=dict)
    reserve: Amounts = Field(default_factory=dict)
    total_tokens: Count | None = None
    run_token_ceiling: Count | None = None
    """Public root ceiling before personal quota admission. Only total_tokens limits the actual work."""
    token_extension_ceiling: Count | None = None
    """Maximum joint allowance after explicit approval, independent of the current actor."""

    children_parallel: Count | None = None
    delegation_depth: Count | None = None
    exploration_seconds: Count | None = None
    hard_wall_seconds: Count | None = None

    def extension_range(self, meter: BudgetMeter | Literal["tokens"]) -> tuple[int | None, int | None]:
        """Only offer an extension of a public allowance. A smaller private quota still applies."""
        if meter == "tokens":
            ceiling = self.token_extension_ceiling if self.total_tokens == self.run_token_ceiling else None
            return self.run_token_ceiling, ceiling
        ceiling = self.hard_wall_seconds if meter is BudgetMeter.WALL_SECONDS else self.ceilings.get(meter)
        return self.limits.get(meter), ceiling

    @model_validator(mode="after")
    def _within_ceiling(self) -> BudgetLimits:
        if self.token_extension_ceiling is not None and (
            self.run_token_ceiling is None or self.run_token_ceiling > self.token_extension_ceiling
        ):
            raise ValueError("The token allowance exceeds its extension ceiling.")
        for meter, ceiling in self.ceilings.items():
            value = self.limits.get(meter)
            if ceiling is not None and (value is None or value > ceiling):
                raise ValueError(f"{meter} exceeds its ceiling")
        return self


class SegmentLease(_Contract):
    """The capacity held for one execution of a logical segment."""

    run_id: str
    segment_id: str
    attempt: int = Field(strict=True, ge=1)
    amounts: Amounts
    total_tokens: Count | None = None


class SegmentSettlement(_Contract):
    """Only measured usage can flow to monthly quotas. Held amounts remain visible separately."""

    run_id: str
    segment_id: str
    attempt: int = Field(strict=True, ge=1)
    status: SettlementStatus
    known: Amounts
    unknown_charge: Amounts
    unallocated_tokens: Count = 0
    embedding_tokens: Count = 0

    @property
    def llm_tokens(self) -> int:
        """Measured input excluding cache reads, plus all measured output."""
        return self.known.get(BudgetMeter.INPUT_TOKENS, 0) + self.known.get(BudgetMeter.OUTPUT_TOKENS, 0)

    def billing_id(self, dimension: Literal["llm", "embedding"]) -> str:
        """A redelivery of this settlement keeps the attempt that earned it."""
        return f"run:{self.run_id}:{self.segment_id}:{self.attempt}:{dimension}"


class BudgetAccount(_Contract):
    """State at a segment boundary. The last receipt is retained across the next claim."""

    run_id: str
    root_run_id: str
    tier: str
    limits: BudgetLimits
    parent_run_id: str | None = None
    depth: Count = 0
    folded: bool = False
    children_carved: Amounts = Field(default_factory=dict)
    carved_tokens: Count = 0
    children_started: Count = 0
    children_active: Count = 0
    committed: Amounts = Field(default_factory=dict)
    held: Amounts = Field(default_factory=dict)
    lease: SegmentLease | None = None
    last_settlement: SegmentSettlement | None = None
    unallocated_tokens: Count = 0
    lost_token_bounds: Amounts = Field(default_factory=dict)
    unknown_calls: Count = 0
    unknown_leases: Count = 0
    cost_known: bool = True
    deadline_at: float | None = None
    hard_deadline_at: float | None = None
    human_waits_open: Count = 0
    human_wait_since: float | None = None

    @property
    def measured_usage(self) -> dict[str, int]:
        """Only reported tokens, including returned child work, excluding held estimates."""
        return {
            key: self.committed.get(meter, 0) - self.held.get(meter, 0)
            for key, meter in (("prompt_tokens", BudgetMeter.INPUT_TOKENS), ("completion_tokens", BudgetMeter.OUTPUT_TOKENS))
        }


class MeterReading(_Contract):
    """Committed includes held estimates. A lease is capacity, not extra usage."""

    limit: Count | None
    committed: Count
    leased: Count = 0
    held: Count = 0


class ChildCounts(_Contract):
    started: Count
    active: Count


class BudgetView(_Contract):
    """The public state of one run, without the actor's private monthly balance."""

    run_id: str
    root_run_id: str
    tier: str
    meters: dict[BudgetMeter, MeterReading]
    unknown_calls: Count
    unknown_leases: Count
    cost_known: bool
    children: ChildCounts
    deadline_at: float | None
    hard_deadline_at: float | None

    run_token_ceiling: Count | None = None
    notice_pending: bool = False

    @property
    def measured_usage(self) -> dict[str, int]:
        """The measured share at this point in the segment, including returned child work."""
        return {
            key: reading.committed - reading.held if (reading := self.meters.get(meter)) else 0
            for key, meter in (("prompt_tokens", BudgetMeter.INPUT_TOKENS), ("completion_tokens", BudgetMeter.OUTPUT_TOKENS))
        }

    def crossed(self, previous: BudgetView) -> set[int]:
        """Coalesce simultaneous crossings and exclude fluctuating gauges."""
        thresholds = set()
        for meter, reading in self.meters.items():
            if not reading.limit or meter in (BudgetMeter.CHILDREN_PARALLEL, BudgetMeter.DELEGATION_DEPTH):
                continue
            prior = previous.meters.get(meter)
            used = prior.committed if prior else 0
            for percent in (50, 80, 100):
                if used * 100 < percent * reading.limit <= reading.committed * 100:
                    thresholds.add(percent)
        return thresholds

    @classmethod
    def after_child(cls, account: BudgetAccount, stored: dict[str, Any] | None, *, now: float) -> BudgetView:
        """Only shared work folds into the parent. Its local checkpoint facts stay its own."""
        previous = cls.model_validate(stored) if stored else None
        view = cls.from_account(account, now=now, tools=previous.meters.get(BudgetMeter.TOOL_CALLS) if previous else None)
        if previous and (previous.notice_pending or 80 in view.crossed(previous)):
            return view.model_copy(update={"notice_pending": True})
        return view

    @classmethod
    def from_account(
        cls, account: BudgetAccount, *, now: float, spent: Mapping[BudgetMeter, int] | None = None,
        held: Mapping[BudgetMeter, int] | None = None, unknown: int = 0, priced: bool = True,
        tools: MeterReading | None = None,
    ) -> BudgetView:
        """One absolute reading per meter. Tool counts belong to the local checkpoint only."""
        limits = account.limits.limits
        leased = account.lease.amounts if account.lease else {}
        meters = {}
        for meter in BudgetMeter:
            if meter is BudgetMeter.TOOL_CALLS:
                if tools is not None:
                    meters[meter] = tools
                continue
            limit = limits.get(meter)
            used = account.committed.get(meter, 0) + (spent or {}).get(meter, 0)
            if meter is BudgetMeter.CHILDREN:
                used = account.children_started
            elif meter is BudgetMeter.CHILDREN_PARALLEL:
                limit, used = account.limits.children_parallel, account.children_active
            elif meter is BudgetMeter.DELEGATION_DEPTH:
                limit, used = account.limits.delegation_depth, account.depth
            elif meter is BudgetMeter.WALL_SECONDS and limit is not None and account.hard_deadline_at is not None:
                at = account.human_wait_since if account.human_wait_since is not None else now
                used = max(0, int(limit - (account.hard_deadline_at - at)))
            if limit is None and not used:
                continue
            meters[meter] = MeterReading(
                limit=limit, committed=used, leased=leased.get(meter, 0),
                held=account.held.get(meter, 0) + (held or {}).get(meter, 0),
            )
        return cls(
            run_id=account.run_id, root_run_id=account.root_run_id, tier=account.tier, meters=meters,
            run_token_ceiling=account.limits.run_token_ceiling if account.parent_run_id is None else None,
            unknown_calls=account.unknown_calls + unknown, unknown_leases=account.unknown_leases,
            cost_known=account.cost_known and priced,
            children=ChildCounts(started=account.children_started, active=account.children_active),
            deadline_at=account.deadline_at, hard_deadline_at=account.hard_deadline_at,
        )


class BudgetReport(Protocol):
    """The segment host owns the display and the next model's one-shot notice."""

    @property
    def latest(self) -> BudgetView: ...

    def after_attempt(self) -> BudgetView: ...

    def tools(self, used: int, limit: int) -> None: ...

    def take_notice(self) -> str: ...


class RootBudget(_Contract):
    """The resolved tier and its trusted limits, fixed before dispatch."""

    tier: str
    limits: BudgetLimits

    def account(self, run_id: str) -> BudgetAccount:
        return BudgetAccount(run_id=run_id, root_run_id=run_id, tier=self.tier, limits=self.limits)


class Reservation(_Contract):
    """Amounts held while a single provider request is in flight."""

    reservation_id: str
    segment_id: str
    attempt: Count
    purpose: BudgetPurpose
    provider: str
    model: str | None
    amounts: Amounts
    search_fee_micros: Count | None = None
    max_search_calls: Count | None = None


class UsageReceipt(_Contract):
    """An incomplete measurement can have both known and reserved components."""

    reservation_id: str
    purpose: BudgetPurpose
    status: UsageStatus
    provider: str
    model: str | None
    actual: Amounts | None
    charged: Amounts
    cache_read_tokens: Count = 0
    cache_creation_tokens: Count | None = None
    embedding_tokens: Count = 0
    search_tool_calls: Count | None = None
    cost_known: bool
    over_reservation: bool = False


@runtime_checkable
class BudgetGuard(Protocol):
    """Calls are loop-affine, including those from a worker thread via the process bridge."""

    @property
    def limits(self) -> BudgetLimits: ...

    capacity: CapacityGate
    indexing: bool

    def remaining_seconds(self, *, exploring: bool = False) -> float | None: ...

    @property
    def limits_generation(self) -> bool: ...

    async def reserve_call(
        self, *, purpose: BudgetPurpose, provider: str, model: str | None,
        est_input_tokens: int, max_output_tokens: int, search_fee_micros: int | None = None,
        max_search_calls: int | None = None, max_model_cost_micros: int | None = None,
    ) -> Reservation: ...

    def capacity_wait(self, reservation: Reservation) -> AbstractContextManager[Callable[[], None]]: ...

    def settle_call(
        self, reservation: Reservation, *, input_tokens: int | None, output_tokens: int | None,
        sent: bool, cache_read_tokens: int = 0, cache_creation_tokens: int | None = None,
        search_tool_calls: int | None = None, output_final: bool = True, response_model: str = "",
    ) -> UsageReceipt: ...

    def headroom(self, meter: BudgetMeter) -> int | None: ...

    def finalize_at(self) -> float | None: ...


class BudgetContextMissing(RuntimeError):
    """A provider was reached without a budget binding."""


_binding: ContextVar[tuple[BudgetGuard, object, BudgetReport | None] | None] = ContextVar("budget_binding", default=None)
_purpose: ContextVar[BudgetPurpose] = ContextVar("budget_purpose", default=BudgetPurpose.UNATTRIBUTED)


@contextmanager
def bind_budget_guard(
    guard: BudgetGuard, *, subject: object, report: BudgetReport | None = None,
) -> Iterator[None]:
    token = _binding.set((guard, subject, report))
    try:
        yield
    finally:
        _binding.reset(token)


def _current() -> tuple[BudgetGuard, object, BudgetReport | None]:
    binding = _binding.get()
    if binding is None:
        raise BudgetContextMissing("No budget guard is bound to this call.")
    return binding


def generation_is_limited() -> bool:
    """Routes can be described outside a run. Only a bound limit changes their size."""
    binding = _binding.get()
    return binding is not None and binding[0].limits_generation


def current_budget_report() -> BudgetReport | None:
    """Standalone calls have no run or progress stream."""
    binding = _binding.get()
    return binding[2] if binding else None


def current_budget_guard() -> BudgetGuard:
    return _current()[0]


def current_capacity_subject() -> object:
    return _current()[1]


@contextmanager
def bind_budget_purpose(purpose: BudgetPurpose) -> Iterator[None]:
    token = _purpose.set(purpose)
    try:
        yield
    finally:
        _purpose.reset(token)


def current_budget_purpose() -> BudgetPurpose:
    return _purpose.get()
