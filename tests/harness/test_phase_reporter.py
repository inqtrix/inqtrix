"""The phase reporter: phases from facts, several at once, each ended by its own facts.

A hint opens its phase and an equal one only counts, live; a phase the tools opened ends after its last
open call once another phase began; a phase entered again counts on; a resumed phase waits for the calls
its checkpoint shows open; a stop ends its phase ``stopped``, never ``failed``, and a park leaves its phase
as it stands, without a row; a park or a stop ends the span of its block without an error; a block's
reporter reports under its phase, and a phase's progress scope ends with the phase; each block runs in its
own named span with its purpose bound; a row that carries the run's snapshot carries the phases as they
stand after its change.
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from typing import Any

from inqtrix.harness.contracts.budget import BudgetMeter
import pytest

from inqtrix.harness.contracts.budget import BudgetPurpose, bind_budget_purpose, current_budget_purpose
from inqtrix.harness.contracts.errors import AgentCancelled, BudgetExhausted
from inqtrix.harness.contracts.workflows import PhaseChangedPayload, UndeclaredPhase, WorkflowPhase
from inqtrix.harness.phases import EventPhaseReporter

PHASES = (
    WorkflowPhase(
        phase_id="research", label_key="agent.phases.research", budget_purpose=BudgetPurpose.SEARCH,
        optional=True,
    ),
    WorkflowPhase(
        phase_id="read_evidence", label_key="agent.phases.readEvidence", budget_purpose=BudgetPurpose.EXTRACTION,
        optional=True,
    ),
    WorkflowPhase(
        phase_id="write", label_key="agent.phases.write", budget_purpose=BudgetPurpose.ANSWER,
        routing_node="agent_kernel",
    ),
    WorkflowPhase(
        phase_id="review", label_key="agent.phases.review", budget_purpose=BudgetPurpose.REVIEW,
        routing_node="agent_deep_review", optional=True,
    ),
)

ENDED = {"ended": True}
"""What the probe records when a phase's progress scope ends."""


class _Progress:
    """The bindings of the phase-bound progress reporters: every report they got and every end of a scope, with
    the phase each is bound to."""

    def __init__(self) -> None:
        self.reports: list[tuple[str, dict[str, Any]]] = []

    @contextmanager
    def __call__(self, phase_id: str) -> Iterator[_Bound]:
        yield _Bound(self.reports, phase_id)
        self.reports.append((phase_id, ENDED))


class _Bound:
    def __init__(self, reports: list[tuple[str, dict[str, Any]]], phase_id: str) -> None:
        self._reports, self._phase_id = reports, phase_id

    def update(self, **report: Any) -> None:
        self._reports.append((self._phase_id, report))

    def warn(self, code: str) -> None:
        self._reports.append((self._phase_id, {"warning": code}))


def _reporter(**options: Any) -> tuple[EventPhaseReporter, list[PhaseChangedPayload], _Progress]:
    rows: list[PhaseChangedPayload] = []
    progress = _Progress()
    ticks = itertools.count(1)
    reporter = EventPhaseReporter(
        PHASES,
        emit=rows.append,
        progress=progress,
        span=lambda phase_id, purpose: nullcontext(),
        clock=lambda: float(next(ticks)),
        **options,
    )
    return reporter, rows, progress


def _changes(rows: list[PhaseChangedPayload]) -> list[tuple[str, str, int | None, int | None]]:
    return [(row.phase_id, row.state, row.count, row.total) for row in rows]


def test_a_new_hint_opens_its_phase_an_equal_one_counts_only_live_and_two_hints_run_at_once() -> None:
    reporter, rows, progress = _reporter()

    reporter.on_tool_started("call-0", None)
    reporter.on_tool_finished("call-0")
    reporter.on_tool_started("call-1", "research")
    reporter.on_tool_started("call-2", "research")
    reporter.on_tool_started("call-3", "read_evidence")

    assert _changes(rows) == [("research", "active", 0, 1), ("read_evidence", "active", 0, 1)]
    assert progress.reports == [("research", {"done": 0, "total": 2})]
    assert [(entry["phase_id"], entry["state"]) for entry in reporter.snapshot()] == [
        ("research", "active"),
        ("read_evidence", "active"),
    ]


