"""The rule that an activated skill's tool list holds: one rule, asked by the guard of the plugin ``skills``.

A tool outside the list is refused, one checked under a reader's name passes where the reader
does, and the question to the user and the canvas reader stay free. Only the kernel's question
and a read that reaches no source may be free of the list; the catalog refuses any other.
Which calls halt the segment the manifests say.
"""

from __future__ import annotations

import dataclasses

import pytest

from inqtrix.harness import PluginRegistry, builtins_manifest
from inqtrix.harness.contracts.context import PolicySnapshot
from inqtrix.harness.contracts.evidence import SourceKind
from inqtrix.harness.contracts.operations import Effect, InterruptKind, ModelToolSpec
from inqtrix.harness.contracts.plugins import BUILTIN_PLUGIN_ID, PLUGIN_CONTRACT_VERSION, PluginManifest
from inqtrix.harness.core_guards import skill_refusal
from inqtrix.plugins.skills.manifest import SkillAllowedToolsGuard, build_manifest
from tests.harness.dispatch_probe import GATED_IN_STRICT, answering, invocation, segment, spec

SKILLS = PolicySnapshot(skill_tools=frozenset({"read_evidence", "read_project_document"}))


def _tool(name: str, **fields) -> object:
    return dataclasses.replace(
        spec("probe.read", answering()), model_tool=ModelToolSpec(name=name, description="A probe.", **fields)
    )


def test_a_tool_outside_the_activated_skills_is_refused_in_the_kernels_words():
    assert skill_refusal(SKILLS, "web_instant") == (
        "Tool web_instant is not allowed by the activated skills (allowed: read_evidence, read_project_document)."
    )
    assert skill_refusal(SKILLS, "read_evidence") is None
    assert skill_refusal(SKILLS, "cite_document_passages", check_as="read_project_document") is None
    assert skill_refusal(SKILLS, "ask_user", exempt=True) is None
    assert skill_refusal(PolicySnapshot(), "web_instant") is None


def test_the_guard_of_the_skills_plugin_asks_the_rule_with_what_the_manifest_declares():
    guard = SkillAllowedToolsGuard()
    restricted = dataclasses.replace(segment(), policy=SKILLS)

    assert build_manifest(object()).guards == (guard,)
    assert guard.deny(_tool("web_instant"), invocation("probe.read"), restricted) is not None
    assert guard.deny(_tool("cite_document_passages", skill_check_as="read_project_document"),
                      invocation("probe.read"), restricted) is None
    assert guard.deny(_tool("ask_user", skill_exempt=True, interrupts=InterruptKind.INPUT),
                      invocation("probe.read"), restricted) is None
    # Without a snapshot, or for an operation without a tool, the rule has nothing to hold.
    assert guard.deny(_tool("web_instant"), invocation("probe.read"), segment()) is None
    assert guard.deny(spec("probe.read", answering()), invocation("probe.read"), restricted) is None


def _manifest(plugin_id: str, tool: ModelToolSpec, **changes) -> PluginManifest:
    return PluginManifest(
        plugin_id=plugin_id,
        version="1.0.0",
        contract_version=PLUGIN_CONTRACT_VERSION,
        namespaces=("probe",),
        requires=(),
        operations=(dataclasses.replace(spec("probe.read", answering()), model_tool=tool, **changes),),
    )


@pytest.mark.parametrize(
    ("plugin_id", "interrupts", "changes"),
    [
        ("alpha", InterruptKind.INPUT, {}),
        (BUILTIN_PLUGIN_ID, InterruptKind.CHILDREN, {}),
        ("alpha", InterruptKind.NONE, {"effect": Effect.WRITE, "idempotent": False, "approval": GATED_IN_STRICT}),
        ("alpha", InterruptKind.NONE, {"source_kind": SourceKind.KNOWLEDGE}),
    ],
    ids=["plugin-question", "builtin-with-children", "write", "reaches-a-source"],
)
def test_only_the_question_and_a_read_without_a_source_may_be_free_of_a_skills_list(plugin_id, interrupts, changes):
    """Without the rule a plugin could slip a tool that writes, searches or starts children past every skill's restriction."""
    tool = ModelToolSpec(name="probe_tool", description="A probe.", skill_exempt=True, interrupts=interrupts)

    with pytest.raises(ValueError, match="may be free of a skill's tool list"):
        PluginRegistry().register_plugin(_manifest(plugin_id, tool, **changes))


