"""A child's events in the log of its parent, as the event catalog says: which types cross, and which fields.

A type crosses where its catalog entry is ``child_visible``; of its payload only the fields of its
``projected_fields`` reach the parent's row, and only the row of the direct parent. A kernel role child's
settled tool steps are sampled by a fixed rule of the harness: its first call and every fifth.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from inqtrix.harness.contracts.events import CHILD_PROGRESS_EVENT, TOOL_FINISHED_EVENT, EventTypeSpec
from inqtrix.harness.contracts.plugins import PluginManifest
from inqtrix.harness.events import EventCatalog
from inqtrix.runs.memory_store import RunStore
from inqtrix.runs.shared import set_event_catalog
from tests._catalog import declared_catalog
from tests._run_bodies import on_lane

SIGNAL = "inqtrix.probe.signal"
"""A plugin's type that crosses with a count and the node of the child's snapshot, nothing else."""


def _catalog() -> EventCatalog:
    signal = EventTypeSpec(
        SIGNAL,
        "probe",
        child_visible=True,
        projected_fields=frozenset({"count", "snapshot.current_node"}),
    )
    manifest = PluginManifest(
        plugin_id="probe", version="1", contract_version=1, namespaces=("probe",), requires=(), operations=(),
        events=(signal,),
    )
    return EventCatalog.build([manifest])


def test_only_the_fields_the_catalog_names_reach_the_parents_row() -> None:
    fields = _catalog().parent_fields(
        SIGNAL,
        {"count": 3, "query": "never crosses", "snapshot": {"current_node": "search", "raw": "kept back"}},
        snapshot={},
    )

    assert fields == {"count": 3, "snapshot": {"current_node": "search"}}


def test_a_type_crosses_only_where_its_entry_says_so() -> None:
    catalog = _catalog()

    assert catalog.crosses_to_parent(SIGNAL, {"count": 1}, role_child=False)
    assert not catalog.crosses_to_parent("inqtrix.agent.narration", {"text": "Fertig."}, role_child=False)
    assert not catalog.crosses_to_parent("inqtrix.probe.unheard_of", {"count": 1}, role_child=False)


def _replay(store: RunStore, run_id: str) -> list[dict[str, Any]]:
    subscription = store.subscribe(run_id, stream=False)
    subscription.close()
    return list(subscription.replay)


def _wait_status(store: RunStore, run_id: str, status: str) -> None:
    deadline = time.time() + 10
    while store.get(run_id)["status"] != status:
        assert time.time() < deadline, f"the run never reached {status}"
        time.sleep(0.02)


def test_a_grandchilds_event_reaches_its_own_parent_and_never_the_root() -> None:
    set_event_catalog(_catalog())
    # One slot: the root runs and holds it, its child and grandchild wait in the queue, open.
    store = RunStore(max_concurrent=1, max_queue_size=8, completed_ttl_seconds=60, event_buffer_size=200)
    release = threading.Event()

    def hold(handle: Any) -> None:
        release.wait(20)
        handle.complete({"answer": "fertig"})

    def child_of(parent: str, task_id: str) -> str:
        return store.submit(
            mode="research", workflow_contract=1, question=task_id, stack_name="default", work=on_lane(hold),
            kind="agent_child", parent_run_id=parent, root_run_id=root, session_id="session-tree",
            request_payload={"question": task_id, "body": {"mode": "research", "parent_task_id": task_id}},
        )["run_id"]

    root = store.submit(
        mode="research", workflow_contract=1, question="root", stack_name="default", work=on_lane(hold),
        kind="agent", session_id="session-tree",
    )["run_id"]
    try:
        _wait_status(store, root, "running")
        child = child_of(root, "call_root:0")
        grandchild = child_of(child, "call_child:0")
        store.emit(grandchild, SIGNAL, {"count": 3, "query": "never crosses"})
        in_child = [row["data"] for row in _replay(store, child) if row["type"] == CHILD_PROGRESS_EVENT]
        in_root = [row["data"] for row in _replay(store, root) if row["type"] == CHILD_PROGRESS_EVENT]
    finally:
        release.set()
    for run_id in (root, child, grandchild):
        _wait_status(store, run_id, "completed")

    [signal] = [data for data in in_child if data["event_type"] == SIGNAL]
    assert (signal["child_run_id"], signal["count"], "query" in signal) == (grandchild, 3, False)
    assert [data["child_run_id"] for data in in_root] == [child], "only the root's own child reaches the root"


def test_a_role_childs_tool_steps_cross_at_its_first_call_and_every_fifth() -> None:
    catalog = declared_catalog().event_catalog()

    def crossed(*, role_child: bool) -> list[int]:
        return [
            ordinal
            for ordinal in range(1, 21)
            if catalog.crosses_to_parent(
                TOOL_FINISHED_EVENT, {"tool": "read_evidence", "call_ordinal": ordinal}, role_child=role_child
            )
        ]

    assert crossed(role_child=True) == [1, 5, 10, 15, 20]
    assert crossed(role_child=False) == [], "a child that is no kernel role keeps its tool steps"
