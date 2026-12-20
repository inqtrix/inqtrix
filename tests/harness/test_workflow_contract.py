"""The declared workflows: the registry of the modes, their definitions and their runners."""

from __future__ import annotations

from dataclasses import replace

import pytest

from inqtrix.harness.contracts.budget import BudgetPurpose
from inqtrix.harness.contracts.results import RunRequest
from inqtrix.harness.contracts.workflows import WorkflowDefinition
from inqtrix.harness.contracts.workflows import UnknownWorkflow, WorkflowRegistry
from inqtrix.research.web_research import WebResearchAlgorithm, research_workflow
from inqtrix.server.container import build_default_registry


class _Runner:
    async def run(self, request, *, runtime, context):
        raise NotImplementedError


def _definition(workflow_id: str = "custom", contract_version: int = 1) -> WorkflowDefinition:
    return WorkflowDefinition(
        workflow_id=workflow_id,
        contract_version=contract_version,
        display_name="Custom",
        supports_chat_completions=True,
        terminal_node="answer",
        runner=_Runner(),
    )


def test_the_default_registry_declares_the_builtins_in_presentation_order():
    assert build_default_registry().ids() == ("research", "direct_llm")


def test_the_registry_names_the_contract_each_mode_carries():
    assert build_default_registry().workflow_contracts() == {"research": 1, "direct_llm": 1}


def test_child_only_inputs_are_checked_on_submission_and_replay():
    from fastapi import HTTPException
    from pydantic import BaseModel

    from inqtrix.execution_failures import RunExecutionFailure
    from inqtrix.harness.contracts.workflows import ResumeMode
    from inqtrix.services.agent_context import AgentContextResolver
    from inqtrix.services.run_service import RunService
    from inqtrix.worker.loop import stored_run_request
    from tests.test_run_service_submission import _resolved, _runtime, _Store

    class Input(BaseModel):
        names: list[str]

    workflow = replace(
        _definition(), root_allowed=False, supports_chat_completions=False, resume=ResumeMode.RESTART, input_model=Input
    )
    registry = build_default_registry()
    registry.register(workflow)
    assert registry.restart_inputs() == {"custom": Input}
    assert registry.workflow_contracts()["custom"] == 1
    assert "custom" not in {entry["id"] for entry in registry.manifest()}
    runtime = _runtime()
    resolver = AgentContextResolver(providers=None, strategies=None, settings=runtime.settings, registry=registry)
    with pytest.raises(HTTPException) as denied:
        resolver.resolve({"mode": "custom", "child": True})
    assert denied.value.status_code == 400
    assert resolver.resolve({"mode": "custom"}, child=True).mode == "custom"

    store = _Store()
    service = RunService(registry=registry, runtime=runtime, run_store=store)
    resolved = _resolved(tier="standard")
    resolved.mode = "custom"
    fields = {"names": ["one", "two"]}
    args = dict(question="Read", history="", messages=[], resolved=resolved, principal=None, workspace_id=None)
    with pytest.raises(ValueError):
        service.submit(**args, workflow_input=fields)
    args.update(kind="agent_child", parent_run_id="parent", parent_task_id="task", origin_key="task")
    with pytest.raises(ValueError):
        service.submit(**args, workflow_input={"names": "wrong"})
    assert not store.submission
    service.submit(**args, workflow_input=fields)
    payload = store.submission["request_payload"]
    assert stored_run_request(payload, resolved, workflow, child=True).workflow_input == fields
    with pytest.raises(RunExecutionFailure):
        stored_run_request(payload, resolved, workflow, child=False)
    payload["body"]["workflow_input"] = {}
    with pytest.raises(RunExecutionFailure):
        stored_run_request(payload, resolved, workflow, child=True)


def test_a_second_workflow_with_the_same_id_fails_loudly():
    registry = WorkflowRegistry()
    registry.register(_definition())

    with pytest.raises(ValueError, match="already registered"):
        registry.register(_definition())


def test_an_unknown_workflow_names_the_registered_ones():
    with pytest.raises(UnknownWorkflow, match="Available: research, direct_llm"):
        build_default_registry().workflow("missing")


def test_the_public_list_carries_only_what_a_client_reads():
    """A workflow publishes its phases as its checklist shows them: id, text key and whether a run may leave it out."""
    assert build_default_registry().manifest() == [
        {
            "id": "research",
            "display_name": "Web Research",
            "supports_chat_completions": True,
            "phases": [
                {"phase_id": "classify", "label_key": "research.phases.classify", "optional": False},
                {"phase_id": "plan", "label_key": "research.phases.plan", "optional": True},
                {"phase_id": "search", "label_key": "research.phases.search", "optional": True},
                {"phase_id": "evaluate", "label_key": "research.phases.evaluate", "optional": True},
                {"phase_id": "answer", "label_key": "research.phases.answer", "optional": False},
            ],
        },
        {"id": "direct_llm", "display_name": "Direct LLM", "supports_chat_completions": True, "phases": []},
    ]


def test_a_custom_workflow_runs_through_its_definition():
    registry = WorkflowRegistry()
    registry.register(_definition("custom_only"))

    assert registry.workflow("custom_only").runner.__class__ is _Runner


@pytest.mark.parametrize("contract_version", [0, -1, True])
def test_a_workflow_without_a_contract_is_refused(contract_version):
    """Every run of a mode is stamped with its contract: a definition without one never registers."""
    with pytest.raises(ValueError, match="names no workflow contract"):
        _definition(contract_version=contract_version)


