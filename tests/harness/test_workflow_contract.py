"""The declared workflows: the registry of the modes, their definitions and their runners."""

from __future__ import annotations

import pytest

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


def test_a_second_workflow_with_the_same_id_fails_loudly():
    registry = WorkflowRegistry()
    registry.register(_definition())

    with pytest.raises(ValueError, match="already registered"):
        registry.register(_definition())


def test_an_unknown_workflow_names_the_registered_ones():
    with pytest.raises(UnknownWorkflow, match="Available: research, direct_llm"):
        build_default_registry().workflow("missing")


def test_the_public_list_carries_only_what_a_client_reads():
    assert build_default_registry().manifest() == [
        {"id": "research", "display_name": "Web Research", "supports_chat_completions": True},
        {"id": "direct_llm", "display_name": "Direct LLM", "supports_chat_completions": True},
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
        "agent_kernel": ("agent_kernel", False, frozenset({"research", "knowledge", "agent_kernel"})),
    }
