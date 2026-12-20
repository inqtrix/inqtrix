"""The plugin catalog fills once, then freezes, and refuses every manifest that breaks a rule.

A manifest that breaks a rule stops the start loudly and leaves nothing of itself in
the catalog; reading starts only after the freeze, and the order of registration is
the order of the catalog.
"""

from __future__ import annotations

import dataclasses

import pytest
from pydantic import BaseModel

from inqtrix.harness import PluginRegistry, RegistryFrozen, UnknownOperation, builtins_manifest
from inqtrix.harness.contracts.budget import BudgetPurpose
from inqtrix.harness.contracts.operations import (
    ApprovalRule,
    Effect,
    ExecutionKind,
    GateMode,
    IconKey,
    InterruptKind,
    ModelToolSpec,
    OperationSpec,
    Presentation,
)
from inqtrix.harness.contracts.evidence import SourceKind
from inqtrix.harness.contracts.plugins import BUILTIN_PLUGIN_ID, PLUGIN_CONTRACT_VERSION, PluginManifest
from inqtrix.harness.contracts.progress import ProgressSpec, ProgressStage, ProgressUnit
from tests._catalog import declared_catalog

FREE = ApprovalRule(strict=GateMode.FREE, balanced=GateMode.FREE, autonomous=GateMode.FREE)
GATED_WRITE = ApprovalRule(strict=GateMode.GATE, balanced=GateMode.FREE, autonomous=GateMode.FREE)
GATED_EVERYWHERE = ApprovalRule(strict=GateMode.GATE, balanced=GateMode.GATE, autonomous=GateMode.GATE, always=True)
GRANTABLE = ApprovalRule(strict=GateMode.GATE, balanced=GateMode.GATE_UNLESS_GRANTED, autonomous=GateMode.FREE)


def _never(call, state) -> bool:  # pragma: no cover - a rule is read, never asked, at registration
    return False


async def _handler(payload, context):  # pragma: no cover - never awaited here
    raise AssertionError("not called")


def _operation(operation_id: str, *, tool: str | None = None, **changes) -> OperationSpec:
    fields = {
        "operation_id": operation_id,
        "version": 1,
        "summary": "A probe.",
        "input_model": BaseModel,
        "output_model": BaseModel,
        "effect": Effect.READ,
        "idempotent": True,
        "execution_kind": ExecutionKind.INLINE,
        "budget_purpose": BudgetPurpose.EXTRACTION,
        "approval": FREE,
        "handler": _handler,
        "presentation": Presentation(label_key=f"agent.tools.{operation_id}"),
        "model_tool": ModelToolSpec(name=tool, description="A probe.") if tool else None,
        "source_kind": None,
    }
    fields.update(changes)
    return OperationSpec(**fields)


def _manifest(plugin_id: str, *operations: OperationSpec, namespaces: tuple[str, ...] | None = None, **changes):
    fields = {
        "plugin_id": plugin_id,
        "version": "1.0.0",
        "contract_version": PLUGIN_CONTRACT_VERSION,
        "namespaces": namespaces if namespaces is not None else (plugin_id,),
        "requires": (),
        "operations": operations,
    }
    fields.update(changes)
    return PluginManifest(**fields)


def test_a_plugin_registered_after_the_freeze_is_refused():
    registry = PluginRegistry()
    registry.register_plugin(_manifest("alpha", _operation("alpha.read")))
    registry.freeze()

    with pytest.raises(RegistryFrozen):
        registry.register_plugin(_manifest("beta", _operation("beta.read")))
    assert [spec.operation_id for spec in registry.operations()] == ["alpha.read"]


def test_the_catalog_answers_only_after_the_freeze():
    registry = PluginRegistry()
    registry.register_plugin(_manifest("alpha", _operation("alpha.read", tool="alpha_read")))

    for read in (
        lambda: registry.operation("alpha.read"),
        lambda: registry.operation_for_tool("alpha_read"),
        registry.operations,
        registry.plugins,
    ):
        with pytest.raises(RuntimeError, match="frozen"):
            read()
    registry.freeze()
    assert registry.operation("alpha.read").operation_id == "alpha.read"
    assert registry.operation_for_tool("alpha_read").operation_id == "alpha.read"
    with pytest.raises(UnknownOperation):
        registry.operation("alpha.write")
    with pytest.raises(UnknownOperation):
        registry.operation_for_tool("alpha_write")


