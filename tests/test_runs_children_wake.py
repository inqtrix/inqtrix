"""Children park-and-resume on the in-memory run store.

The contract: an agent parent that spawns child runs PARKS
(``waiting_for_children``, slot-free) instead of block-polling siblings
out of the shared execution pool. The store itself wakes the parent when
the LAST child terminates; the park-time self-heal closes the
child-finished-before-the-park race. These tests drive the store
directly with segment-aware work closures — exactly the shape the
checkpointed agent algorithm hands it.
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Callable

import pytest

from inqtrix.auth.principal import Principal, UserContext
from inqtrix.harness.contracts.workflows import ChildOutcome, ChildStatus
from inqtrix.runs.memory_store import RunStore
from inqtrix.runs.records import RunStatus
from tests._run_bodies import on_lane


USER_A = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
USER_B = uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")


def _visible_to(user_id: uuid.UUID) -> UserContext:
    return UserContext(
        principal=Principal(user_id=user_id, kind="oidc_session")
    )


def _wait_until(predicate: Callable[[], bool], *, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    pytest.fail("condition was not reached before timeout")


def _store(**kwargs: Any) -> RunStore:
    kwargs.setdefault("max_concurrent", 1)
    kwargs.setdefault("max_queue_size", 10)
    kwargs.setdefault("completed_ttl_seconds", 30)
    kwargs.setdefault("event_buffer_size", 50)
    return RunStore(**kwargs)


def _submit_child(
    store: RunStore,
    parent_id: str,
    work,
    *,
    created_by_user_id: uuid.UUID | None = None,
    task_id: str = "",
) -> str:
    summary = store.submit(
        mode="research",
        workflow_contract=1,
        question="Kind-Recherche",
        stack_name="default",
        work=on_lane(work),
        kind="agent_child",
        parent_run_id=parent_id,
        root_run_id=parent_id,
        created_by_user_id=created_by_user_id,
        # The delegating call's task, as a batch names it: the link that
        # projects the child's events into its parent's log.
        request_payload={"body": {"parent_task_id": task_id}} if task_id else None,
    )
    return summary["run_id"]


class _SegmentedParent:
    """Two-segment parent work: submit children + park, then complete.

    Mirrors the checkpointed algorithm: the first dispatch submits the
    children and parks ``waiting_for_children``; the re-dispatch (after
    the store woke the run) reads where each child stands, as the
    parent's child port does, and completes.
    """

    def __init__(
        self,
        store: RunStore,
        child_works: list[Callable[[Any], None]],
        *,
        park_gate: threading.Event | None = None,
        child_sub: uuid.UUID | None = None,
    ) -> None:
        self.store = store
        self.child_works = child_works
        self.park_gate = park_gate
        # Real agent children inherit the parent's verified subject; the
        # per-user cap test relies on that inheritance.
        self.child_sub = child_sub
        self.child_ids: list[str] = []
        self.outcomes: list[ChildStatus] = []
        self.segments = 0
        self.run_id = ""

    def __call__(self, handle) -> None:
        # The run id comes from the HANDLE: submit() dispatches before
        # its summary returns to the test thread, so a test-side
        # assignment would race the first segment.
        self.run_id = handle.run_id
        self.segments += 1
        if self.segments == 1:
            for index, work in enumerate(self.child_works):
                self.child_ids.append(
                    _submit_child(
                        self.store,
                        self.run_id,
                        work,
                        created_by_user_id=self.child_sub,
                        task_id=f"call_batch:{index}",
                    )
                )
            if self.park_gate is not None:
                # Test-controlled ordering: hold the park until the
                # scenario says so (e.g. after a child went terminal).
                assert self.park_gate.wait(timeout=5.0)
            handle.wait(RunStatus.WAITING_FOR_CHILDREN)
            return
        rows = {row["run_id"]: row for row in self.store.children(self.run_id)}
        self.outcomes = [
            ChildOutcome.from_row(child_id, rows[child_id]).status
            for child_id in self.child_ids
        ]
        handle.complete({"answer": "fertig", "metrics": {}})


def _stopped_child(handle) -> None:
    """A child that works until it is asked to stop."""
    assert handle.cancel_event.wait(timeout=5.0)
    handle.cancel("client_requested_cancel")


def test_a_stopped_child_leaves_its_sibling_and_its_parent_running() -> None:
    """The stop of one child ends that child alone: its sibling works on and the parent goes on waiting."""
    store = _store(max_concurrent=3)
    release_sibling = threading.Event()

    def sibling(handle) -> None:
        assert release_sibling.wait(timeout=5.0)
        handle.complete({"answer": "zwei", "metrics": {}})

    parent = _SegmentedParent(store, [_stopped_child, sibling])
    parent.run_id = store.submit(
        mode="research",
        workflow_contract=1,
        question="Agent-Auftrag",
        stack_name="default",
        work=on_lane(parent),
        kind="agent",
    )["run_id"]
    try:
        _wait_until(lambda: store.get(parent.run_id)["status"] == "waiting_for_children")
        _wait_until(
            lambda: [store.get(child_id)["status"] for child_id in parent.child_ids]
            == ["running", "running"]
        )
        store.cancel(parent.child_ids[0])
        _wait_until(lambda: store.get(parent.child_ids[0])["status"] == "cancelled")
        assert store.get(parent.child_ids[1])["status"] == "running"
        assert store.get(parent.run_id)["status"] == "waiting_for_children"
    finally:
        release_sibling.set()
    _wait_until(lambda: store.get(parent.run_id)["status"] == "completed")
    assert parent.outcomes == [ChildStatus.CANCELLED, ChildStatus.COMPLETED]


def test_the_parent_wakes_when_its_last_child_was_stopped_and_reads_it_cancelled() -> None:
    """A stop that ends the last running child wakes the parent, which reads that child as cancelled."""
    store = _store(max_concurrent=3)

    def sibling(handle) -> None:
        handle.complete({"answer": "zwei", "metrics": {}})

    parent = _SegmentedParent(store, [_stopped_child, sibling])
    parent.run_id = store.submit(
        mode="research",
        workflow_contract=1,
        question="Agent-Auftrag",
        stack_name="default",
        work=on_lane(parent),
        kind="agent",
    )["run_id"]
    _wait_until(lambda: store.get(parent.run_id)["status"] == "waiting_for_children")
    _wait_until(
        lambda: [store.get(child_id)["status"] for child_id in parent.child_ids]
        == ["running", "completed"]
    )
    # The sibling ended first: only the child about to be stopped keeps the parent waiting.
    assert store.get(parent.run_id)["status"] == "waiting_for_children"

    store.cancel(parent.child_ids[0])

    _wait_until(lambda: store.get(parent.run_id)["status"] == "completed")
    assert parent.segments == 2
    assert parent.outcomes == [ChildStatus.CANCELLED, ChildStatus.COMPLETED]


def _stop_rows(store: RunStore, parent_id: str, child_id: str) -> list[str]:
    """The stop rows of one child in its parent's log: the request and the end, in order."""
    subscription = store.subscribe(parent_id)
    try:
        return [
            event["data"]["event_type"]
            for event in subscription.replay
            if event["type"] == "inqtrix.agent.child.progress"
            and event["data"]["child_run_id"] == child_id
            and event["data"]["event_type"]
            in {"inqtrix.run.cancel_requested", "inqtrix.run.cancelled"}
        ]
    finally:
        subscription.close()


