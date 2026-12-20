"""Fail-closed checkpoint restart contract of the agent kernel."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from inqtrix.harness.runtime.checkpoint_guard import CheckpointRestartUnsafe, ensure_checkpoint_restart_safe
from tests._process_loop import run_on_configured_loop


@dataclass
class _ProbeControl:
    approvals: list[Any] | None = None
    clarifications: list[Any] | None = None
    artifacts: list[Any] | None = None
    fail_at: str = ""

    async def list_approvals(self, run_id: str) -> list[Any]:
        self._raise_if("approvals")
        return list(self.approvals or [])

    async def list_clarifications(self, run_id: str) -> list[Any]:
        self._raise_if("clarifications")
        return list(self.clarifications or [])

    async def list_artifacts(
        self, run_id: str, *, limit: int
    ) -> tuple[list[Any], None]:
        self._raise_if("artifacts")
        assert limit == 1
        return list(self.artifacts or []), None

    def _raise_if(self, source: str) -> None:
        if self.fail_at == source:
            raise OSError(f"{source} unavailable")


@dataclass
class _ProbeRuns:
    rows: list[Any] | None = None
    fail: bool = False

    async def achildren(self, run_id: str) -> list[Any]:
        if self.fail:
            raise OSError("children unavailable")
        return list(self.rows or [])


def _guard(
    control: _ProbeControl, runs: _ProbeRuns | None = None
) -> None:
    run_on_configured_loop(ensure_checkpoint_restart_safe(
        "run_guard",
        control=control,  # type: ignore[arg-type]
        run_store=runs or _ProbeRuns(),  # type: ignore[arg-type]
    ))


def test_complete_empty_probe_allows_fresh_start() -> None:
    _guard(_ProbeControl())


@pytest.mark.parametrize(
    ("control", "runs"),
    [
        (_ProbeControl(approvals=[object()]), _ProbeRuns()),
        (_ProbeControl(clarifications=[object()]), _ProbeRuns()),
        (_ProbeControl(artifacts=[object()]), _ProbeRuns()),
        (_ProbeControl(), _ProbeRuns(rows=[{"run_id": "child"}])),
    ],
    ids=["approval", "clarification", "artifact-only", "child-only"],
)
def test_any_durable_execution_evidence_blocks_restart(
    control: _ProbeControl, runs: _ProbeRuns
) -> None:
    with pytest.raises(CheckpointRestartUnsafe, match="checkpoint for this agent run was lost"):
        _guard(control, runs)


@pytest.mark.parametrize(
    "control",
    [
        _ProbeControl(fail_at="approvals"),
        _ProbeControl(fail_at="clarifications"),
        _ProbeControl(fail_at="artifacts"),
    ],
    ids=["approvals", "clarifications", "artifacts"],
)
def test_any_control_store_uncertainty_fails_closed(
    control: _ProbeControl,
) -> None:
    with pytest.raises(CheckpointRestartUnsafe, match="could not be fully verified"):
        _guard(control)


def test_child_store_uncertainty_fails_closed() -> None:
    with pytest.raises(CheckpointRestartUnsafe, match="could not be fully verified"):
        _guard(_ProbeControl(), _ProbeRuns(fail=True))


def test_a_fresh_thread_takes_its_first_input_only_once_the_guard_found_no_earlier_start() -> None:
    """The segment's input choice asks the guard before the product's first input, and refuses a
    fresh start it cannot check."""
    from inqtrix.harness.runtime.segment import segment_input
    from inqtrix.harness.contracts.segments import CheckpointView

    asked: list[str] = []

    async def first_input() -> list[dict[str, str]]:
        asked.append("first input")
        return [{"role": "user", "content": "Frage"}]

    async def no_answer(parked: Any) -> Any:
        raise AssertionError("a fresh thread waits on nothing")

    def choose(control: _ProbeControl, runs: _ProbeRuns | None) -> Any:
        return run_on_configured_loop(segment_input(
            CheckpointView(values={}),
            run_id="run_guard",
            control=control,  # type: ignore[arg-type]
            run_store=runs,  # type: ignore[arg-type]
            first_input=first_input,
            resume_value=no_answer,
        ))

    assert choose(_ProbeControl(), _ProbeRuns()) == {"messages": [{"role": "user", "content": "Frage"}]}
    with pytest.raises(CheckpointRestartUnsafe):
        choose(_ProbeControl(approvals=[object()]), _ProbeRuns())
    with pytest.raises(RuntimeError, match="without the run store"):
        choose(_ProbeControl(), None)
    assert asked == ["first input"]


@pytest.mark.asyncio
async def test_resuming_waits_once_only_for_the_missing_uuid_ticks(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from langgraph.checkpoint.base.id import uuid6
    from inqtrix.runs import checkpointing
    from langgraph.checkpoint.base import id as clock

    handle = checkpointing.CheckpointerHandle(database_url="postgresql://localhost/unused")

    previous = uuid6()
    no_wait = AsyncMock()
    monkeypatch.setattr(checkpointing, "sleep", no_wait)
    times = iter((1, 0, 1, -799_999, 1, -9_999_999, 1))
    monkeypatch.setattr(clock, "uuid6", lambda: SimpleNamespace(time=previous.time + next(times)))
    for expected in ([], [0.0000001], [0.08], [1.0]):
        no_wait.reset_mock()
        await handle.ensure_checkpoint_order(str(previous))
        assert [args[0][0] for args in no_wait.await_args_list] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("ticks,expected_waits", [(-10_000_000, 0), (-1, 1)])
async def test_unresolved_checkpoint_order_ends_without_another_wait(monkeypatch, ticks, expected_waits):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from langgraph.checkpoint.base.id import uuid6
    from inqtrix.harness.contracts.errors import CheckpointOrderUnsafe
    from inqtrix.runs import checkpointing
    from langgraph.checkpoint.base import id as clock

    handle = checkpointing.CheckpointerHandle(database_url="postgresql://localhost/unused")

    previous = uuid6()
    waited = AsyncMock()
    monkeypatch.setattr(checkpointing, "sleep", waited)
    monkeypatch.setattr(clock, "uuid6", lambda: SimpleNamespace(time=previous.time + ticks))
    with pytest.raises(CheckpointOrderUnsafe):
        await handle.ensure_checkpoint_order(str(previous))
    assert waited.await_count == expected_waits


@pytest.mark.asyncio
async def test_a_checkpoint_without_a_canonical_time_is_not_a_fresh_start():
    from langgraph.checkpoint.base.id import uuid6
    from inqtrix.harness.contracts.errors import CheckpointOrderUnsafe
    from inqtrix.runs.checkpointing import CheckpointerHandle

    handle = CheckpointerHandle(database_url="postgresql://localhost/unused")

    for value in ("", "not-an-id", uuid6().hex, "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        with pytest.raises(CheckpointOrderUnsafe):
            await handle.ensure_checkpoint_order(value)


@pytest.mark.asyncio
async def test_cancelling_the_checkpoint_wait_stops_the_resume(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from langgraph.checkpoint.base.id import uuid6
    from inqtrix.runs import checkpointing
    from langgraph.checkpoint.base import id as clock

    handle = checkpointing.CheckpointerHandle(database_url="postgresql://localhost/unused")

    previous = uuid6()
    monkeypatch.setattr(clock, "uuid6", lambda: SimpleNamespace(time=previous.time))
    monkeypatch.setattr(checkpointing, "sleep", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await handle.ensure_checkpoint_order(str(previous))
