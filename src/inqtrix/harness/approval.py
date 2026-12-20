"""Whether a call waits for the user's approval: one rule for every reader.

:func:`requires_gate` reads an operation's
:class:`~inqtrix.harness.contracts.operations.ApprovalRule` for one call in one autonomy
mode. It only reads what it is given: the host folds the state of the segment and the view
of the call, and decides who asks the rule.

The catalog's tools carry their rules and their presentation; :func:`interrupt_config` is
the table of the tools one mode gates, :func:`gate_stamp` the digest a waiting decision is
checked against when the run resumes, and :func:`permission_mode_entry` what the interface
publishes of one mode. Wire vocabulary stays the three-mode set (strict/balanced/autonomous);
the interface presents Standard (balanced) and Auto (autonomous). Allowed decisions mirror
the approval verbs (approve/edit/reject); ``respond`` stays unexposed.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from typing import Any

from inqtrix.harness.contracts.operations import (
    ApprovalRule,
    Effect,
    GateMode,
    GatePredicate,
    GateState,
    Presentation,
    ToolCallView,
    TrustedArtifact,
)
from inqtrix.harness.registry import PluginRegistry, UnknownOperation

AUTONOMY_MODES = ("strict", "balanced", "autonomous")
"""The autonomy modes a rule names a gate for."""


def gate_mode(rule: ApprovalRule, autonomy: str) -> GateMode:
    """The gate *rule* names for the mode *autonomy*.

    Raises:
        ValueError: *autonomy* is no mode; a typo must never run without its gate.
    """
    if autonomy not in AUTONOMY_MODES:
        raise ValueError(f"Unknown autonomy mode: {autonomy!r}")
    return getattr(rule, autonomy)


def requires_gate(rule: ApprovalRule, call: ToolCallView, state: GateState, autonomy: str) -> bool:
    """Whether *call* waits for an approval under *rule* in the mode *autonomy*.

    It waits when the call runs, the mode is not free and the rule's condition holds (``when``,
    in every mode). Where the mode asks only until the user consented, it waits until a consent
    stands: the rule's own reading of consent, or without one a grant of the tool for the run.

    Raises:
        ValueError: *autonomy* is no mode.
    """
    mode = gate_mode(rule, autonomy)
    if mode is GateMode.FREE or not call.runs:
        # A call that does not run asks nothing: a card for it could never take effect.
        return False
    if rule.when is not None and not rule.when(call, state):
        return False
    if mode is GateMode.GATE_UNLESS_GRANTED:
        if rule.consented is not None:
            return not rule.consented(call, state)
        return call.name not in state.granted_tools
    return True


def predicate_name(predicate: GatePredicate | None) -> str | None:
    """A condition by the name that tells it apart in every process: its module and its name there."""
    return None if predicate is None else f"{predicate.__module__}.{predicate.__qualname__}"


def rule_signature(rule: ApprovalRule, autonomy: str) -> dict[str, object]:
    """What decides a call under *rule* in the mode *autonomy*, in a form that reads the same in every process.

    Raises:
        ValueError: *autonomy* is no mode.
    """
    return {
        "gate": gate_mode(rule, autonomy).value,
        "always": rule.always,
        "when": predicate_name(rule.when),
        "consented": predicate_name(rule.consented),
        "user_conditional": rule.user_conditional,
    }


def interrupt_config_hash(autonomy: str, tools: Mapping[str, Mapping[str, object]]) -> str:
    """The digest of the approval rules in force in the mode *autonomy*.

    *tools* holds one entry per tool, as its host describes it: the rule's signature and
    whatever else decides what a card of the tool means. Two processes with the same entries
    give the same digest, and any change of an entry changes it: it tells a decision taken
    under other rules from one taken under these.
    """
    form = {"autonomy": autonomy, "tools": {name: dict(entry) for name, entry in tools.items()}}
    text = json.dumps(form, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def always_gated_tools(registry: PluginRegistry | None) -> frozenset[str]:
    """The tools of *registry* that gate in every mode and take no grant for the run; none without a catalog."""
    return frozenset(
        spec.model_tool.name
        for spec in (registry.operations() if registry is not None else ())
        if spec.model_tool is not None and spec.approval.always
    )


def read_only_tools(registry: PluginRegistry | None) -> frozenset[str]:
    """The tools of *registry* that only read; a grant of one of them for the run holds for all of them.

    Reading changes nothing, so whoever frees one search or read for the run frees the run's
    searching and reading. A tool that writes keeps its own question, and so does one that asks
    about every call. None without a catalog.
    """
    return frozenset(
        spec.model_tool.name
        for spec in (registry.operations() if registry is not None else ())
        if spec.model_tool is not None and spec.effect is Effect.READ and not spec.approval.always
    )


GATE_DECISIONS = ("approve", "edit", "reject")
"""The decisions an approval card offers: the approval verbs, one to one."""


def tool_rules(catalog: PluginRegistry | None) -> dict[str, ApprovalRule]:
    """Every tool's approval rule, as the operations of *catalog* declare it."""
    return {
        spec.model_tool.name: spec.approval
        for spec in (catalog.operations() if catalog is not None else ())
        if spec.model_tool is not None
    }


