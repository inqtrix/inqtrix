"""The Postgres write path projects from the EVENT payload.

A gate that received the child run's request body (parent ids) in
place of the event payload would keep the payload-gated family — a role
child's settled tool calls, by their position — from crossing to the
parent on Postgres while the memory store (and every test) projected
them. Unit pin without a database: the row writer is captured and a
fake session answers the parent lookup.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.orm import Session

import inqtrix.runs.event_sink as event_sink
from inqtrix.harness.contracts.events import PendingEvent
from inqtrix.runs.event_sink import LockedRunPath, append_events


class _Result:
    def scalar_one_or_none(self) -> str:
        return "waiting_for_children"


class _Session:
    def __init__(self) -> None:
        self.sync_session = Session()

    async def execute(self, _statement: Any) -> _Result:
        return _Result()


def _project(
    monkeypatch: pytest.MonkeyPatch,
    event_type: str,
    payload: dict[str, Any],
    *,
    work_profile: str = "",
) -> list[Any]:
    written: list[Any] = []

    async def _capture(_session: Any, run_id: str, rows: Any) -> Any:
        written.append((run_id, list(rows)))
        return SimpleNamespace(
            event_seq=len(rows),
            tenant_id="default",
            kind="agent_child",
            parent_run_id="run_parent",
            request_payload={
                "body": {
                    "parent_task_id": "call_1",
                    "parent_task_attempt": 1,
                    "work_profile": work_profile,
                }
            },
            attempt=1,
            snapshot={},
        )

    monkeypatch.setattr(event_sink, "_write_event_rows", _capture)
    asyncio.run(
        append_events(
            _Session(),
            LockedRunPath.of_written_run("run_child"),
            [PendingEvent(event_type, payload)],
            status="running",
            project=True,
        )
    )
    return [entry for entry in written if entry[0] == "run_parent"]


def test_a_role_childs_first_tool_call_reaches_the_parent_on_postgres(monkeypatch) -> None:
    appended = _project(
        monkeypatch,
        "inqtrix.agent.tool.finished",
        {"tool": "read_evidence", "call_ordinal": 1, "status": "completed"},
        work_profile="review",
    )
    assert len(appended) == 1
    run_id, rows = appended[0]
    assert run_id == "run_parent"
    # The appended row is the expanded child.progress event; its shape
    # belongs to the sink — the pin is that the tool call is in it.
    text = str(rows)
    assert "read_evidence" in text
    assert "child.progress" in text


def test_a_tool_call_without_a_role_stays_behind_on_postgres(monkeypatch) -> None:
    assert _project(
        monkeypatch,
        "inqtrix.agent.tool.finished",
        {"tool": "read_evidence", "call_ordinal": 1, "status": "completed"},
    ) == []


def test_a_run_scoped_activity_still_stays_behind_on_postgres(monkeypatch) -> None:
    assert _project(
        monkeypatch,
        "inqtrix.agent.activity",
        {"scope": "run", "operation": "agent.model.turn", "status": "started"},
    ) == []
