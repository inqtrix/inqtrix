"""The host's child-run port: a child starts once per origin key and inherits what its parent may.

The kernel's child tools and its review role start their children through
:class:`inqtrix.services.child_runs.ServiceChildRunPort`. These tests drive the port
directly, over a run service that records what it was asked to queue. Two racing calls
on a real run store are proven in ``tests/storage/test_child_runs_postgres.py``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from inqtrix.harness.contracts.context import PolicySnapshot
from inqtrix.harness.contracts.results import WorkHandover
from inqtrix.harness.contracts.errors import ErrorCode, OperationError
from inqtrix.harness.contracts.workflows import _TERMINAL_STATUS, ChildOutcome, ChildRequest, ChildStatus
from inqtrix.runs.records import RunQueueFull
from inqtrix.runs.shared import TERMINAL_RUN_STATUS_VALUES
from inqtrix.services.child_runs import QUEUE_FULL_TEXT, ServiceChildRunPort

def _parent(
    *, collections: frozenset[str] | None = None, stack: str = "", tier: str = "", policy: PolicySnapshot | None = None
) -> SimpleNamespace:
    """The parent's context, as far as the port reads it: the rules of the call included."""
    return SimpleNamespace(
        run_id="run_parent",
        session_id="sess",
        stack_name=stack,
        pins=SimpleNamespace(workspace_id="ws", knowledge_collection_ids=collections),
        policy=policy
        or PolicySnapshot(tier=tier, autonomy="balanced", source_access={"web": "available", "knowledge": "available"}),
    )


PARENT = _parent()


