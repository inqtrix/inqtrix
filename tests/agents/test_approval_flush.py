"""The events before an approval card are in the log before the card's row is written."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from inqtrix.agents.kernel.algorithm import KernelAgentAlgorithm
from inqtrix.harness.testing import PROBE_EVENT
from inqtrix.harness.contracts.ports import ApprovalNotFound
from tests.harness.dispatch_probe import ProbeEvents


class _Control:
    def __init__(self, events: ProbeEvents) -> None:
        self.events = events
        self.flushed_at_create: int | None = None

    async def get_approval(self, run_id: str, approval_id: str):
        raise ApprovalNotFound(approval_id)

    async def create_approval(self, record):
        self.flushed_at_create = self.events.flushed
        return record


async def _done(*args) -> None:
    return None


@pytest.mark.asyncio
async def test_the_events_before_an_approval_are_written_before_its_row() -> None:
    events = ProbeEvents()
    events.emit(PROBE_EVENT, {"probe": 1})
    control = _Control(events)
    algorithm = object.__new__(KernelAgentAlgorithm)
    algorithm._control = control
    algorithm._presentations = {}
    algorithm._tool_catalog = None
    algorithm._gate_stamp = lambda autonomy: "stamp"
    deps = SimpleNamespace(execution=SimpleNamespace(events=events), autonomy="balanced", aemit=_done)

    await algorithm._ensure_tool_approval(
        "run_approval_flush", deps, interrupt_id="interrupt_one", payload={"action_requests": []}
    )

    assert control.flushed_at_create == 1