def test_a_phase_ends_only_after_its_last_open_call_once_another_phase_began() -> None:
    reporter, rows, _ = _reporter()

    reporter.on_tool_started("call-1", "research")
    reporter.on_tool_started("call-2", "research")
    reporter.on_tool_finished("call-1")
    reporter.on_tool_started("call-3", "read_evidence")

    assert _changes(rows) == [("research", "active", 0, 1), ("read_evidence", "active", 0, 1)]

    reporter.on_tool_finished("call-2")
    reporter.on_tool_finished("call-3")

    # read_evidence keeps waiting: no phase began after it.
    assert _changes(rows) == [
        ("research", "active", 0, 1),
        ("read_evidence", "active", 0, 1),
        ("research", "done", 2, 2),
    ]


def test_a_phase_entered_again_goes_from_done_to_active_and_counts_on() -> None:
    reporter, rows, _ = _reporter()

    reporter.on_tool_started("call-1", "research")
    reporter.on_tool_finished("call-1")
    with reporter.phase("write"):
        pass
    reporter.on_tool_started("call-2", "research")
    reporter.on_tool_finished("call-2")
    with reporter.phase("review"):
        pass

    research = [row for row in rows if row.phase_id == "research"]
    assert _changes(research) == [
        ("research", "active", 0, 1),
        ("research", "done", 1, 1),
        ("research", "active", 1, 2),
        ("research", "done", 2, 2),
    ]
    assert (research[2].started_at, research[2].finished_at) == (research[0].started_at, None)
    assert research[0].started_at < research[1].finished_at < research[3].finished_at
    assert [entry for entry in reporter.snapshot() if entry["phase_id"] == "research"] == [
        {
            "phase_id": "research",
            "state": "done",
            "count": 2,
            "total": 2,
            "started_at": research[0].started_at,
            "finished_at": research[3].finished_at,
        }
    ]


def test_a_resumed_phase_waits_for_the_open_calls_its_checkpoint_names() -> None:
    stored = [
        {"phase_id": "research", "state": "active", "count": 1, "total": 2, "started_at": 5.0, "finished_at": None}
    ]
    reporter, rows, _ = _reporter(stored=stored)
    reporter.resume_calls({"call-2": "research", "call-9": None})

    reporter.on_tool_started("call-3", "read_evidence")

    assert _changes(rows) == [("read_evidence", "active", 0, 1)]

    reporter.on_tool_finished("call-2")

    assert _changes(rows)[-1] == ("research", "done", 2, 2)
    assert rows[-1].started_at == 5.0


def test_a_resumed_phase_counts_its_open_calls_in_its_total() -> None:
    """A call that started after the run's snapshot was last written is open in the checkpoint all the same."""
    stored = [
        {"phase_id": "research", "state": "active", "count": 1, "total": 1, "started_at": 5.0, "finished_at": None}
    ]
    reporter, rows, _ = _reporter(stored=stored)
    reporter.resume_calls({"call-2": "research", "call-3": "research"})

    reporter.on_tool_finished("call-2")
    reporter.on_tool_finished("call-3")
    with reporter.phase("write"):
        pass

    assert _changes(rows)[0] == ("research", "done", 3, 3)


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (AgentCancelled("stopped"), [("review", "active", None, None), ("review", "stopped", None, None)]),
        (
            BudgetExhausted(BudgetMeter.INPUT_TOKENS, 100, 101),
            [("review", "active", None, None), ("review", "failed", None, None)],
        ),
        (asyncio.CancelledError(), [("review", "active", None, None)]),
        (RuntimeError("broken"), [("review", "active", None, None), ("review", "failed", None, None)]),
    ],
    ids=["stop", "token-budget-stop", "cancelled-task", "error"],
)
def test_a_stop_inside_a_phase_ends_it_stopped_never_failed_while_an_error_fails_it(
    raised: BaseException, expected: list[tuple[str, str, int | None, int | None]]
) -> None:
    reporter, rows, _ = _reporter()

    with pytest.raises(type(raised)):
        with reporter.phase("review"):
            raise raised

    assert _changes(rows) == expected
    assert [entry["state"] for entry in reporter.snapshot()] == [expected[-1][1]]


