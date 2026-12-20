"""Run scheduling shared by local execution and the stream consumer."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable

from inqtrix.constants import DEFAULT_LANE_WEIGHTS
from inqtrix.harness.contracts.tiers import TierId
from inqtrix.harness.contracts.capacity import TierLane


ADMISSION_RETRY_SECONDS = 5


def lane_for(tier: str, *, continuing: bool) -> TierLane:
    """The resolved budget tier names the workload, independent of model selection."""
    if continuing:
        return TierLane.CONTINUATION
    if tier in (TierId.DIREKT, TierId.SCHNELL, "direct_llm"):
        return TierLane.INTERACTIVE
    if tier in (TierId.TIEF, TierId.ULTRA):
        return TierLane.HEAVY
    return TierLane.STANDARD


class LaneSchedule:
    """Weighted round robin across batches, skipping idle lanes without saving credit."""

    def __init__(self, weights: tuple[int, int, int] = DEFAULT_LANE_WEIGHTS) -> None:
        self._lanes = tuple(lane for lane in TierLane if lane != TierLane.CONTINUATION)
        self._weights = weights
        self._index = 0
        self._used = 0

    def turn(self, available: set[TierLane], slots: int) -> tuple[TierLane, int]:
        if TierLane.CONTINUATION in available:
            return TierLane.CONTINUATION, slots
        if not available:
            raise ValueError("A turn requires a nonempty set of lanes.")
        while self._lanes[self._index] not in available:
            self._advance()
        remaining = self._weights[self._index] - self._used
        return self._lanes[self._index], slots if len(available) == 1 else min(slots, remaining)

    def pop(self, pending: deque[str], lane_of: Callable[[str], TierLane | None]) -> str | None:
        """Local dispatch keeps the oldest eligible item in each lane."""
        first: dict[TierLane, str] = {}
        for rid in pending:
            lane = lane_of(rid)
            if lane is not None:
                first.setdefault(lane, rid)
                if lane == TierLane.CONTINUATION:
                    break
        if not first:
            return None
        lane, _ = self.turn(set(first), 1)
        self.taken(lane, 1)
        pending.remove(first[lane])
        return first[lane]

    def taken(self, lane: TierLane, count: int) -> None:
        if lane == TierLane.CONTINUATION:
            return
        self._used += count
        if not count or self._used >= self._weights[self._index]:
            self._advance()

    def _advance(self) -> None:
        self._index = (self._index + 1) % len(self._lanes)
        self._used = 0