class _Store:
    """The run store as the port reads it: the parent's children and one child's row."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.status = "running"
        self.error: dict[str, Any] | None = None
        self.parent_run_id = "run_parent"

    async def achildren(self, run_id: str) -> list[dict[str, Any]]:
        return list(self.rows)

    async def aget(self, run_id: str, *, visible_to: Any = None) -> dict[str, Any]:
        return {
            "run_id": run_id,
            "mode": "research",
            "status": self.status,
            "error": self.error,
            "parent_run_id": self.parent_run_id,
        }


class _Runs:
    """The run service: what it was asked to queue, or a full queue."""

    def __init__(self, *, full: bool = False) -> None:
        self.run_store = _Store()
        self.submissions: list[dict[str, Any]] = []
        self.full = full

    async def asubmit(self, **arguments: Any) -> dict[str, Any]:
        if self.full:
            raise RunQueueFull("the run queue is full")
        self.submissions.append(arguments)
        run_id = f"run_child_{len(self.submissions)}"
        self.run_store.rows.append({"run_id": run_id, "origin_key": arguments["origin_key"]})
        return {"run_id": run_id}


class _Resolver:
    """Records what each child is resolved with."""

    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []

    def resolve(self, payload: dict[str, Any], *, child: bool = False) -> Any:
        assert child
        self.payloads.append(payload)
        return SimpleNamespace(knowledge_filters=dict(payload.get("knowledge_filters") or {}))


def _port(runs: _Runs, resolver: _Resolver, **parent: Any) -> ServiceChildRunPort:
    """The port of one parent run; *parent* overrides what the parent passes on."""
    fields: dict[str, Any] = {
        "principal": None,
        "visible_to": None,
        "model_overrides": {},
        "knowledge_scope_explicit": False,
        "knowledge_scope": None,
        "answer_language_code": "",
    }
    return ServiceChildRunPort(run_service=runs, resolver=resolver, **{**fields, **parent})


def test_a_second_call_with_the_same_origin_key_finds_the_first_child() -> None:
    """A tool runs again from the top after its park; it finds its child instead of starting a second."""
    runs = _Runs()
    port = _port(runs, _Resolver())
    request = ChildRequest(origin_key="call_1", workflow_id="research", question="Aktuelle Urteile?")
    first = asyncio.run(port.submit_once(PARENT, request))
    second = asyncio.run(port.submit_once(PARENT, request))
    assert (first, second) == ("run_child_1", "run_child_1")
    assert len(runs.submissions) == 1


def test_find_names_the_child_of_a_key_and_submits_nothing() -> None:
    """A call that runs again reads which of its children exist; the read must not start one."""
    runs = _Runs()
    port = _port(runs, _Resolver())
    assert asyncio.run(port.find(PARENT, "call_1")) is None
    started = asyncio.run(port.submit_once(PARENT, ChildRequest(origin_key="call_1", workflow_id="research", question="Q")))
    assert asyncio.run(port.find(PARENT, "call_1")) == started
    assert asyncio.run(port.find(PARENT, "call_2")) is None
    assert len(runs.submissions) == 1


def test_a_full_run_queue_starts_nothing_and_says_so() -> None:
    """The caller reads why nothing started; a later call may try again."""
    runs = _Runs(full=True)
    port = _port(runs, _Resolver())
    with pytest.raises(OperationError) as raised:
        asyncio.run(port.submit_once(PARENT, ChildRequest(origin_key="call_1", workflow_id="research", question="Q")))
    error = raised.value
    assert (error.code, error.message, error.http_status) == (ErrorCode.RESOURCE_UNAVAILABLE, QUEUE_FULL_TEXT, 429)
    assert runs.submissions == []


def test_a_child_cannot_request_a_different_execution_tier() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="tier"):
        ChildRequest.model_validate({
            "origin_key": "call_1", "workflow_id": "research", "question": "Q", "tier": "tief",
        })


@pytest.mark.parametrize("tier", ["standard", "gruendlich", "tief"])
def test_a_role_child_is_priced_like_the_run_that_ordered_it(tier: str) -> None:
    priced = {"tier": tier}
    runs, resolver = _Runs(), _Resolver()
    port = _port(runs, resolver, model_overrides={"model": "parent-model"})
    handover = WorkHandover(goal="Prüfe jede Ausgabe.", assignment="Fasse die Fristen zusammen.")
    asyncio.run(
        port.submit_once(
            _parent(tier=tier),
            ChildRequest(
                origin_key="role-review",
                workflow_id="agent_kernel",
                question="Prüfe jede Ausgabe.",
                role="review",
                handover=handover.model_dump(mode="json"),
            ),
        )
    )
    assert resolver.payloads[0]["agent_overrides"] == {"model": "parent-model", **priced}
    (submission,) = runs.submissions
    assert (submission["autonomy"], submission["work_profile"]) == ("autonomous", "review")
    assert submission["handover"] == handover


def test_a_knowledge_child_searches_the_parents_collections_with_its_profile_in_the_parents_language() -> None:
    """The profile and the boundary travel in one field of the child's request.

    A child that got the profile alone would have no collection to search; one
    that got the boundary alone, the wrong width. Its report appears on the
    parent's surface, so it reads the parent's answer language as its interface
    language, and it answers with the parent's model settings.
    """
    runs, resolver = _Runs(), _Resolver()
    port = _port(runs, resolver, answer_language_code="en", model_overrides={"model": "parent-model"})
    asyncio.run(
        port.submit_once(
            _parent(collections=frozenset({"col_b", "col_a"}), tier="tief"),
            ChildRequest(
                origin_key="call_1:0",
                workflow_id="knowledge",
                question="Welche Pflichten nennt die Richtlinie?",
                workflow_input={"knowledge_profile": "gruendlich"},
            ),
        )
    )
    (submission,) = runs.submissions
    filters = submission["resolved"].knowledge_filters
    assert (filters["profile"], filters["collection_ids"]) == ("gruendlich", ["col_a", "col_b"])
    assert submission["ui_language"] == "en"
    assert submission["autonomy"] == "balanced"
    assert resolver.payloads[0]["agent_overrides"] == {"model": "parent-model", "tier": "tief"}


@pytest.mark.parametrize("window", ["week", None], ids=["window", "no window"])
def test_a_research_child_carries_a_time_window_only_where_one_was_named(window: str | None) -> None:
    """A research child owns its own models and reads its own question, never the parent's language."""
    runs, resolver = _Runs(), _Resolver()
    port = _port(runs, resolver, answer_language_code="en", model_overrides={"model": "parent-model"})
    workflow_input = {"report_profile": "standard", **({"web_recency": window} if window else {})}
    asyncio.run(
        port.submit_once(
            _parent(tier="tief"),
            ChildRequest(origin_key="call_1", workflow_id="research", question="Q", workflow_input=workflow_input),
        )
    )
    (submission,) = runs.submissions
    assert ("web_recency" in submission, submission.get("web_recency")) == (window is not None, window)
    assert "ui_language" not in submission
    assert resolver.payloads[0]["agent_overrides"] == {"tier": "tief", "report_profile": "standard"}


@pytest.mark.parametrize("workflow_id", ["research", "knowledge"])
def test_a_child_dates_its_prompts_in_its_parents_zone(workflow_id: str) -> None:
    runs, resolver = _Runs(), _Resolver()
    asyncio.run(
        _port(runs, resolver, time_zone="Europe/Berlin").submit_once(
            _parent(), ChildRequest(origin_key="call_1", workflow_id=workflow_id, question="Q")
        )
    )
    (submission,) = runs.submissions
    assert submission["time_zone"] == "Europe/Berlin"


