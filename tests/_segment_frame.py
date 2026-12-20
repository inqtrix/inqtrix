"""Doubles for the outermost frame of a run segment: a handle, bodies and a quota that write one timeline."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

from inqtrix import aio
from inqtrix.harness.contracts.results import RunResult
from inqtrix.harness.contracts.segments import CancelSignal, SegmentBinding
from inqtrix.services.run_service import execute_run_request
from tests._workflows import workflow_of

USAGE = {"prompt_tokens": 7, "completion_tokens": 3}


class TimelineHandle:
    """A run handle that writes every terminal state and every answer into one timeline."""

    run_id = "run_closing"
    parked = False

    def __init__(self, timeline: list[str], *, lands: bool = True) -> None:
        self.cancel_event = CancelSignal()
        self.timeline = timeline
        self._lands = lands

    def emit(self, _event_type: str, _payload: Any = None) -> None:
        return None

    async def aemit(self, _event_type: str, _payload: Any = None) -> None:
        return None

    async def wait(self, _status: str) -> None:
        self.parked = True

    async def total_elapsed_seconds(self) -> float:
        return 1.0

    async def emit_answer(self, _answer: str, **_kwargs: Any) -> None:
        self.timeline.append("publish")

    async def complete(self, _payload: Any, snapshot: Any = None) -> None:
        self._landed("complete")

    async def fail(self, _message: str, *, error_type: str = "server_error") -> None:
        self._landed(f"fail:{error_type}")

    async def cancel(self, reason: str = "cancelled") -> None:
        self._landed(f"cancel:{reason}")

    def _landed(self, entry: str) -> None:
        self.timeline.append(entry)
        self.terminal_landed = self._lands


class TimelineBody:
    """A runner that leaves its segment's end to the frame, then answers or raises."""

    def __init__(
        self,
        timeline: list[str],
        *,
        raises: BaseException | None = None,
        close_thread: Any = None,
    ) -> None:
        self.timeline = timeline
        self.metered = True
        self.raises = raises
        self.close_thread = close_thread or self._close_thread

    async def _close_thread(self) -> None:
        self.timeline.append("close_thread")

    async def _open_calls(self) -> None:
        self.timeline.append("open_calls")

    async def _outcome_record(self, final: str) -> None:
        self.timeline.append(f"outcome:{final}")

    async def leave_closing(self, context: Any) -> None:
        closing = context.segment.closing
        from inqtrix.harness.contracts.budget import BudgetPurpose, current_budget_guard

        if self.metered:
            guard = current_budget_guard()
            ticket = await guard.reserve_call(
                purpose=BudgetPurpose.ANSWER, provider="local", model="test",
                est_input_tokens=USAGE["prompt_tokens"], max_output_tokens=USAGE["completion_tokens"],
            )
            guard.settle_call(ticket, input_tokens=USAGE["prompt_tokens"], output_tokens=USAGE["completion_tokens"], sent=True)
        closing.open_calls = self._open_calls
        closing.outcome_record = self._outcome_record
        closing.close_thread = self.close_thread

    async def run(self, _request: Any, *, runtime: Any, context: Any) -> RunResult:
        del runtime
        await self.leave_closing(context)
        if self.raises is not None:
            raise self.raises
        return RunResult(answer="Fertig.", raw={"answer": "Fertig.", "usage": {}, "result_state": {}})


class ModelCallBody(TimelineBody):
    """A runner that waits in a model call until something stops it.

    *call* makes the model call (default: one that never answers); *lane_work* runs on the
    transition lane before it, as a body's lane does, with nothing registered by hand.
    """

    def __init__(
        self,
        timeline: list[str],
        *,
        call: Callable[[], Awaitable[Any]] | None = None,
        lane_work: Callable[[], Any] | None = None,
        close_thread: Any = None,
    ) -> None:
        super().__init__(timeline, close_thread=close_thread)
        self.call = call or (lambda: asyncio.Event().wait())
        self.lane_work = lane_work
        self.started = asyncio.Event()
        self.call_cancelled = False

    async def run(self, _request: Any, *, runtime: Any, context: Any) -> RunResult:
        del runtime
        await self.leave_closing(context)
        if self.lane_work is not None:
            await aio.run_legacy_segment(self.lane_work)
        self.started.set()
        try:
            await self.call()
        except asyncio.CancelledError:
            self.call_cancelled = True
            raise
        raise AssertionError("the model call answered")


class TimelineQuota:
    def __init__(self, timeline: list[str]) -> None:
        self.timeline = timeline

    def subject_for(self, _principal: Any) -> Any:
        return SimpleNamespace(tenant_id="default", user_id=None)

    async def record_subject(self, _subject: Any, _dimension: Any, amount: int) -> None:
        self.timeline.append(f"quota:{amount}")


def segment() -> SegmentBinding:
    async def authority() -> None:
        return None

    return SegmentBinding(
        segment_id="seg_closing", attempt=1, fence_attempt=None,
        authority=authority, note_loaded_skills=lambda _revisions: None,
    )


async def execute(handle: TimelineHandle, body: TimelineBody, *, quota: TimelineQuota | None = None) -> None:
    body.metered = quota is not None
    await execute_run_request(
        handle,
        workflow=workflow_of(body),
        run_request=SimpleNamespace(mode="research", question="Wie ist die Lage?"),
        resolved=SimpleNamespace(
            providers=SimpleNamespace(), strategies=SimpleNamespace(), agent_settings=SimpleNamespace()
        ),
        runtime=SimpleNamespace(settings=SimpleNamespace(quota=SimpleNamespace(max_tokens_per_run=0))),
        principal=None,
        quota_service=quota,
        segment=segment(),
    )
