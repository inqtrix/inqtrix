"""A child's events projected into its parent's log, pinned to their output before the write path moves.

The cases run every branch of the projection (lifecycle, research nodes, a role child's tool steps,
knowledge verdicts, message fallback, error and attempt); their outputs, taken from the code as it stood
before the event write path was rebuilt, are kept in ``tests/fixtures/child_projection_golden.json``. The
projection reads which types cross and which of their fields from the event catalog the server writes
against. A changed output is a changed projection. Set ``INQTRIX_RECORD_GOLDEN=1`` to record the file anew;
that is a decision about the projection, not a test repair.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from inqtrix.runs.shared import child_progress_payload
from tests._catalog import declared_catalog

GOLDEN = Path(__file__).resolve().parents[1] / "fixtures" / "child_projection_golden.json"

ROLE_STEP = "inqtrix.agent.tool.finished"

PROJECTION_CASES: dict[str, dict[str, Any]] = {
    "completed_with_stored_snapshot": {
        "event_type": "inqtrix.run.completed",
        "payload": {"message": "  Fertig.  "},
        "snapshot": {"current_node": "answer", "completed_rounds": 2, "private_state": {"x": 1}},
    },
    "node_started_carries_its_snapshot": {
        "event_type": "inqtrix.node.started",
        "payload": {
            "snapshot": {"current_node": "search", "total_queries": 4, "last_message": "Suche läuft", "raw": "kept back"},
        },
        "snapshot": {"current_node": "stale"},
    },
    "metrics_keep_only_their_keys": {
        "event_type": "inqtrix.node.finished",
        "payload": {"metrics": {"sources": 3, "provider_cost": 0.2, "tokens": 100}},
    },
    "role_step_with_counter": {
        "event_type": ROLE_STEP,
        "payload": {
            "tool": "evidence.read",
            "arguments": {"source": "secret"},
            "snapshot": {"execution": {"limits": {"tool_calls": {"used": 5}}}},
        },
    },
    "role_step_without_counter": {"event_type": ROLE_STEP, "payload": {"tool": "web.search.instant"}},
    "grounding_verdict_without_quotes": {
        "event_type": "inqtrix.knowledge.grounding.checked",
        "payload": {
            "status": "failed",
            "failure_code": "unverified",
            "marker": "[1]",
            "format_repaired": True,
            "quotes_total": 4,
            "quotes_verified": 1,
            "quote_text": "never crosses",
        },
    },
    "answer_retry_counts_its_own_attempt": {
        "event_type": "inqtrix.knowledge.answer.retry",
        "payload": {"attempt": 2, "quotes_total": 3, "quotes_unverified": 1, "answer": "never crosses"},
        "attempt": 1,
    },
    "retrieval_degraded_bounded": {
        "event_type": "inqtrix.knowledge.retrieval.degraded",
        "payload": {
            "reason": "reranker_unavailable",
            "retrieval_mode": "hybrid",
            "stage": "rerank",
            "requested_candidate_pool": 50,
            "returned_candidate_pool": 20,
            "final_top_k": 8,
            "final_evidence_complete": False,
            "requested_top_k": 10,
            "returned_hits": 8,
            "candidate_cap": 50,
            "query": "never crosses",
        },
    },
    "retrieval_warning_bounded": {
        "event_type": "inqtrix.knowledge.retrieval.warning",
        "payload": {
            "code": "source_excluded",
            "reason": "integrity",
            "stage": "filter",
            "count": 2,
            "recommended_action": "reindex",
            "source_ids": ["never", "crosses"],
        },
    },
    "message_falls_back_to_label": {"event_type": "inqtrix.progress.message", "payload": {"label": "Lese Quellen"}},
    "message_falls_back_to_snapshot": {
        "event_type": "inqtrix.progress.message",
        "payload": {},
        "snapshot": {"last_message": "Aus dem Schnappschuss"},
    },
    "error_mapping_is_trimmed": {
        "event_type": "inqtrix.run.failed",
        "payload": {"error": {"type": "TimeoutError", "message": "zu langsam", "traceback": "kept back"}},
        "attempt": 0,
    },
    "error_text_becomes_a_message": {"event_type": "inqtrix.run.failed", "payload": {"error": "kaputt"}, "attempt": 3},
    "phase_change_of_a_research_child": {
        "event_type": "inqtrix.agent.phase.changed",
        "payload": {
            "phase_id": "search",
            "state": "done",
            "count": 4,
            "total": 4,
            "started_at": 10.0,
            "finished_at": 12.0,
            "counts": {"rounds": 1, "queries": 4, "sources": 9, "claims": 3},
            "snapshot": {"current_node": "search", "completed_rounds": 1, "last_message": "never crosses"},
        },
    },
}

GATE_CASES: dict[str, dict[str, Any]] = {
    **{
        f"type:{event_type}": {"event_type": event_type}
        for event_type in (
            "inqtrix.run.queued",
            "inqtrix.run.started",
            "inqtrix.run.resumed",
            "inqtrix.run.snapshot",
            "inqtrix.run.cancel_requested",
            "inqtrix.run.waiting",
            "inqtrix.run.completed",
            "inqtrix.run.failed",
            "inqtrix.run.cancelled",
            "inqtrix.node.started",
            "inqtrix.node.finished",
            "inqtrix.node.failed",
            "inqtrix.progress.message",
            "inqtrix.knowledge.retrieval.degraded",
            "inqtrix.knowledge.retrieval.warning",
            "inqtrix.knowledge.answer.retry",
            "inqtrix.knowledge.grounding.checked",
            "inqtrix.agent.phase.changed",
            "inqtrix.agent.activity",
            "inqtrix.agent.tool.attempt",
            ROLE_STEP,
        )
    },
    **{
        f"role_step:{profile}:{ordinal}:{'result' if result else 'tool'}": {
            "event_type": ROLE_STEP,
            "payload": {"call_ordinal": ordinal, **({"result_call": True} if result else {})},
            "work_profile": profile,
        }
        for profile in (None, "review")
        for ordinal in (1, 4, 5, 10)
        for result in (False, True)
    },
}


def _project(catalog: Any, case: dict[str, Any]) -> dict[str, Any]:
    projected = child_progress_payload(
        catalog,
        child_run_id="run_child",
        parent_task_id="call_7",
        run_status="running",
        event_type=case["event_type"],
        payload=dict(case["payload"]),
        snapshot=case.get("snapshot"),
        attempt=case.get("attempt"),
    )
    assert isinstance(projected.pop("updated_at"), float)
    return projected


def _gate(catalog: Any, case: dict[str, Any]) -> bool:
    return catalog.crosses_to_parent(
        case["event_type"], case.get("payload") or {}, role_child=bool(case.get("work_profile"))
    )


def _outputs() -> dict[str, Any]:
    catalog = declared_catalog().event_catalog()
    return {
        "projection": {name: _project(catalog, case) for name, case in PROJECTION_CASES.items()},
        "gate": {name: _gate(catalog, case) for name, case in GATE_CASES.items()},
    }


def test_the_projection_is_the_one_recorded_before_the_write_path_moved() -> None:
    outputs = json.loads(json.dumps(_outputs(), ensure_ascii=False, sort_keys=True))
    if os.environ.get("INQTRIX_RECORD_GOLDEN") == "1":
        GOLDEN.write_text(json.dumps(outputs, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        pytest.skip("golden recorded")

    assert outputs == json.loads(GOLDEN.read_text(encoding="utf-8"))