def test_a_child_runs_on_the_parents_stack_in_its_session_and_workspace() -> None:
    """A run admitted on one provider stack never fans out on the default stack's models or search."""
    runs, resolver = _Runs(), _Resolver()
    asyncio.run(
        _port(runs, resolver).submit_once(
            _parent(stack="stack-b"),
            ChildRequest(origin_key="call_1", workflow_id="research", question="Q"),
        )
    )
    (submission,) = runs.submissions
    assert resolver.payloads[0]["stack"] == "stack-b"
    assert (submission["session_id"], submission["workspace_id"]) == ("sess", "ws")
    assert (submission["parent_run_id"], submission["root_run_id"]) == ("run_parent", "run_parent")


def test_the_port_knows_every_end_state_of_a_run() -> None:
    """A terminal state the port did not know would leave its parent waiting on a finished child."""
    assert set(_TERMINAL_STATUS) == TERMINAL_RUN_STATUS_VALUES


@pytest.mark.parametrize(
    ("status", "error", "expected", "reason"),
    [
        ("running", None, ChildStatus.PENDING, ""),
        ("waiting_for_children", None, ChildStatus.PENDING, ""),
        ("completed", None, ChildStatus.COMPLETED, ""),
        ("failed", {"message": "provider timeout", "type": "AgentProviderTimeout"}, ChildStatus.FAILED, "AgentProviderTimeout"),
        ("cancelled", None, ChildStatus.CANCELLED, "cancelled"),
    ],
)
def test_a_child_stays_pending_until_its_run_ends(
    status: str, error: dict[str, str] | None, expected: ChildStatus, reason: str
) -> None:
    runs = _Runs()
    runs.run_store.status, runs.run_store.error = status, error
    outcome = asyncio.run(_port(runs, _Resolver()).outcome(PARENT, "run_child_1"))
    assert (outcome.child_run_id, outcome.status, outcome.stop_reason) == ("run_child_1", expected, reason)


@pytest.mark.parametrize(
    ("row", "status", "reason"),
    [
        ({"status": "failed", "error": {"type": "rate_limited", "message": "quota of the provider: <model text>"}},
         ChildStatus.FAILED, "rate_limited"),
        ({"status": "cancelled", "error": None}, ChildStatus.CANCELLED, "cancelled"),
        ({"status": "running"}, ChildStatus.PENDING, ""),
    ],
)
def test_one_reading_of_a_child_names_its_type_and_never_calls_a_cancelled_child_failed(row, status, reason) -> None:
    """The reason is the error's type: its message can quote the model and stays on the child's own run."""
    outcome = ChildOutcome.from_row("run_child_1", {"mode": "research", **row})

    assert (outcome.status, outcome.stop_reason) == (status, reason)


def test_a_child_inherits_tier_autonomy_and_source_access_from_the_rules_of_the_call() -> None:
    """The port reads what a child inherits of its parent's rules from the call, never from its own wiring."""
    runs, resolver = _Runs(), _Resolver()
    rules = PolicySnapshot(tier="tief", autonomy="strict", source_access={"web": "disabled", "knowledge": "available"})
    asyncio.run(
        _port(runs, resolver).submit_once(
            _parent(policy=rules), ChildRequest(origin_key="call_1", workflow_id="research", question="Q")
        )
    )
    (submission,) = runs.submissions
    assert (submission["autonomy"], submission["source_policy"]) == (
        "strict",
        {"web": "disabled", "knowledge": "available"},
    )
    assert resolver.payloads[0]["agent_overrides"] == {"tier": "tief"}


def test_a_kernel_child_without_a_role_is_refused_with_its_reason() -> None:
    """Only a role runs as a child of the kernel; a plain kernel child would be a second conversation."""
    runs, resolver = _Runs(), _Resolver()
    port = _port(runs, resolver)

    with pytest.raises(OperationError) as refused:
        asyncio.run(
            port.submit_once(
                PARENT, ChildRequest(origin_key="call_1", workflow_id="agent_kernel", question="Weiter.")
            )
        )

    assert (refused.value.code, "role" in refused.value.message, runs.submissions) == (
        ErrorCode.POLICY_DENIED, True, [],
    )


def test_the_outcome_of_a_child_of_another_run_is_refused() -> None:
    """A run reads only its own children: a child id of another run is no result of this one."""
    runs = _Runs()
    runs.run_store.parent_run_id = "run_other"

    with pytest.raises(OperationError) as refused:
        asyncio.run(_port(runs, _Resolver()).outcome(PARENT, "run_child_1"))

    assert refused.value.code == ErrorCode.INVALID_INPUT


@pytest.mark.parametrize("attempt", [4, None])
def test_the_port_hands_the_attempt_of_the_segment_to_the_run_service(attempt: int | None) -> None:
    """The store checks the parent's claim where the child is created; the port only carries the attempt."""
    runs = _Runs()
    port = _port(runs, _Resolver(), fence_attempt=attempt)

    asyncio.run(port.submit_once(PARENT, ChildRequest(origin_key="call_1", workflow_id="research", question="Q")))

    (submission,) = runs.submissions
    assert submission["expected_parent_attempt"] == attempt