def test_the_stop_of_a_running_child_reaches_the_parent_log_before_its_end() -> None:
    """The parent's log says that a child was asked to stop while the child still runs.

    One row for the request; the end adds the row it always did, nothing else.
    """
    store = _store(max_concurrent=3)
    may_end = threading.Event()
    release_sibling = threading.Event()

    def stopped(handle) -> None:
        assert handle.cancel_event.wait(timeout=5.0)
        assert may_end.wait(timeout=5.0)
        handle.cancel("client_requested_cancel")

    def sibling(handle) -> None:
        assert release_sibling.wait(timeout=5.0)
        handle.complete({"answer": "zwei", "metrics": {}})

    parent = _SegmentedParent(store, [stopped, sibling])
    parent.run_id = store.submit(
        mode="research",
        workflow_contract=1,
        question="Agent-Auftrag",
        stack_name="default",
        work=on_lane(parent),
        kind="agent",
    )["run_id"]
    try:
        _wait_until(lambda: store.get(parent.run_id)["status"] == "waiting_for_children")
        _wait_until(
            lambda: [store.get(child_id)["status"] for child_id in parent.child_ids]
            == ["running", "running"]
        )
        stopped_id = parent.child_ids[0]

        store.cancel(stopped_id)

        assert store.get(stopped_id)["status"] == "running"
        assert _stop_rows(store, parent.run_id, stopped_id) == ["inqtrix.run.cancel_requested"]
        may_end.set()
        _wait_until(lambda: store.get(stopped_id)["status"] == "cancelled")
        assert _stop_rows(store, parent.run_id, stopped_id) == [
            "inqtrix.run.cancel_requested",
            "inqtrix.run.cancelled",
        ]
        assert _stop_rows(store, parent.run_id, parent.child_ids[1]) == []
    finally:
        may_end.set()
        release_sibling.set()
    _wait_until(lambda: store.get(parent.run_id)["status"] == "completed")


