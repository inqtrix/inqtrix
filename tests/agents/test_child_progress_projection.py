"""What a delegating kernel parent learns while its child works.

A research child reports its lifecycle and its phases, a kernel role child its
phases and its settled tool calls. Everything else stays in the child's own
stream: the parent's feed is a status feed, not a mirror of the child.
"""

from inqtrix.harness.contracts.events import RUN_RESUMED_EVENT, RUN_STARTED_EVENT, PendingEvent
from inqtrix.runs.shared import child_link_of, child_progress_payload, event_catalog, plan_child_progress


def _project(event_type: str, payload: dict) -> dict:
    return child_progress_payload(
        event_catalog(),
        child_run_id="run_child",
        parent_task_id="call_abc",
        run_status="running",
        event_type=event_type,
        payload=payload,
        snapshot={},
        attempt=1,
    )


def _crosses(event_type: str, payload: dict | None = None, *, work_profile: str | None = None) -> bool:
    return event_catalog().crosses_to_parent(event_type, payload or {}, role_child=bool(work_profile))


def test_the_lifecycle_and_a_childs_phases_reach_the_parent() -> None:
    for event_type in ("inqtrix.run.started", "inqtrix.agent.phase.changed"):
        assert _crosses(event_type), event_type


def test_a_childs_row_names_its_place_under_the_parents_call() -> None:
    """A delegation's task id is ``<invocation_id>:<index>``: the branch hangs at the call before the first ``:``."""
    delegated = child_progress_payload(
        event_catalog(),
        child_run_id="run_child",
        parent_task_id="call_abc:1",
        run_status="running",
        event_type="inqtrix.run.started",
        payload={},
    )
    assert (delegated["path"], delegated["depth"], delegated["parent_invocation_id"]) == (["run_child"], 1, "call_abc")
    assert delegated["task_id"] == "call_abc:1"
    assert _project("inqtrix.run.started", {})["parent_invocation_id"] == "call_abc"


def test_a_phase_change_carries_the_childs_phase_and_counts_but_never_its_snapshot() -> None:
    """The child's snapshot rides its own phase rows as the carrier of its run's snapshot; the parent's row takes
    the phase and the counts, never that snapshot."""
    snapshot = {"current_node": "search", "completed_rounds": 1, "total_queries": 4, "phases": []}
    projected = _project(
        "inqtrix.agent.phase.changed",
        {
            "phase_id": "search",
            "state": "done",
            "count": 4,
            "total": 4,
            "started_at": 10.0,
            "finished_at": 12.0,
            "counts": {"rounds": 1, "queries": 4, "sources": 9, "claims": 3},
            "snapshot": snapshot,
        },
    )
    assert {key: projected[key] for key in ("phase_id", "state", "count", "total", "counts")} == {
        "phase_id": "search",
        "state": "done",
        "count": 4,
        "total": 4,
        "counts": {"rounds": 1, "queries": 4, "sources": 9, "claims": 3},
    }
    assert "snapshot" not in projected
    assert "current_node" not in projected


def test_a_childs_narration_and_outcome_stay_in_its_own_stream() -> None:
    """No child sends a narration line or an outcome record its parent
    shows: the kernel tells its children's results on its own stream, and
    a role run sends no outcome record."""
    narration = {"narration_id": "n1", "kind": "task", "text": "Fertig."}
    assert not _crosses("inqtrix.agent.narration", narration)
    assert not _crosses("inqtrix.agent.outcome", {"final": "completed"})


def test_a_research_child_hands_its_section_position_to_the_parent() -> None:
    """The writer's position crosses typed: the parent never parses the
    progress message ("Schreibe Report-Abschnitt 2/4 …") for it."""
    projected = _project(
        "inqtrix.progress.message",
        {
            "message": "Schreibe Report-Abschnitt 2/4: Kernaussagen",
            "snapshot": {
                "current_node": "answer",
                "total_queries": 6,
                "writing_section": 2,
                "sections_total": 4,
            },
        },
    )
    assert projected["snapshot"]["writing_section"] == 2
    assert projected["snapshot"]["sections_total"] == 4
    assert projected["snapshot"]["total_queries"] == 6


def test_an_attempt_marker_of_a_child_stays_in_its_own_stream() -> None:
    """The marker counts the attempts of a call; no feed shows it, a role
    child's included, and a reader that does not know it skips it."""
    from inqtrix.harness.contracts.events import TOOL_ATTEMPT_EVENT

    marker = {"invocation_id": "call_1", "operation_id": "editor.patch.propose", "attempt": 1}
    assert not _crosses(TOOL_ATTEMPT_EVENT, marker)
    assert not _crosses(TOOL_ATTEMPT_EVENT, marker, work_profile="review")


def test_only_single_research_starts_share_the_question_and_keep_event_redaction() -> None:
    for mode, task, expected in (
        ("research", "call", True),
        ("research", "call:0", False),
        ("knowledge", "call", False),
        ("document_analysis", "call", False),
        ("agent_kernel", "call", False),
    ):
        link = child_link_of(
            run_id="child", kind="agent_child", parent_run_id="parent",
            request_payload={
                "body": {"mode": mode, "parent_task_id": task},
                "question": "Read https://example.org/?api_key=private_value and compare the totals.",
            },
        )
        assert link is not None
        [(row, _), (resumed, _)] = plan_child_progress(
            link, catalog=event_catalog(), status="running", attempt=1, snapshot={},
            sources=[(PendingEvent(kind, {}), None) for kind in (RUN_STARTED_EVENT, RUN_RESUMED_EVENT)],
        )
        assert "research_question" not in resumed
        assert ("research_question" in row) is expected
        if expected:
            assert "private_value" not in row["research_question"]
            assert row["research_question"].endswith("compare the totals.")
