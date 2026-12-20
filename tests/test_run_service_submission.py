"""Native-run submission contracts that must survive worker replay."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from inqtrix.settings import AgentSettings, Settings
from inqtrix.services.run_service import RunService


class _Registry:
    def __init__(self, contract_version: int = 1) -> None:
        from dataclasses import replace
        from inqtrix.research.web_research import research_workflow

        self.definition = replace(research_workflow(), contract_version=contract_version)

    def workflow(self, _mode: str) -> object:
        return self.definition


class _Store:
    def __init__(self) -> None:
        self.submission: dict[str, Any] = {}

    def submit(self, **kwargs: Any) -> dict[str, Any]:
        self.submission = kwargs
        return {"run_id": "run-effective-settings"}


def _runtime() -> SimpleNamespace:
    return SimpleNamespace(settings=Settings())


def _resolved(*, tier: str) -> SimpleNamespace:
    return SimpleNamespace(
        mode="agent_kernel",
        stack_name="",
        agent_overrides={},
        knowledge_filters={},
        budget_checkpoint=None,
        agent_settings=AgentSettings(tier=tier),
    )


def test_agent_submission_persists_effective_tier_for_worker_replay() -> None:
    store = _Store()
    service = RunService(
        registry=_Registry(),
        runtime=_runtime(),
        run_store=store,
    )

    service.submit(
        question="Research",
        history="",
        messages=[],
        resolved=_resolved(tier="tief"),
        workspace_id="workspace-a",
        kind="agent",
    )

    assert store.submission["agent_overrides"]["tier"] == "tief"
    assert (
        store.submission["request_payload"]["body"]["agent_overrides"]
        == {"tier": "tief"}
    )


def test_a_run_is_bound_to_the_contract_its_algorithm_carries() -> None:
    store = _Store()
    service = RunService(
        registry=_Registry(contract_version=3),
        runtime=_runtime(),
        run_store=store,
    )

    service.submit(
        question="Research",
        history="",
        messages=[],
        resolved=_resolved(tier="tief"),
        workspace_id=None,
    )

    assert store.submission["mode"] == "agent_kernel"
    assert store.submission["workflow_contract"] == 3


def test_standard_submission_keeps_explicit_override_summary_shape() -> None:
    store = _Store()
    service = RunService(
        registry=_Registry(),
        runtime=_runtime(),
        run_store=store,
    )

    service.submit(
        question="Research",
        history="",
        messages=[],
        resolved=_resolved(tier="tief"),
        workspace_id=None,
    )

    assert store.submission["agent_overrides"] == {}


def test_delegated_research_recency_is_persisted_for_worker_replay() -> None:
    store = _Store()
    service = RunService(
        registry=_Registry(),
        runtime=_runtime(),
        run_store=store,
    )

    service.submit(
        question="Research",
        history="",
        messages=[],
        resolved=_resolved(tier="tief"),
        workspace_id="workspace-a",
        kind="agent_child",
        web_recency="year",
    )

    assert store.submission["request_payload"]["body"]["web_recency"] == "year"


def test_canvas_context_is_persisted_for_worker_replay() -> None:
    """Payload proof: the attachment survives as its OWN body field.

    Never in ``question`` (clipped at persistence, leaks into share-inbox
    titles) and never in the summary override channel.
    """
    from inqtrix.harness.contracts.results import CanvasContext

    store = _Store()
    service = RunService(
        registry=_Registry(),
        runtime=_runtime(),
        run_store=store,
    )
    context = CanvasContext.model_validate(
        {
            "artifact_id": "art_ctx1",
            "revision": 3,
            "comments": [
                {
                    "artifact_id": "art_ctx1",
                    "revision": 3,
                    "quote": "Der Umsatz stieg.",
                    "comment": "Bitte Zahl ergaenzen.",
                }
            ],
        }
    )

    service.submit(
        question="Arbeite die Kommentare ein.",
        history="",
        messages=[],
        resolved=_resolved(tier="standard"),
        workspace_id="workspace-a",
        kind="agent",
        canvas_context=context,
    )

    body = store.submission["request_payload"]["body"]
    assert body["canvas_context"] == context.model_dump(mode="json")
    assert store.submission["question"] == "Arbeite die Kommentare ein."
    assert "canvas_context" not in store.submission["agent_overrides"]


def test_without_canvas_context_the_replay_body_carries_no_key() -> None:
    store = _Store()
    service = RunService(
        registry=_Registry(),
        runtime=_runtime(),
        run_store=store,
    )
    service.submit(
        question="Frage",
        history="",
        messages=[],
        resolved=_resolved(tier="standard"),
        workspace_id="workspace-a",
        kind="agent",
    )
    assert "canvas_context" not in store.submission["request_payload"]["body"]


def test_the_interface_language_is_persisted_for_worker_replay() -> None:
    bodies = []
    for ui_language in ("de", ""):
        store = _Store()
        service = RunService(registry=_Registry(), runtime=_runtime(), run_store=store)
        service.submit(
            question="Frage",
            history="",
            messages=[],
            resolved=_resolved(tier="standard"),
            workspace_id="workspace-a",
            ui_language=ui_language,
        )
        bodies.append(store.submission["request_payload"]["body"])
    assert (bodies[0]["ui_language"], "ui_language" in bodies[1]) == ("de", False)


def test_the_users_time_zone_is_persisted_for_worker_replay() -> None:
    """The worker rebuilds every segment's request from this body: without
    the zone there, a run in the worker dated its prompts in the operator's
    zone whatever the browser sent."""
    bodies = []
    for time_zone in ("Europe/Berlin", ""):
        store = _Store()
        service = RunService(registry=_Registry(), runtime=_runtime(), run_store=store)
        service.submit(
            question="Frage",
            history="",
            messages=[],
            resolved=_resolved(tier="standard"),
            workspace_id="workspace-a",
            time_zone=time_zone,
        )
        bodies.append(store.submission["request_payload"]["body"])
    assert (bodies[0]["time_zone"], "time_zone" in bodies[1]) == ("Europe/Berlin", False)


def test_rule_parts_are_persisted_for_worker_replay() -> None:
    """The resolved parts ride the replay body as their own field, next
    to the composed text the writers read: a worker segment must know
    WHICH rules (and revisions) the run is frozen under without
    re-reading the catalog."""
    store = _Store()
    service = RunService(
        registry=_Registry(),
        runtime=_runtime(),
        run_store=store,
    )
    parts = [{"template_id": "pt_brief", "label": "briefing", "revision": 3}]
    service.submit(
        question="Erstelle ein Briefing.",
        history="",
        messages=[],
        resolved=_resolved(tier="standard"),
        workspace_id="workspace-a",
        kind="agent",
        report_requirement="[Rule: briefing]\nKurz.\n[End rule: briefing]",
        report_rules=parts,
    )
    body = store.submission["request_payload"]["body"]
    assert body["report_rules"] == [
        {"template_id": "pt_brief", "label": "briefing", "revision": 3}
    ]
    assert "report_rules" not in store.submission["agent_overrides"]


def test_without_rules_the_replay_body_carries_no_rule_parts() -> None:
    """A run without attached rules replays byte-identically."""
    store = _Store()
    service = RunService(
        registry=_Registry(),
        runtime=_runtime(),
        run_store=store,
    )
    service.submit(
        question="Frage",
        history="",
        messages=[],
        resolved=_resolved(tier="standard"),
        workspace_id="workspace-a",
        kind="agent",
        report_requirement="[Free requirement]\nKurz.",
    )
    assert "report_rules" not in store.submission["request_payload"]["body"]


def test_an_incognito_ask_is_marked_in_the_payload_the_execution_reads() -> None:
    """The execution and the retention sweep read the persisted request, not
    the HTTP call: an incognito ask carries its flag there, and an ordinary
    ask carries none."""
    store = _Store()
    service = RunService(
        registry=_Registry(),
        runtime=_runtime(),
        run_store=store,
    )
    resolved = SimpleNamespace(
        mode="knowledge",
        stack_name="",
        agent_overrides={},
        knowledge_filters={},
        agent_settings=AgentSettings(),
        budget_checkpoint=None,
    )

    service.submit(
        question="Frage", history="", messages=[], resolved=resolved,
        workspace_id=None, incognito=True,
    )
    assert store.submission["request_payload"]["body"]["incognito"] is True

    service.submit(
        question="Frage", history="", messages=[], resolved=resolved,
        workspace_id=None,
    )
    assert "incognito" not in store.submission["request_payload"]["body"]


def test_direct_submission_obeys_the_deployment_autonomy_switch() -> None:
    import pytest
    from fastapi import HTTPException

    store = _Store()
    runtime = _runtime()
    runtime.settings.agent_platform.allow_autonomous = False
    service = RunService(registry=_Registry(), runtime=runtime, run_store=store)
    with pytest.raises(HTTPException) as refusal:
        service.submit(
            question="Example", history="", messages=[], resolved=_resolved(tier="standard"),
            workspace_id=None, kind="agent", autonomy="autonomous",
        )
    assert refusal.value.status_code == 403
    assert refusal.value.detail["error"]["type"] == "autonomy_not_allowed"
    assert not store.submission


def test_submission_keeps_the_resolved_limits_out_of_the_replay_body():
    from inqtrix.harness.contracts.budget import BudgetMeter as M

    store = _Store()
    runtime = _runtime()
    runtime.settings.quota.max_tokens_per_run = 100
    service = RunService(registry=_Registry(), runtime=runtime, run_store=store)
    resolved = _resolved(tier="tief")
    for mode, tier, cap, calls in (
        ("agent_kernel", "tief", 120, 150), ("direct_llm", "direct_llm", 80, 2),
        ("research", "research", 80, None), ("knowledge", "knowledge", 80, None),
    ):
        resolved.mode = mode
        service.submit(
            question="Work", history="", messages=[], resolved=resolved, workspace_id=None,
            kind="agent" if mode == "agent_kernel" else "standard", token_budget=cap,
        )
        budget = store.submission["root_budget"]
        assert budget.tier == tier and budget.limits.total_tokens == min(cap, 100)
        assert budget.limits.limits.get(M.MODEL_CALLS) == calls
        assert "root_budget" not in store.submission["request_payload"]["body"]
    # Only the parent account supplies a child's capacity.
    child_service = RunService(registry=_Registry(), runtime=SimpleNamespace(), run_store=store)
    child_service.submit(
        question="Work", history="", messages=[], resolved=resolved, workspace_id=None,
        kind="agent_child", parent_run_id="parent", root_run_id="parent",
    )
    assert store.submission["root_budget"] is None


def test_only_the_public_run_ceiling_is_shared_even_when_the_monthly_allowance_is_tighter():
    from inqtrix.harness.contracts.budget import BudgetView

    store = _Store()
    runtime = _runtime()
    service = RunService(registry=_Registry(), runtime=runtime, run_store=store)
    resolved = _resolved(tier="tief")
    resolved.mode = "agent_kernel"
    for global_cap, requested, remaining, public in (
        (100, 37, 80, 37), (100, 80, 37, 80), (100, 120, 37, 100), (0, None, 37, None),
    ):
        runtime.settings.quota.max_tokens_per_run = global_cap
        service.submit(
            question="Work", history="", messages=[], resolved=resolved, workspace_id=None,
            kind="agent", token_budget=requested, remaining_tokens=remaining,
        )
        account = store.submission["root_budget"].account("root")
        view = BudgetView.from_account(account, now=0)
        assert account.limits.total_tokens == min(remaining, public or remaining)
        assert account.limits.token_extension_ceiling is None
        assert account.limits.run_token_ceiling == view.run_token_ceiling == public
        assert "total_tokens" not in view.model_dump()