@pytest.mark.parametrize(
    ("plugin_id", "interrupts"),
    [(BUILTIN_PLUGIN_ID, InterruptKind.INPUT), ("alpha", InterruptKind.NONE)],
    ids=["the-kernels-question", "a-read-without-a-source"],
)
def test_the_question_and_a_read_without_a_source_may_be_free_of_a_skills_list(plugin_id, interrupts):
    tool = ModelToolSpec(name="probe_tool", description="A probe.", skill_exempt=True, interrupts=interrupts)

    PluginRegistry().register_plugin(_manifest(plugin_id, tool))


def test_the_canvas_and_evidence_readers_stay_free_under_a_skills_list_and_a_write_does_not():
    """The prompt asks for a read before every revision, and archive pointers lead to the canvas reader;
    the evidence reader reads only what the run and its origins already gathered. Any other tool the
    list does not name stays refused."""
    from inqtrix.plugins import PluginPorts, bootstrap

    registry = PluginRegistry()
    bootstrap(registry, PluginPorts())
    guard = SkillAllowedToolsGuard()
    restricted = dataclasses.replace(segment(), policy=PolicySnapshot(skill_tools=frozenset({"read_project_document"})))

    assert guard.deny(registry.operation_for_tool("read_canvas"), invocation("canvas.read"), restricted) is None
    assert guard.deny(registry.operation_for_tool("read_evidence"), invocation("evidence.read"), restricted) is None
    assert guard.deny(registry.operation_for_tool("write_canvas"), invocation("canvas.write"), restricted) == (
        "Tool write_canvas is not allowed by the activated skills (allowed: read_project_document)."
    )


def test_the_kernels_tools_say_which_of_their_calls_halt_the_segment():
    from inqtrix.agents.kernel.middleware import halting_tools

    declared = {
        spec.model_tool.name: (spec.model_tool.interrupts, spec.model_tool.skill_exempt)
        for spec in builtins_manifest().operations
        if spec.model_tool is not None
    }
    assert declared["ask_user"] == (InterruptKind.INPUT, True)
    assert declared["delegate_batch"] == (InterruptKind.CHILDREN, False)
    assert declared["run_web_research"] == (InterruptKind.CHILDREN, False)
    # load_skill waits for a skill's inputs, and a skill's tool list holds it.
    (load,) = build_manifest(object()).operations
    assert (load.model_tool.name, load.model_tool.interrupts, load.model_tool.skill_exempt) == (
        "load_skill", InterruptKind.INPUT, False
    )
    # The batch guard reads them from the catalog of the bound segment; without one the kernel's own
    # manifest stands for the catalog.
    assert halting_tools(InterruptKind.INPUT) == {"ask_user"}
    from inqtrix.agents.kernel.deps import KernelDeps, bound_kernel_deps, set_kernel_deps
    from tests._catalog import StandIn, catalog

    previous = bound_kernel_deps()
    set_kernel_deps(KernelDeps(
        run_id="run_halts", control=None, platform=None, llm=None, model=None, reasoning_effort=None, timeout=1,
        plugin_registry=catalog(host=StandIn("segment host")),
    ))
    try:
        assert halting_tools(InterruptKind.CHILDREN) == {"delegate_batch", "run_web_research"}
        assert halting_tools(InterruptKind.INPUT) == {"ask_user", "load_skill"}
    finally:
        set_kernel_deps(previous)