def test_children_run_through_a_single_slot_without_deadlock() -> None:
    """Pool of 1, parent + child, no deadlock.

    A parent that block-polls its child while holding the only execution
    slot keeps the child from ever starting and wedges the pool until
    the child deadline. Parking frees the slot: the single slot serves
    parent segment 1, then the child, then the woken parent's segment 2.
    """
    store = _store(max_concurrent=1)

    def child_work(handle) -> None:
        handle.complete({"answer": "kind fertig", "metrics": {}})

    parent = _SegmentedParent(store, [child_work])
    summary = store.submit(
        mode="research",
        workflow_contract=1,
        question="Agent-Auftrag",
        stack_name="default",
        work=on_lane(parent),
        kind="agent",
    )
    parent.run_id = summary["run_id"]
    # Re-anchor: the closure needed its own run id before dispatch; the
    # store dispatches asynchronously, so setting it here races only
    # against the submit above, which has not been dispatched yet with
    # max_concurrent=1 and an empty pool... it may already run, so wait.
    _wait_until(
        lambda: store.get(parent.run_id)["status"] == "completed",
        timeout=5.0,
    )
    assert parent.segments == 2
    child_summary = store.get(parent.child_ids[0])
    assert child_summary["status"] == "completed"


def test_parent_wakes_only_after_the_last_child() -> None:
    store = _store(max_concurrent=3)
    release_first = threading.Event()
    release_second = threading.Event()

    def child_one(handle) -> None:
        assert release_first.wait(timeout=5.0)
        handle.complete({"answer": "eins", "metrics": {}})

    def child_two(handle) -> None:
        assert release_second.wait(timeout=5.0)
        handle.complete({"answer": "zwei", "metrics": {}})

    parent = _SegmentedParent(store, [child_one, child_two])
    parent.run_id = store.submit(
        mode="research",
        workflow_contract=1,
        question="Agent-Auftrag",
        stack_name="default",
        work=on_lane(parent),
        kind="agent",
    )["run_id"]
    _wait_until(
        lambda: store.get(parent.run_id)["status"]
        == "waiting_for_children"
    )
    release_first.set()
    _wait_until(
        lambda: store.get(parent.child_ids[0])["status"] == "completed"
    )
    # One child done, one outstanding: the parent must still wait.
    assert store.get(parent.run_id)["status"] == "waiting_for_children"
    release_second.set()
    _wait_until(
        lambda: store.get(parent.run_id)["status"] == "completed"
    )
    assert parent.segments == 2


def test_park_self_heals_when_children_finished_first() -> None:
    """Lost-wakeup race: the last child terminates BEFORE the park."""
    store = _store(max_concurrent=2)
    park_gate = threading.Event()

    def child_work(handle) -> None:
        handle.complete({"answer": "kind fertig", "metrics": {}})

    parent = _SegmentedParent(store, [child_work], park_gate=park_gate)
    parent.run_id = store.submit(
        mode="research",
        workflow_contract=1,
        question="Agent-Auftrag",
        stack_name="default",
        work=on_lane(parent),
        kind="agent",
    )["run_id"]
    _wait_until(lambda: len(parent.child_ids) == 1)
    _wait_until(
        lambda: store.get(parent.child_ids[0])["status"] == "completed"
    )
    # The child is terminal; its wake probe found the parent RUNNING
    # and no-oped. Only NOW does the parent park — the park-time
    # self-heal must flip it straight back instead of hanging.
    park_gate.set()
    _wait_until(
        lambda: store.get(parent.run_id)["status"] == "completed"
    )
    assert parent.segments == 2