def test_a_tool_name_two_plugins_declare_leaves_the_second_plugin_out_entirely():
    registry = PluginRegistry()
    registry.register_plugin(_manifest("alpha", _operation("alpha.read", tool="shared_read")))

    with pytest.raises(ValueError, match="shared_read"):
        registry.register_plugin(
            _manifest("beta", _operation("beta.list"), _operation("beta.read", tool="shared_read"))
        )
    registry.freeze()
    assert [manifest.plugin_id for manifest in registry.plugins()] == ["alpha"]
    assert [spec.operation_id for spec in registry.operations()] == ["alpha.read"]


def test_the_catalog_keeps_the_order_of_registration():
    registry = PluginRegistry()
    registry.register_plugin(_manifest("zulu", _operation("zulu.b"), _operation("zulu.a")))
    registry.register_plugin(_manifest("alpha", _operation("alpha.c")))
    registry.freeze()

    assert [spec.operation_id for spec in registry.operations()] == ["zulu.b", "zulu.a", "alpha.c"]
    assert [manifest.plugin_id for manifest in registry.plugins()] == ["zulu", "alpha"]


def test_the_published_manifest_names_the_risk_of_each_operation_in_order():
    registry = PluginRegistry()
    registry.register_plugin(
        _manifest(
            "alpha",
            _operation("alpha.read"),
            _operation(
                "alpha.write",
                effect=Effect.WRITE,
                idempotent=False,
                approval=GATED_WRITE,
                presentation=Presentation(
                    label_key="agent.tools.alpha.write",
                    icon_key=IconKey.CANVAS,
                    group_key="drafts",
                    gate_title_key="agent.timeline.alphaTitle",
                    gate_hint_key="agent.timeline.alphaHint",
                    approval_row="alpha_writes",
                    renderer_id="gate.fanout",
                    gate_context=frozenset({"recency", "answer_form"}),
                ),
            ),
        )
    )
    registry.freeze()

    shown_plainly = {
        "icon_key": "generic", "group_key": "", "gate_title_key": "", "gate_hint_key": "", "approval_row": "",
        "renderer_id": "tool.generic", "timeline": "row", "gate_context": [], "progress": None,
    }
    assert registry.manifest() == [
        {"id": "alpha.read", "version": 1, "summary": "A probe.", "effect": "read", "read_only": True,
         "destructive": False, "idempotent": True, "tool": None, "label_key": "agent.tools.alpha.read",
         **shown_plainly, "skill_restrictable": False, "always_gated": False},
        {"id": "alpha.write", "version": 1, "summary": "A probe.", "effect": "write", "read_only": False,
         "destructive": False, "idempotent": False, "tool": None, "label_key": "agent.tools.alpha.write",
         "icon_key": "canvas", "group_key": "drafts", "gate_title_key": "agent.timeline.alphaTitle",
         "gate_hint_key": "agent.timeline.alphaHint", "approval_row": "alpha_writes", "renderer_id": "gate.fanout",
         "timeline": "row", "gate_context": ["answer_form", "recency"], "progress": None, "skill_restrictable": False,
         "always_gated": False},
    ]


def test_the_published_manifest_names_the_stages_of_an_operations_progress():
    """The interface names a frame's stage by the label its operation declares, never by the stage's id."""
    reading = ProgressSpec(
        stages=(
            ProgressStage(stage_id="read", label_key="agent.progress.alpha.read"),
            ProgressStage(stage_id="verify", label_key="agent.progress.alpha.verify"),
        ),
        unit=ProgressUnit.WINDOW,
    )
    registry = PluginRegistry()
    registry.register_plugin(
        _manifest(
            "alpha",
            _operation("alpha.read", presentation=Presentation(label_key="agent.tools.alpha.read", progress=reading)),
            _operation("alpha.list"),
        )
    )
    registry.freeze()

    published = {entry["id"]: entry["progress"] for entry in registry.manifest()}
    assert published == {
        "alpha.read": {
            "stages": [
                {"stage_id": "read", "label_key": "agent.progress.alpha.read"},
                {"stage_id": "verify", "label_key": "agent.progress.alpha.verify"},
            ],
            "unit": "window",
        },
        "alpha.list": None,
    }