def tool_presentations(catalog: PluginRegistry | None) -> dict[str, Presentation]:
    """How the interface shows each tool's rows, as the operations of *catalog* declare it."""
    return {
        spec.model_tool.name: spec.presentation
        for spec in (catalog.operations() if catalog is not None else ())
        if spec.model_tool is not None
    }


def document_tools(catalog: PluginRegistry | None) -> frozenset[str]:
    """The tools of *catalog* whose call writes a document (``Presentation.writes_document``); none without a catalog.

    Known by how an operation presents itself, never by its tool's name.
    """
    return frozenset(tool for tool, shown in tool_presentations(catalog).items() if shown.writes_document)


def tool_manifest(catalog: PluginRegistry | None) -> list[dict[str, object]]:
    """Every operation *catalog* declares, as the interface reads them."""
    return list(catalog.manifest()) if catalog is not None else []


def tool_names_by_operation(catalog: PluginRegistry | None) -> dict[str, str]:
    """The model tool of each operation *catalog* declares one for (operation id -> tool name)."""
    return {
        spec.operation_id: spec.model_tool.name
        for spec in (catalog.operations() if catalog is not None else ())
        if spec.model_tool is not None
    }


def tools_by_trusted_artifact(catalog: PluginRegistry | None) -> dict[TrustedArtifact, frozenset[str]]:
    """The model tools of *catalog* whose message a reader may trust, by what it may trust there.

    Only the producing tool's own message counts: a text another tool relays (a web answer
    quoting a document id, say) never becomes a receipt or a dependency. Read from the declared
    catalog, the sets are the same in every configuration, so a transcript keeps the dependencies
    of a plugin that a later start leaves out.
    """
    trusted: dict[TrustedArtifact, set[str]] = {artifact: set() for artifact in TrustedArtifact}
    for spec in catalog.operations() if catalog is not None else ():
        if spec.model_tool is not None:
            for artifact in spec.model_tool.trusted_artifacts:
                trusted[artifact].add(spec.model_tool.name)
    return {artifact: frozenset(names) for artifact, names in trusted.items()}


def tool_guidance(catalog: PluginRegistry | None, tool_names: Iterable[str]) -> list[str]:
    """The prompt guidance of each of *tool_names*, in their order; a tool without guidance adds none."""
    notes: list[str] = []
    for name in tool_names:
        try:
            tool = catalog.operation_for_tool(name).model_tool if catalog is not None else None
        except UnknownOperation:
            continue
        if tool is not None and tool.prompt_guidance:
            notes.append(tool.prompt_guidance)
    return notes


def operation_of(catalog: PluginRegistry | None, tool_name: str) -> tuple[str, int]:
    """The operation the model reaches through *tool_name*, and its version; empty and 0 for a tool no operation declares."""
    if catalog is None:
        return "", 0
    try:
        spec = catalog.operation_for_tool(tool_name)
    except UnknownOperation:
        return "", 0
    return spec.operation_id, spec.version