def test_the_research_definition_runs_the_research_engine():
    definition = research_workflow()

    assert (definition.terminal_node, definition.research_metrics) == ("answer", True)
    assert isinstance(definition.runner, WebResearchAlgorithm)


def test_web_research_child_enforces_inherited_source_policy(monkeypatch: pytest.MonkeyPatch):
    """A disabled inherited web source cannot reach the child graph."""
    invoked = False

    def fake_execute(request, context):
        nonlocal invoked
        invoked = True
        return {"answer": "should not run"}

    monkeypatch.setattr("inqtrix.research.web_research._execute_graph", fake_execute)
    request = RunRequest(
        mode="research",
        question="x",
        source_policy={"web": "disabled", "knowledge": "available"},
    )

    with pytest.raises(PermissionError, match="source_policy.web=disabled"):
        WebResearchAlgorithm().run_sync(request, runtime=None, context=None)

    assert invoked is False


def test_run_request_rejects_unsupported_delegated_web_recency() -> None:
    with pytest.raises(ValueError, match="web_recency"):
        RunRequest(
            mode="research",
            question="x",
            web_recency="hour",  # type: ignore[arg-type]
        )


def test_every_built_in_definition_declares_what_the_one_export_path_reads():
    """The run service exports every mode on one path and reads these declarations: a research export keeps its
    metrics, an agent export drops them, a completed snapshot names the workflow's own node, and only the kernel
    starts children."""
    from inqtrix.agents.kernel.algorithm import kernel_workflow
    from inqtrix.knowledge.algorithm import knowledge_workflow
    from inqtrix.research.web_research import direct_llm_workflow

    runner = object()
    declared = {
        definition.workflow_id: (definition.terminal_node, definition.research_metrics, definition.child_workflows)
        for definition in (
            research_workflow(), direct_llm_workflow(), knowledge_workflow(runner), kernel_workflow(runner)
        )
    }

    assert declared == {
        "research": ("answer", True, frozenset()),
        "direct_llm": ("direct_llm", True, frozenset()),
        "knowledge": ("knowledge", True, frozenset()),
        "agent_kernel": ("agent_kernel", False, frozenset({"research", "knowledge", "agent_kernel", "document_analysis"})),
    }


def test_the_kernel_and_research_declare_their_phases():
    """The kernel's five phases, opened by the hints of its tools and by its own turns, and research's, the nodes
    of its graph in the order a run meets them; a phase that routes its own model calls names a known route."""
    from inqtrix.agents.kernel.algorithm import kernel_workflow
    from inqtrix.graph import default_graph_config
    from inqtrix.model_routing import NODE_TIER_ASSIGNMENT

    kernel = kernel_workflow(object()).phases
    research = research_workflow().phases

    assert [(phase.phase_id, phase.label_key, phase.routing_node, phase.optional) for phase in kernel] == [
        ("research", "agent.phases.research", None, True),
        ("read_evidence", "agent.phases.readEvidence", None, True),
        ("write", "agent.phases.write", "agent_kernel", False),
        ("review", "agent.phases.review", "agent_deep_review", True),
        ("revise", "agent.phases.revise", "agent_deep_review", True),
    ]
    assert [(phase.phase_id, phase.label_key, phase.routing_node, phase.optional) for phase in research] == [
        ("classify", "research.phases.classify", "classify", False),
        ("plan", "research.phases.plan", "plan", True),
        ("search", "research.phases.search", "claim_extract", True),
        ("evaluate", "research.phases.evaluate", "evaluate", True),
        ("answer", "research.phases.answer", "answer", False),
    ]
    assert [phase.phase_id for phase in research] == list(default_graph_config(None, None, None).nodes)
    assert {phase.routing_node for phase in (*kernel, *research)} - {None} <= set(NODE_TIER_ASSIGNMENT)


def test_knowledge_declares_its_phases_at_the_steps_its_models_route():
    """Each phase routes its own model calls; scope selection and the quote check run without a model and are no
    phase. A further gate round searches again in retrieve."""
    from inqtrix.knowledge.algorithm import knowledge_workflow
    from inqtrix.model_routing import NODE_TIER_ASSIGNMENT

    phases = knowledge_workflow(object()).phases

    assert [(phase.phase_id, phase.label_key, phase.routing_node, phase.optional) for phase in phases] == [
        ("contextualize", "knowledge.phases.contextualize", "knowledge_contextualize", True),
        ("decompose", "knowledge.phases.decompose", "knowledge_decompose", True),
        ("retrieve", "knowledge.phases.retrieve", "knowledge_rerank", False),
        ("gate", "knowledge.phases.gate", "knowledge_gate", True),
        ("answer", "knowledge.phases.answer", "knowledge_answer", False),
    ]
    assert {phase.routing_node for phase in phases} <= set(NODE_TIER_ASSIGNMENT)


@pytest.mark.parametrize("purpose", [None, "other", BudgetPurpose.UNATTRIBUTED])
def test_a_phase_cannot_register_unattributed_usage(purpose):
    research = research_workflow()
    phase = research.phases[0].model_copy(update={"budget_purpose": purpose})
    registry = WorkflowRegistry()
    with pytest.raises(ValueError, match=phase.phase_id):
        registry.register(replace(research, phases=(phase,)))
    assert not registry.ids()