def test_a_stopped_phase_writes_one_row_with_what_it_counted_and_what_was_noted_for_it() -> None:
    """Nested blocks of one phase stop once; the row carries the block's count, the run's counts and its snapshot."""
    reporter, rows, progress = _reporter()

    with pytest.raises(AgentCancelled):
        with reporter.phase("write") as reported, reporter.phase("write"):
            reported.update(done=2, total=5)
            reporter.note("write", counts={"queries": 3}, snapshot={"current_node": "search"})
            raise AgentCancelled("stopped")

    assert _changes(rows) == [("write", "active", None, None), ("write", "stopped", 2, 5)]
    assert rows[-1].counts == {"queries": 3}
    assert rows[-1].snapshot is not None and rows[-1].snapshot["current_node"] == "search"
    assert rows[-1].finished_at is not None
    assert progress.reports[-1] == ("write", ENDED)


class _Parked(Exception):
    """The run parks inside the block: it waits, and goes on in a later segment."""


def test_a_park_inside_a_block_leaves_its_phases_as_they_stand() -> None:
    reporter, rows, progress = _reporter(parks=(_Parked,))

    with pytest.raises(_Parked):
        with reporter.phase("write"), reporter.phase("review"):
            raise _Parked()

    assert _changes(rows) == [("write", "active", None, None), ("review", "active", None, None)]
    assert [(entry["phase_id"], entry["state"]) for entry in reporter.snapshot()] == [
        ("write", "active"),
        ("review", "active"),
    ]
    assert ENDED not in [report for _, report in progress.reports]


@pytest.mark.parametrize(
    ("raised", "status", "outcome"),
    [(_Parked(), "UNSET", None), (AgentCancelled("stopped"), "UNSET", "cancelled"), (RuntimeError("broken"), "ERROR", None)],
    ids=["park", "stop", "error"],
)
def test_a_park_or_a_stop_ends_the_span_of_its_blocks_without_an_error_and_only_an_error_sets_one(
    recording: Any, raised: BaseException, status: str, outcome: str | None
) -> None:
    """A run that waits or stops is healthy: the spans of the blocks it leaves end without an error, and only a
    failure sets one. The exception goes on unchanged."""
    from inqtrix.observability.otel import phase_span

    reporter = EventPhaseReporter(PHASES, emit=lambda row: None, progress=_Progress(), span=phase_span, parks=(_Parked,))

    with pytest.raises(type(raised)) as caught:
        with reporter.phase("write"), reporter.phase("review"):
            raise raised

    assert caught.value is raised
    spans = sorted(recording.get_finished_spans(), key=lambda span: span.name)
    assert [span.name for span in spans] == ["phase.review", "phase.write"]
    for span in spans:
        assert span.status.status_code.name == status
        assert [event.name for event in span.events] == (["exception"] if status == "ERROR" else [])
        assert (span.attributes or {}).get("inqtrix.outcome") == outcome


def test_the_reporter_a_phase_yields_reports_under_that_phase_and_its_last_count_ends_the_phase() -> None:
    reporter, rows, progress = _reporter()

    with reporter.phase("read_evidence") as reported:
        reported.update(stage="windows", done=1, total=8)
        reported.update(done=3)
        reported.warn("window_limit")

    assert progress.reports == [
        ("read_evidence", {"stage": "windows", "done": 1, "total": 8}),
        ("read_evidence", {"done": 3}),
        ("read_evidence", {"warning": "window_limit"}),
        ("read_evidence", ENDED),
    ]
    assert _changes(rows) == [("read_evidence", "active", None, None), ("read_evidence", "done", 3, 8)]


def test_a_phases_progress_scope_ends_with_the_phase_and_opens_again_with_it() -> None:
    reporter, rows, progress = _reporter()

    reporter.on_tool_started("call-1", "research")
    reporter.on_tool_finished("call-1")
    reporter.on_tool_started("call-2", "read_evidence")
    reporter.on_tool_finished("call-2")
    reporter.on_tool_started("call-3", "research")

    assert [phase_id for phase_id, report in progress.reports if report == ENDED] == ["research", "read_evidence"]
    assert _changes(rows)[-1] == ("research", "active", 1, 2)
    reporter.on_tool_finished("call-3")
    assert progress.reports[-1] == ("research", {"done": 2, "total": 2})


def test_each_block_of_a_phase_runs_in_its_named_span_with_its_purpose_bound(recording: Any) -> None:
    from inqtrix.observability import semconv
    from inqtrix.observability.context import current_purpose
    from inqtrix.observability.otel import phase_span

    reporter = EventPhaseReporter(PHASES, emit=lambda row: None, progress=_Progress(), span=phase_span)

    with reporter.phase("review"):
        bound = current_purpose()

    spans = [span for span in recording.get_finished_spans() if span.name == "phase.review"]
    assert [dict(span.attributes or {}) for span in spans] == [{semconv.INQTRIX_PHASE: "review"}]
    assert bound is not None and bound.purpose == "review"