def test_cancel_of_parked_parent_cascades_and_never_resumes() -> None:
    store = _store(max_concurrent=2)
    hold_child = threading.Event()

    def child_work(handle) -> None:
        # Cancelled before this fires; guard against a hung test.
        hold_child.wait(timeout=5.0)
        if handle.cancel_event.is_set():
            handle.cancel("cancelled")
            return
        handle.complete({"answer": "kind", "metrics": {}})

    parent = _SegmentedParent(store, [child_work])
    parent.run_id = store.submit(
        mode="research",
        workflow_contract=1,
        question="Agent-Auftrag",
        stack_name="default",
        work=on_lane(parent),
        kind="agent",
    )["run_id"]
    _wait_until(
        lambda: store.get(parent.run_id)["status"]
        == "waiting_for_children"
    )
    store.cancel(parent.run_id)
    hold_child.set()
    _wait_until(
        lambda: store.get(parent.run_id)["status"] == "cancelled"
    )
    _wait_until(
        lambda: store.get(parent.child_ids[0])["status"] == "cancelled"
    )
    # The cascaded child terminal writes must not resurrect the parent.
    time.sleep(0.1)
    assert store.get(parent.run_id)["status"] == "cancelled"
    assert parent.segments == 1


def test_children_wait_ttl_cancels_with_children_timeout_reason() -> None:
    store = _store(max_concurrent=2, waiting_ttl_seconds=0.2)
    hold_child = threading.Event()

    def child_work(handle) -> None:
        hold_child.wait(timeout=10.0)
        handle.cancel("cancelled")

    parent = _SegmentedParent(store, [child_work])
    parent.run_id = store.submit(
        mode="research",
        workflow_contract=1,
        question="Agent-Auftrag",
        stack_name="default",
        work=on_lane(parent),
        kind="agent",
    )["run_id"]
    _wait_until(
        lambda: store.get(parent.run_id)["status"]
        == "waiting_for_children"
    )
    # The TTL sweep runs lazily on store touches; poll until it fires.
    _wait_until(
        lambda: store.get(parent.run_id)["status"] == "cancelled",
        timeout=5.0,
    )
    subscription = store.subscribe(parent.run_id)
    reasons = [
        event["data"].get("reason")
        for event in subscription.replay
        if event["type"] == "inqtrix.run.cancelled"
    ]
    assert "children_timeout" in reasons
    hold_child.set()


def test_per_user_cap_bounds_only_the_noisy_subject() -> None:
    """1.3: the fairness cap is per-subject; others keep their share.

    Waiting (parked) runs hold no slot and must not eat the budget.
    """
    from inqtrix.runs.records import RunPerUserLimit

    store = _store(max_concurrent=1, max_concurrent_per_user=2)
    hold = threading.Event()

    def slow_work(handle) -> None:
        hold.wait(timeout=10.0)
        handle.complete({"answer": "ok", "metrics": {}})

    def submit(user_id: uuid.UUID):
        return store.submit(
            mode="research",
            workflow_contract=1,
            question="F",
            stack_name="default",
            work=on_lane(slow_work),
            created_by_user_id=user_id,
        )

    try:
        submit(USER_A)
        submit(USER_A)
        with pytest.raises(RunPerUserLimit):
            submit(USER_A)
        # Another subject is not starved by user-a's burst.
        submit(USER_B)
        # Anonymous submissions are never capped.
        store.submit(
            mode="research",
            workflow_contract=1,
            question="F", stack_name="default", work=on_lane(slow_work)
        )
    finally:
        hold.set()


