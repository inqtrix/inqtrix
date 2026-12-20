"""The kernel's side of the approval gates: the table it compiles from the tools' rules.

The decisions themselves hold the frozen raster (``test_gate_raster``); here stand the edges of
the kernel's own part: a kernel without the catalog of its generated tools, the state it folds
for a rule, and the view of a call.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from inqtrix.agents.kernel.deps import KernelDeps
from inqtrix.harness.runtime.middleware.approval import call_view, interrupt_config_for
from inqtrix.harness import always_gated_tools
from inqtrix.harness import PluginRegistry
from inqtrix.harness.contracts.operations import ApprovalRule, GateMode, GateState, ModelToolSpec
from inqtrix.harness.contracts.plugins import PLUGIN_CONTRACT_VERSION, PluginManifest
from tests._catalog import declared_catalog, kernel_model_tools
from tests.harness.dispatch_probe import answering, spec

GATED_UNLESS_AUTONOMOUS = ApprovalRule(strict=GateMode.GATE, balanced=GateMode.GATE, autonomous=GateMode.FREE)


def test_without_a_catalog_no_tool_gates():
    for mode in ("strict", "balanced", "autonomous"):
        assert interrupt_config_for(mode, None) is None
    assert always_gated_tools(None) == frozenset()
    with pytest.raises(ValueError, match="Unknown autonomy mode: 'balancd'"):
        interrupt_config_for("balancd", None)


def test_a_kernel_without_the_catalog_of_its_generated_tools_is_refused():
    """A generated tool without its rule would run without a question in every mode."""
    from inqtrix.agents.kernel.algorithm import KernelAgentAlgorithm

    with pytest.raises(ValueError, match="No approval rule for the generated tools"):
        KernelAgentAlgorithm(control_store=None, checkpointer=None, platform=None, model_tools=kernel_model_tools(None))

    KernelAgentAlgorithm(
        control_store=None, checkpointer=None, platform=None,
        model_tools=kernel_model_tools(None), tool_catalog=declared_catalog(),
    )


def test_the_tools_gated_in_every_mode_come_from_the_declared_catalog():
    # None: a proposal to an editor document asks only in the strict mode.
    assert always_gated_tools(declared_catalog()) == frozenset()


def test_a_segments_state_is_folded_from_what_the_kernel_knows_of_it():
    known = SimpleNamespace(
        tool_grants=frozenset({"web_instant", "search_project_knowledge"}),
        knowledge_scope_explicit=True,
        editor_read_modes={"ed_a": "collaboration", "ed_b": "markdown"},
    )
    assert KernelDeps.gate_state(known, "search_project_knowledge") == GateState(
        granted_tools=frozenset({"web_instant", "search_project_knowledge"}),
        knowledge_scope_picked=True,
        knowledge_search_granted=True,
        collaboration_documents=frozenset({"ed_a"}),
    )
    # A catalog without the knowledge search names no tool whose grant could count.
    assert KernelDeps.gate_state(known, "").knowledge_search_granted is False
    # A segment that knows nothing yet frees no call.
    fresh = KernelDeps(
        run_id="run_gate", control=None, platform=None, llm=None, model=None, reasoning_effort=None, timeout=1.0
    )
    assert fresh.gate_state("search_project_knowledge") == GateState()


@pytest.mark.parametrize(
    "request_",
    [SimpleNamespace(), SimpleNamespace(tool_call=None), SimpleNamespace(tool_call={"args": ["no", "mapping"]})],
    ids=["no-call", "empty-call", "arguments-that-are-no-mapping"],
)
def test_a_call_without_readable_arguments_reaches_a_rule_with_none(request_):
    """A rule reads arguments by key; whatever the model sent instead must not fail the question."""
    view = call_view("web_instant", request_, None)

    assert (view.name, dict(view.args), view.runs) == ("web_instant", {}, True)


# What /v1/capabilities publishes per autonomy mode, as it stood while the kernel wrote its table by hand.
PUBLISHED = {
    "strict": {
        "kernel_gated_tools": [
            "analyze_document", "delegate_batch", "load_skill", "propose_editor_patch", "read_canvas",
            "read_context", "read_editor_document", "read_project_document", "read_research_report",
            "run_web_research", "search_context", "search_editor_document", "search_project_knowledge",
            "web_instant", "write_canvas",
        ],
        "kernel_conditional_tools": [],
        "kernel_always_gated": [],
    },
    "balanced": {
        "kernel_gated_tools": ["delegate_batch", "load_skill", "run_web_research", "web_instant"],
        "kernel_conditional_tools": ["search_project_knowledge"],
        "kernel_always_gated": [],
    },
    "autonomous": {
        "kernel_gated_tools": [],
        "kernel_conditional_tools": [],
        "kernel_always_gated": [],
    },
}


@pytest.mark.parametrize("mode", list(PUBLISHED))
def test_the_published_gates_of_a_mode_follow_the_table_the_kernel_compiles(mode):
    """The composer's overview reads these lists: a tool that asks only on a path the user can avoid
    is published as conditional, and one no grant frees as always gated."""
    from inqtrix.server.routers.capabilities import _permission_mode_entry

    assert _permission_mode_entry(mode, declared_catalog()) == PUBLISHED[mode]


def test_the_published_gates_never_stand_on_a_missing_catalog():
    """Without the catalog only the kernel's own two tools would be published as gated."""
    from inqtrix.server.routers.capabilities import _permission_mode_entry

    with pytest.raises(RuntimeError, match="need the catalog that declares the model's tools"):
        _permission_mode_entry("balanced", None)