@pytest.mark.parametrize(
    ("manifest", "rule"),
    [
        (_manifest("alpha", _operation("alpha.read"), contract_version=PLUGIN_CONTRACT_VERSION + 1), "contract version"),
        (_manifest("alpha", _operation("alpha.read"), _operation("alpha.read")), "declared twice"),
        (_manifest("alpha", _operation("beta.read")), "outside the namespaces"),
        (_manifest("alpha", _operation("alpha.read", tool="Alpha-Read")), "lower case"),
        (_manifest("alpha", _operation("alpha.read", tool="alpha_read\n")), "lower case"),
        (
            _manifest(
                "alpha",
                _operation(
                    "alpha.ask",
                    idempotent=False,
                    model_tool=ModelToolSpec(name="alpha_ask", description="A probe.", interrupts=InterruptKind.INPUT),
                ),
            ),
            "can halt runs again when it resumes",
        ),
        (
            _manifest("alpha", _operation("alpha.flow", idempotent=False, execution_kind=ExecutionKind.WORKFLOW)),
            "can halt runs again when it resumes",
        ),
        (
            _manifest("alpha", _operation("alpha.read", tool="alpha_read"), _operation("alpha.list", tool="alpha_read")),
            "tool name 'alpha_read' is declared twice",
        ),
        (
            _manifest("alpha", _operation("alpha.read", approval=dataclasses.replace(FREE, strict=GateMode.GATE_UNLESS_GRANTED))),
            "balanced mode only",
        ),
        (
            _manifest("alpha", _operation("alpha.read", approval=dataclasses.replace(FREE, always=True))),
            "gates in every mode",
        ),
        (
            _manifest("alpha", _operation("alpha.read", approval=dataclasses.replace(GATED_EVERYWHERE, balanced=GateMode.GATE_UNLESS_GRANTED))),
            "no grant frees it",
        ),
        (
            _manifest("alpha", _operation("alpha.read", approval=dataclasses.replace(GATED_WRITE, consented=_never))),
            "a reading of consent needs a mode that asks until the user consented",
        ),
        (
            _manifest("alpha", _operation("alpha.read", approval=dataclasses.replace(GRANTABLE, user_conditional=True))),
            "only a rule's own reading of consent leaves a path ungated",
        ),
        (
            _manifest(
                "alpha",
                _operation("alpha.read", approval=dataclasses.replace(GRANTABLE, consented=lambda call, state: False)),
            ),
            "the condition consented is a function of its module",
        ),
        (_manifest("alpha", _operation("alpha.write", effect=Effect.WRITE, idempotent=False)), "gates in the strict mode"),
        (
            _manifest("alpha", _operation("alpha.drop", effect=Effect.DESTRUCTIVE, idempotent=False, approval=GATED_WRITE)),
            "gated always",
        ),
        (
            _manifest(
                "alpha",
                _operation(
                    "alpha.drop", effect=Effect.DESTRUCTIVE, idempotent=False,
                    approval=dataclasses.replace(GATED_EVERYWHERE, when=_never),
                ),
            ),
            "asks about every call and takes no condition",
        ),
        (_manifest("alpha", _operation("alpha.read", presentation=Presentation(label_key=""))), "no label key"),
        (
            _manifest(
                "alpha",
                _operation("alpha.read", presentation=Presentation(label_key="agent.tools.alpha", icon_key="websearch")),
            ),
            "icon key 'websearch' is not one of",
        ),
    ],
    ids=[
        "contract-version", "operation-twice", "outside-namespace", "tool-name-pattern",
        "tool-name-with-a-line-break", "halts-but-not-idempotent", "workflow-but-not-idempotent", "tool-name-twice",
        "grant-outside-balanced", "always-but-free", "always-but-grantable", "consent-without-its-mode",
        "conditional-without-consent", "condition-without-a-name", "write-free-in-strict", "destructive-not-always",
        "destructive-with-a-condition", "no-label", "icon-outside-the-set",
    ],
)
def test_a_manifest_that_breaks_a_rule_stops_the_start(manifest, rule):
    registry = PluginRegistry()

    with pytest.raises(ValueError, match=rule):
        registry.register_plugin(manifest)
    registry.freeze()
    assert registry.plugins() == ()