def tool_of(catalog: PluginRegistry | None, operation_id: str) -> str:
    """The tool the model calls *operation_id* by; empty where *catalog* declares none."""
    if catalog is None:
        return ""
    try:
        spec = catalog.operation(operation_id)
    except UnknownOperation:
        return ""
    return spec.model_tool.name if spec.model_tool is not None else ""


def gate_stamp(autonomy: str, catalog: PluginRegistry | None) -> str:
    """The digest of the gates in the mode *autonomy*.

    It reads every tool's rule as any process reads it, the operation behind the tool with its
    version, and the decisions a card offers. It changes when one of these changes, and with
    nothing else: grants for a run, limits, the role, the tier and the source switches change
    which tools a run has or what it may spend, not what a card of a tool means.

    Raises:
        ValueError: *autonomy* is no mode.
    """
    tools: dict[str, dict[str, object]] = {}
    for tool_name, rule in tool_rules(catalog).items():
        operation_id, version = operation_of(catalog, tool_name)
        tools[tool_name] = gate_stamp_entry(rule, autonomy, operation_id, version)
    return interrupt_config_hash(autonomy, tools)


def gate_stamp_entry(rule: ApprovalRule, autonomy: str, operation_id: str, version: int) -> dict[str, object]:
    """What one tool brings into the stamp: its rule as any process reads it, its operation, and the card's decisions.

    Raises:
        ValueError: *autonomy* is no mode.
    """
    return {
        **rule_signature(rule, autonomy),
        "operation": operation_id,
        "version": version,
        "decisions": list(GATE_DECISIONS),
    }


def interrupt_config(autonomy: str, catalog: PluginRegistry | None) -> dict[str, dict[str, Any]] | None:
    """The tools that gate in the mode *autonomy*, from their approval rules.

    Each entry names the decisions its card offers; a rule whose reading of consent leaves the
    user a path without a question is marked ``user_conditional`` (published classification
    only). The host adds the condition it asks for each call (``when``).

    Args:
        autonomy: Wire autonomy mode (``strict``/``balanced``/``autonomous``); unknown values
            fail loudly — a typo must never silently run ungated.
        catalog: The catalog that declares the generated tools; ``None`` gates nothing.

    Returns:
        Tool name -> entry, or ``None`` when no tool gates.

    Raises:
        ValueError: *autonomy* is no mode.
    """
    if autonomy not in AUTONOMY_MODES:
        raise ValueError(f"Unknown autonomy mode: {autonomy!r}")
    gated: dict[str, dict[str, Any]] = {}
    for tool_name, rule in tool_rules(catalog).items():
        mode = gate_mode(rule, autonomy)
        if mode is GateMode.FREE:
            continue
        entry: dict[str, Any] = {"allowed_decisions": list(GATE_DECISIONS)}
        if rule.user_conditional and mode is GateMode.GATE_UNLESS_GRANTED:
            entry["user_conditional"] = True
        gated[tool_name] = entry
    return gated or None


def permission_mode_entry(mode: str, catalog: PluginRegistry) -> dict[str, object]:
    """What the mode *mode* gates, as the interface publishes it, derived from the enforcing rules.

    Classification keys on ``user_conditional``, NOT the mere presence of a condition: every
    gate of the host carries one (a call the turn's guard holds asks nothing), and the patch
    tool's own condition spares only a proposal that cannot take effect. Only a gate that leaves
    a user-triggerable path ungated (a knowledge search over the scope the user picked) is
    ``conditional``.

    Raises:
        ValueError: *mode* is no mode.
    """
    config = interrupt_config(mode, catalog) or {}
    always = always_gated_tools(catalog)
    return {
        "kernel_gated_tools": sorted(
            name for name, entry in config.items() if name not in always and not entry.get("user_conditional")
        ),
        "kernel_conditional_tools": sorted(name for name, entry in config.items() if entry.get("user_conditional")),
        "kernel_always_gated": sorted(always),
    }