def test_a_rule_reads_the_arguments_of_a_call_and_cannot_change_them():
    """The view holds its own mapping: a condition that wrote into it would change what the tool then runs with."""
    sent = {"query": "x"}

    view = call_view("web_instant", SimpleNamespace(tool_call={"args": sent}), None)

    with pytest.raises(TypeError):
        view.args["query"] = "y"  # type: ignore[index]
    assert (dict(view.args), sent) == ({"query": "x"}, {"query": "x"})


def test_the_card_rule_reads_a_call_without_a_tool_call_like_the_table():
    from inqtrix.harness.runtime.middleware.approval import _as_shown

    from tests.agents.gate_raster import gate_runtime

    assert _as_shown(None)(SimpleNamespace(tool_call=None, runtime=gate_runtime())) is True


def _one_operation(version: int, approval: ApprovalRule | None = None) -> PluginRegistry:
    probe = dataclasses.replace(
        spec("probe.read", answering()),
        version=version,
        model_tool=ModelToolSpec(name="probe_read", description="A probe."),
    )
    registry = PluginRegistry()
    registry.register_plugin(
        PluginManifest(
            plugin_id="alpha",
            version="1.0.0",
            contract_version=PLUGIN_CONTRACT_VERSION,
            namespaces=("probe",),
            requires=(),
            operations=(probe if approval is None else dataclasses.replace(probe, approval=approval),),
        )
    )
    registry.freeze()
    return registry


def test_the_stamp_of_the_gates_holds_for_the_same_rules_and_changes_with_any_of_them(monkeypatch):
    """A card asked under other rules must be told from one asked under these: after an update of the
    server, and in no other case."""
    from inqtrix.harness import approval

    # Two catalogs built apart, as two processes build them, give one stamp.
    balanced = approval.gate_stamp("balanced", declared_catalog())
    assert balanced == approval.gate_stamp("balanced", declared_catalog())
    assert len({balanced, approval.gate_stamp("strict", declared_catalog()), approval.gate_stamp("autonomous", declared_catalog())}) == 3
    # The version of the operation behind a tool is part of it.
    assert approval.gate_stamp("strict", _one_operation(1)) != approval.gate_stamp("strict", _one_operation(2))
    assert approval.operation_of(_one_operation(2), "probe_read") == ("probe.read", 2)
    assert approval.operation_of(declared_catalog(), "no_such_tool") == ("", 0)
    # So is a tool's rule, and so are the decisions a card offers.
    assert approval.gate_stamp("balanced", _one_operation(2, GATED_UNLESS_AUTONOMOUS)) != approval.gate_stamp(
        "balanced", _one_operation(2)
    )
    monkeypatch.setattr(approval, "GATE_DECISIONS", ("approve", "reject"))
    assert approval.gate_stamp("balanced", declared_catalog()) != balanced
    with pytest.raises(ValueError, match="Unknown autonomy mode"):
        approval.gate_stamp("balancd", declared_catalog())


def test_the_stamp_is_built_from_the_entry_the_workflow_pins_hold():
    """A parked approval finds its rules again through this form; the workflow pins hold an example of it."""
    from inqtrix.harness import approval
    from inqtrix.harness import interrupt_config_hash

    catalog = _one_operation(2)
    entries = {
        name: approval.gate_stamp_entry(rule, "strict", *approval.operation_of(catalog, name))
        for name, rule in approval.tool_rules(catalog).items()
    }

    assert "probe_read" in entries
    assert approval.gate_stamp("strict", catalog) == interrupt_config_hash("strict", entries)


def test_a_graph_compiled_under_other_approval_rules_is_another_graph():
    from inqtrix.harness import approval
    from inqtrix.agents.kernel.algorithm import KernelAgentAlgorithm
    from tests._catalog import kernel_tooling

    sources = SimpleNamespace(web="available", knowledge="available")

    def _key(kernel, profile=None):
        return kernel._graph_key("balanced", source_policy=sources, profile=profile)

    kernel = KernelAgentAlgorithm(control_store=None, checkpointer=None, platform=None, **kernel_tooling(_one_operation(2)))
    assert approval.gate_stamp("balanced", declared_catalog(_one_operation(2))) in _key(kernel)
    # A role gates nothing: its graph does not depend on the rules.
    assert _key(kernel, profile=SimpleNamespace(name="reviewer")) == ("", "", "available", "available", "reviewer")

    other = KernelAgentAlgorithm(
        control_store=None, checkpointer=None, platform=None,
        **kernel_tooling(_one_operation(2, GATED_UNLESS_AUTONOMOUS)),
    )
    assert _key(other) != _key(kernel)


@pytest.mark.parametrize("autonomy", ["strict", "balanced", "autonomous"])
def test_the_kernels_snapshot_names_the_runs_mode_for_the_calls_of_a_workflow(autonomy):
    """Dispatch asks a workflow's call in the run's mode; without it the call would be asked in every mode."""
    from inqtrix.agents.presets import TIER_PRESETS
    from inqtrix.agents.kernel.deps import kernel_policy

    deps = SimpleNamespace(
        work_profile=None, preset=TIER_PRESETS["standard"], allowed_tool_union=None, autonomy=autonomy,
        source_policy=SimpleNamespace(web="available", knowledge="available"), child_workflows=frozenset(),
    )

    assert kernel_policy(deps).autonomy == autonomy