def test_a_plugin_id_or_operation_another_plugin_registered_is_refused():
    registry = PluginRegistry()
    registry.register_plugin(_manifest("alpha", _operation("alpha.read")))

    with pytest.raises(ValueError, match="plugin id is registered already"):
        registry.register_plugin(_manifest("alpha", _operation("alpha.list")))
    with pytest.raises(ValueError, match="registered by another plugin"):
        registry.register_plugin(_manifest("beta", _operation("alpha.read"), namespaces=("alpha",)))


def test_no_plugin_takes_the_kernels_own_id():
    """The kernel's own manifest registers first under its id, so no plugin claims what that id is allowed."""
    from inqtrix.plugins import PluginPorts, bootstrap

    started = PluginRegistry()
    bootstrap(started, PluginPorts())
    assert started.plugins()[0].plugin_id == BUILTIN_PLUGIN_ID
    assert declared_catalog().plugins()[0].plugin_id == BUILTIN_PLUGIN_ID

    registry = PluginRegistry()
    registry.register_plugin(builtins_manifest())
    with pytest.raises(ValueError, match="plugin id is registered already"):
        registry.register_plugin(_manifest(BUILTIN_PLUGIN_ID, _operation("intruder.read"), namespaces=("intruder",)))


def _reader_and_citation(checked_as: str = "alpha_read", *, reader: dict | None = None, citation: dict | None = None):
    """A reader a skill may name and a citation checked under another tool's name, registered, not frozen."""
    reader_fields = {"effect": Effect.READ, "source_kind": SourceKind.KNOWLEDGE, **(reader or {})}
    restrictable = reader_fields.pop("skill_restrictable", True)
    citation_fields = {"effect": Effect.READ, "source_kind": SourceKind.KNOWLEDGE, **(citation or {})}
    registry = PluginRegistry()
    registry.register_plugin(_manifest(
        "alpha",
        _operation(
            "alpha.read",
            model_tool=ModelToolSpec(name="alpha_read", description="A probe.", skill_restrictable=restrictable),
            **reader_fields,
        ),
        _operation(
            "alpha.cite",
            model_tool=ModelToolSpec(name="alpha_cite", description="A probe.", skill_check_as=checked_as),
            **citation_fields,
        ),
    ))
    return registry


def test_a_tool_checked_as_a_reader_of_its_kind_freezes():
    registry = _reader_and_citation()

    registry.freeze()

    assert registry.operation_for_tool("alpha_cite").model_tool.skill_check_as == "alpha_read"


@pytest.mark.parametrize(
    ("registry", "rule"),
    [
        (_reader_and_citation("alpha_unknown"), "no registered tool has that name"),
        (_reader_and_citation(reader={"skill_restrictable": False}), "a skill's tool list cannot name it"),
        (_reader_and_citation(reader={"source_kind": SourceKind.WEB}), "it reaches another kind of source"),
        (
            _reader_and_citation(citation={"effect": Effect.WRITE, "idempotent": False, "approval": GATED_WRITE}),
            r"it changes less \(read for write\)",
        ),
    ],
    ids=["unregistered", "not-restrictable", "other-source", "weaker-effect"],
)
def test_a_tool_checked_under_a_name_the_rules_do_not_allow_stops_the_start(registry, rule):
    """Without the rule a plugin could slip its tool past a skill's restriction under a reader's name."""
    with pytest.raises(ValueError, match=rule):
        registry.freeze()
    assert not registry.frozen


@pytest.mark.parametrize("purpose", [None, "other", BudgetPurpose.UNATTRIBUTED])
def test_an_operation_must_declare_a_concrete_budget_purpose(purpose):
    registry = PluginRegistry()
    registry.register_plugin(_manifest("probe", _operation("probe.read", budget_purpose=purpose)))
    with pytest.raises(ValueError, match="probe.read"):
        registry.freeze()
