"""The events before a skill's input round are in the run's log before the round is written."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest

from inqtrix.harness.contracts.ports import ClarificationNotFound, ClarificationRecord
from inqtrix.harness.testing import PROBE_EVENT
from inqtrix.plugins.skills import inputs
from inqtrix.plugins.skills.ports import SkillView
from tests.harness.dispatch_probe import ProbeEvents, segment


class _Rounds:
    """An interaction port without rounds that notes how many events were written when one is asked."""

    def __init__(self, events: ProbeEvents) -> None:
        self._events = events
        self.flushed_at_ensure: int | None = None

    async def get(self, clarification_id: str) -> ClarificationRecord:
        raise ClarificationNotFound(clarification_id)

    async def ensure_clarification(self, clarification: ClarificationRecord) -> ClarificationRecord:
        self.flushed_at_ensure = self._events.flushed
        return clarification


class _Catalog:
    def input_round(self, missing: Any, *, run_id: str, clarification_id: str) -> ClarificationRecord:
        return ClarificationRecord(clarification_id=clarification_id, run_id=run_id, question="Welche Region?")


def test_the_events_before_a_skill_input_round_are_written_before_the_round(monkeypatch: pytest.MonkeyPatch) -> None:
    async def nothing_answered(skill: SkillView, ctx: Any) -> dict[str, str]:
        return {}

    # The point check asks a model; here no point is answered, so the round follows.
    monkeypatch.setattr(inputs, "_point_check", nothing_answered)
    events = ProbeEvents()
    events.emit(PROBE_EVENT, {"probe": 1})
    rounds = _Rounds(events)
    ctx = replace(segment(events=events), interaction=rounds)
    skill = SkillView(
        skill_id="skill_1",
        label="Region",
        revision=1,
        requires_plan="never",
        allowed_tools=(),
        points=({"key": "region", "required": True, "prompt": "Welche Region?"},),
    )

    asyncio.run(inputs.resolve_inputs(skill, scope="attached", ctx=ctx, catalog=_Catalog()))  # type: ignore[arg-type]

    assert rounds.flushed_at_ensure == 1
