"""The wire shape of run events as the events route delivers them, and the catalog that names their types.

A run in the in-process store emits one event of each kind a client reads today and ends; the envelope keys
of every row the events route delivers (the stored row plus the delivery's ``prev_sequence``) and, per type,
the keys of its ``data`` are kept in ``tests/fixtures/event_contract_golden.json``. A changed shape is a
changed contract. Set ``INQTRIX_RECORD_GOLDEN=1`` to record the file anew; that is a decision about the
contract, not a test repair. ``EVENT_CONTRACT_VERSION`` stands with the catalog the capabilities publish, in
its snapshot ``tests/fixtures/registry_manifest.json``, which the desk reads.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest

from inqtrix.harness.contracts.events import CORE_EVENT_TYPES, EVENT_CONTRACT_VERSION
from tests._catalog import declared_catalog
from tests._run_bodies import on_lane
from tests.architecture.registry_snapshot import SNAPSHOT
from tests.contract._app import make_contract_client, wait_for_run_status

GOLDEN = Path(__file__).resolve().parents[1] / "fixtures" / "event_contract_golden.json"

EMITTED: tuple[tuple[str, dict[str, Any]], ...] = (
    ("inqtrix.progress.message", {"message": "Plane die Suche"}),
    (
        "inqtrix.agent.phase.changed",
        {"phase_id": "research", "state": "active", "count": 0, "total": 1, "started_at": 1.0, "counts": {}},
    ),
    ("inqtrix.agent.tool.started", {"tool": "web.search.instant", "tool_call_id": "call_1", "invocation_id": "call_1"}),
    (
        "inqtrix.agent.tool.finished",
        {
            "invocation_id": "call_1",
            "tool": "web.search.instant",
            "operation_id": "web.search.instant",
            "call_ordinal": 1,
            "outcome": "ok",
            "result_facts": {"results": 3, "sources": 3},
        },
    ),
    (
        "inqtrix.agent.phase.changed",
        {
            "phase_id": "plan",
            "state": "done",
            "count": 1,
            "total": 1,
            "started_at": 1.0,
            "finished_at": 2.0,
            "counts": {"rounds": 1},
            "snapshot": {"current_node": "plan", "completed_rounds": 1},
        },
    ),
)

RETIRED = ["inqtrix.agent.activity", "inqtrix.node.failed", "inqtrix.node.finished", "inqtrix.node.started"]
"""The types no code sends any more; the catalog keeps them so that stored runs replay."""
ENDED = ["inqtrix.output_text.delta"]
"""The types no code sends any more and no stored run holds: a migration deleted their rows, the catalog has none."""


def _delivered_rows() -> list[dict[str, Any]]:
    finished = threading.Event()

    def body(handle: Any) -> None:
        for event_type, payload in EMITTED:
            handle.emit(event_type, dict(payload))
        handle.complete({"answer": "fertig"})
        finished.set()

    with make_contract_client() as client:
        store = client.app.state.container.run_store
        summary = store.submit(
            mode="research", workflow_contract=1, question="Vertrag", stack_name="default", work=on_lane(body)
        )
        assert finished.wait(timeout=5)
        wait_for_run_status(client, summary["run_id"], "completed", timeout=5)
        page = client.get(f"/v1/runs/{summary['run_id']}/events?format=json").json()
    assert page["has_more"] is False
    return page["data"]


def _shape(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "envelope_keys": sorted({key for row in rows for key in row}),
        "rows": [[row["type"], sorted((row.get("data") or {}).keys())] for row in rows],
    }


def test_the_delivered_wire_shape_is_the_recorded_contract() -> None:
    shape = _shape(_delivered_rows())
    if os.environ.get("INQTRIX_RECORD_GOLDEN") == "1":
        GOLDEN.write_text(json.dumps(shape, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        pytest.skip("golden recorded")

    assert shape == json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_the_types_a_client_no_longer_gets_raised_the_event_contract() -> None:
    """A type that is no longer sent changes what a client of the stream reads: the contract version says so.
    Version 2 retired four types, whose stored rows replay; version 3 ended the stored parts of a published answer's
    text, whose rows are deleted, so the catalog keeps no entry of them."""
    retired = sorted(spec.event_type for spec in CORE_EVENT_TYPES if spec.retired_in is not None)
    catalog = declared_catalog().event_catalog()

    assert (EVENT_CONTRACT_VERSION, retired, [event_type for event_type in ENDED if event_type in catalog]) == (
        3,
        RETIRED,
        [],
    )


def test_the_capabilities_name_the_event_contract_version() -> None:
    """A client compares this number before it replays a run: the live marker comes only after the
    replay, and a finished run's stream ends without one."""
    with make_contract_client() as client:
        payload = client.get("/v1/capabilities").json()

    assert payload["event_contract_version"] == EVENT_CONTRACT_VERSION


def test_the_capabilities_publish_exactly_the_event_catalog() -> None:
    """``events[]`` names every type of the harness and of every plugin, each once, as the snapshot the desk reads."""
    with make_contract_client() as client:
        published = client.get("/v1/capabilities").json()["events"]
    declared = declared_catalog()
    types = [spec.event_type for spec in CORE_EVENT_TYPES]
    types += [spec.event_type for manifest in declared.plugins() for spec in manifest.events]

    assert [entry["type"] for entry in published] == types
    assert published == declared.event_catalog().manifest()
    assert published == json.loads(SNAPSHOT.read_text(encoding="utf-8"))["events"]