def test_per_user_cap_ignores_parked_runs() -> None:
    """A parked root and its executing child both leave the two personal slots free."""
    from inqtrix.runs.records import RunPerUserLimit

    store = _store(max_concurrent=3, max_concurrent_per_user=2)
    hold_child = threading.Event()
    hold_filler = threading.Event()

    def child_work(handle) -> None:
        hold_child.wait(timeout=10.0)
        handle.complete({"answer": "kind", "metrics": {}})

    def filler_work(handle) -> None:
        hold_filler.wait(timeout=10.0)
        handle.complete({"answer": "x", "metrics": {}})

    def submit_filler():
        return store.submit(
            mode="research",
            workflow_contract=1,
            question="F",
            stack_name="default",
            work=on_lane(filler_work),
            created_by_user_id=USER_A,
            created_by_tenant_id="default",
        )

    parent = _SegmentedParent(store, [child_work], child_sub=USER_A)
    try:
        parent_run_id = store.submit(
            mode="research",
            workflow_contract=1,
            question="Agent",
            stack_name="default",
            work=on_lane(parent),
            kind="agent",
            created_by_user_id=USER_A,
            created_by_tenant_id="default",
        )["run_id"]
        _wait_until(
            lambda: store.get(
                parent_run_id, visible_to=_visible_to(USER_A)
            )["status"]
            == "waiting_for_children"
        )
        submit_filler()
        submit_filler()
        with pytest.raises(RunPerUserLimit):
            submit_filler()
        hold_child.set()
        _wait_until(lambda: store.get(parent.run_id, visible_to=_visible_to(USER_A))["status"] == "queued")
        hold_filler.set()
        _wait_until(
            lambda: store.get(
                parent.run_id, visible_to=_visible_to(USER_A)
            )["status"] == "completed"
        )
        store.submit(
            mode="research",
            workflow_contract=1,
            question="F",
            stack_name="default",
            work=lambda handle: handle.complete(
                {"answer": "x", "metrics": {}}
            ),
            created_by_user_id=USER_A,
            created_by_tenant_id="default",
        )
    finally:
        hold_child.set()
        hold_filler.set()


def test_the_root_counts_once_and_its_children_always_fit_the_personal_limit():
    from inqtrix.runs.records import RunPerUserLimit

    store = _store(max_concurrent=4, max_concurrent_per_user=1)
    release = threading.Event()
    child_started = threading.Event()

    def blocking(handle):
        assert release.wait(timeout=5)
        handle.complete({"answer": "ok"})

    def child(handle):
        child_started.set()
        blocking(handle)

    def root():
        return store.submit(
            mode="research", workflow_contract=1, question="Agent", stack_name="default",
            work=on_lane(blocking), kind="agent", created_by_user_id=USER_A,
        )["run_id"]

    try:
        parent = root()
        with pytest.raises(RunPerUserLimit):
            root()
        _submit_child(store, parent, child, created_by_user_id=USER_A)
        assert child_started.wait(3)
    finally:
        release.set()


@pytest.mark.parametrize("expire", [False, True])
def test_a_cancelled_parent_keeps_its_account_until_the_last_child_settles(expire):
    from inqtrix.harness import BUDGET_TRANSITIONS
    from inqtrix.harness.contracts.budget import BudgetLimits, RootBudget
    from inqtrix.runs.records import RunActive

    store = _store(max_concurrent=2)
    store.budget_transitions = BUDGET_TRANSITIONS
    stopping, release = threading.Event(), threading.Event()

    def child(handle):
        assert handle.cancel_event.wait(5)
        stopping.set()
        assert release.wait(5)
        handle.cancel("parent_cancelled")

    parent = _SegmentedParent(store, [child])
    rid = store.submit(
        mode="agent_kernel", workflow_contract=1, question="Auftrag", stack_name="default",
        kind="agent", work=on_lane(parent), root_budget=RootBudget(tier="tief", limits=BudgetLimits()),
    )["run_id"]
    try:
        _wait_until(lambda: store.get(rid)["status"] == "waiting_for_children")
        _wait_until(lambda: store.get(parent.child_ids[0])["status"] == "running")
        store.cancel(rid)
        assert stopping.wait(5)
        assert store.get(rid)["status"] == "cancelled"
        if expire:
            with store._lock:
                store._records[rid].finished_monotonic -= 60
            store.sweep()
        else:
            with pytest.raises(RunActive):
                store.delete(rid)
        assert store.budget_accounts[rid].children_active == 1
    finally:
        release.set()
    _wait_until(lambda: store.budget_accounts[parent.child_ids[0]].folded)
    if expire:
        store.sweep()
    else:
        store.delete(rid)
    assert rid not in store.budget_accounts