def test_noted_counts_and_snapshot_ride_the_next_row_of_their_phase_only() -> None:
    reporter, rows, _ = _reporter()

    reporter.note("research", snapshot={"current_node": "search"})
    with reporter.phase("research"):
        reporter.note("research", counts={"rounds": 1, "queries": 4}, snapshot={"current_node": "search", "done": True})
    with reporter.phase("research"):
        pass

    assert [(row.state, row.counts, row.snapshot) for row in rows] == [
        ("active", {}, {"current_node": "search", "phases": [_entry(rows[0])]}),
        ("done", {"rounds": 1, "queries": 4}, {"current_node": "search", "done": True, "phases": [_entry(rows[1])]}),
        ("active", {}, None),
        ("done", {}, None),
    ]


def _entry(row: PhaseChangedPayload) -> dict[str, Any]:
    return row.model_dump(include={"phase_id", "state", "count", "total", "started_at", "finished_at"})


def test_every_row_carries_the_runs_snapshot_with_the_phases_as_they_stand_after_its_change() -> None:
    """The run's snapshot holds the phases; a row that writes it never holds them a change behind."""
    reporter, rows, _ = _reporter(snapshot=lambda: {"current_node": "agent_kernel"})

    reporter.on_tool_started("call-1", "research")
    with reporter.phase("write"):
        reporter.on_tool_finished("call-1")

    assert [row.snapshot for row in rows] == [
        {"current_node": "agent_kernel", "phases": [_entry(rows[0])]},
        {"current_node": "agent_kernel", "phases": [_entry(rows[0]), _entry(rows[1])]},
        {"current_node": "agent_kernel", "phases": [_entry(rows[2]), _entry(rows[1])]},
        {"current_node": "agent_kernel", "phases": [_entry(rows[2]), _entry(rows[3])]},
    ]
    assert _changes(rows) == [
        ("research", "active", 0, 1),
        ("write", "active", None, None),
        ("research", "done", 1, 1),
        ("write", "done", None, None),
    ]


def test_a_phase_the_workflow_does_not_declare_is_refused_loudly() -> None:
    reporter, rows, _ = _reporter()

    with pytest.raises(UndeclaredPhase, match="'plan'"):
        reporter.on_tool_started("call-1", "plan")
    with pytest.raises(UndeclaredPhase, match="'plan'"):
        with reporter.phase("plan"):
            pass
    with pytest.raises(UndeclaredPhase, match="'plan'"):
        reporter.skip("plan")
    with pytest.raises(UndeclaredPhase, match="'plan'"):
        reporter.fail("plan")

    assert rows == []


def test_a_phase_the_run_leaves_out_says_so_in_one_row_and_a_phase_that_ran_stays_as_it_stands() -> None:
    reporter, rows, progress = _reporter()

    with reporter.phase("write"):
        pass
    reporter.skip("review")
    reporter.skip("write")

    assert _changes(rows) == [
        ("write", "active", None, None),
        ("write", "done", None, None),
        ("review", "skipped", None, None),
    ]
    assert [(entry["phase_id"], entry["state"]) for entry in reporter.snapshot()] == [
        ("write", "done"),
        ("review", "skipped"),
    ]
    assert progress.reports == [("write", ENDED)]


def test_a_block_whose_work_failed_without_raising_ends_failed_once() -> None:
    reporter, rows, progress = _reporter()

    with reporter.phase("review"):
        reporter.fail("review")

    reporter.fail("write")

    assert _changes(rows) == [("review", "active", None, None), ("review", "failed", None, None)]
    assert progress.reports == [("review", ENDED)]


def test_phase_budget_is_scoped_even_when_nested_work_fails():
    reporter, _, _ = _reporter()
    with bind_budget_purpose(BudgetPurpose.PLANNING):
        with reporter.phase("write"):
            assert current_budget_purpose() is BudgetPurpose.ANSWER
            with pytest.raises(RuntimeError, match="failed"):
                with reporter.phase("review"):
                    assert current_budget_purpose() is BudgetPurpose.REVIEW
                    raise RuntimeError("failed")
            assert current_budget_purpose() is BudgetPurpose.ANSWER
        assert current_budget_purpose() is BudgetPurpose.PLANNING
