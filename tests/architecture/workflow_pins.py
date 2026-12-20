"""The checkpoint-relevant shape of each workflow that resumes from a checkpoint.

A stored run resumes only into the shape that wrote it: the nodes and edges of
its graph, its state channels, the tools its open calls name together with their
argument schemas, in every variant and over all of them, and, for a tool generated from
an operation, the operation's spec version, the kinds of interrupt it can park on, the types its checkpoints may hold
beyond LangGraph's safe set, and the marker lines its transcript is read back from.
This module reads that shape from the graphs the algorithms compile and compares two
shapes.

A break of the shape raises the workflow's ``contract_version``; an added tool
is no break, because a stored run resumes with it
(``tests/harness/test_resume_with_added_tool.py``), and only needs re-pinning.
Re-pin with::

    uv run python -m tests.architecture.workflow_pins

which rewrites ``workflow_contracts.json`` next to this module and refuses a
break that keeps the pinned contract version.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

PIN_FILE = Path(__file__).with_name("workflow_contracts.json")

SAME = "same"
ADDITION = "addition"
BREAK = "break"

_KERNEL_AUTONOMY = ("strict", "balanced", "autonomous")
_SCHEMA_PROSE = frozenset({"description", "title", "examples"})
_SCHEMA_NAME_MAPS = frozenset({"properties", "$defs", "definitions", "patternProperties"})


class _NoModel:
    """Stands in for the providers: compiling a graph calls no model."""

    def complete(self, prompt: str, **kwargs: Any) -> str:
        raise AssertionError("compiling a workflow graph calls no model")

    def is_available(self) -> bool:
        return True

    def supports_tool_calls(self, *, model: str | None = None) -> bool:
        return True


def _container() -> Any:
    from inqtrix.server.routes import create_router, register_routes
    from inqtrix.settings import (
        AgentPlatformSettings,
        AgentSettings,
        ServerSettings,
        Settings,
        StorageSettings,
    )

    settings = Settings(
        agent=AgentSettings(),
        server=ServerSettings(),
        storage=StorageSettings(backend="memory", database_url=""),
    )
    settings.agent_platform = AgentPlatformSettings(
        INQTRIX_AGENT_ALLOW_VOLATILE=True,
        INQTRIX_AGENT_KERNEL_ENABLED=True,
    )
    return register_routes(
        create_router(),
        providers=SimpleNamespace(llm=_NoModel(), search=_NoModel()),
        strategies=SimpleNamespace(),
        settings=settings,
        semaphore_factory=lambda: asyncio.Semaphore(1),
    )


def _structural(schema: Any) -> Any:
    """A JSON schema without its prose: wording is not a break.

    Prose is dropped only where it is a schema keyword. Under ``properties``
    and ``$defs`` the keys are names, so an argument called ``title`` stays.
    """
    if isinstance(schema, dict):
        kept: dict[str, Any] = {}
        for key, value in schema.items():
            if key in _SCHEMA_NAME_MAPS and isinstance(value, dict):
                kept[key] = {name: _structural(item) for name, item in value.items()}
            elif key not in _SCHEMA_PROSE:
                kept[key] = _structural(value)
        return kept
    if isinstance(schema, list):
        return [_structural(item) for item in schema]
    return schema


def _schema_hash(tool: Any) -> str:
    """Hash of the full schema a call of the tool must match, nested types included."""
    schema = tool.tool_call_schema
    if not isinstance(schema, dict):
        schema = schema.model_json_schema()
    text = json.dumps(_structural(schema), sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def graph_shape(graph: Any) -> dict[str, Any]:
    """Nodes, edges and state channels of one compiled graph."""
    drawable = graph.get_graph()
    channels: dict[str, dict[str, Any]] = {}
    for name, channel in sorted(graph.channels.items()):
        entry: dict[str, Any] = {"class": type(channel).__name__}
        frequency = getattr(channel, "snapshot_frequency", None)
        if frequency is not None:
            entry["snapshot_frequency"] = frequency
        channels[name] = entry
    return {
        "nodes": sorted(drawable.nodes),
        "edges": sorted(
            [edge.source, edge.target, bool(edge.conditional)]
            for edge in drawable.edges
        ),
        "channels": channels,
    }


def graph_tools(graph: Any) -> dict[str, str]:
    """Every tool the graph's tool node can run, with its schema hash."""
    node = graph.nodes.get("tools")
    if node is None:
        return {}
    return {
        name: _schema_hash(tool)
        for name, tool in sorted(node.bound.tools_by_name.items())
    }


def kernel_interrupts() -> dict[str, list[str]]:
    """The interrupt kinds the kernel parks on, with the payload keys each needs."""
    from inqtrix.harness.contracts.workflows import CHILDREN_INTERRUPT
    from inqtrix.harness.runtime.interrupts import translate_kernel_interrupt
    from inqtrix.harness.contracts.ports import CLARIFICATION_INTERRUPT

    payloads = (
        {"kind": CLARIFICATION_INTERRUPT, "id": "probe"},
        {"kind": CHILDREN_INTERRUPT},
        {
            "action_requests": [{"name": "probe", "args": {}}],
            "review_configs": [{"action_name": "probe", "allowed_decisions": []}],
        },
    )
    kinds: dict[str, list[str]] = {}
    for payload in payloads:
        try:
            origin, _routed = translate_kernel_interrupt(payload)
        except ValueError:
            origin = "rejected"
        kinds.setdefault(origin, sorted(payload))
    return kinds


def tool_versions() -> dict[str, int]:
    """The spec version of every tool generated from an operation, by tool name.

    Read from the declarations of every first-party plugin, which the tools are
    generated from: a plugin the start leaves out still names its tools.
    """
    from tests._catalog import declared_catalog

    return {
        spec.model_tool.name: spec.version for spec in declared_catalog().operations() if spec.model_tool is not None
    }


def graph_reducers(graph: Any) -> dict[str, str]:
    """The function that folds each state channel's writes, by its qualified name.

    A channel's class says how it stores; two reducers under one class fold the same
    writes into another state, and a stored run would resume into that state.
    """
    reducers: dict[str, str] = {}
    for name, channel in sorted(graph.channels.items()):
        # A delta channel names its function ``reducer``, a binary-operator channel ``operator``.
        operator = getattr(channel, "reducer", None) or getattr(channel, "operator", None)
        if operator is not None:
            qualified = getattr(operator, "__qualname__", type(operator).__qualname__)
            reducers[name] = f"{getattr(operator, '__module__', type(operator).__module__)}.{qualified}"
    return reducers


def resume_formats() -> dict[str, str]:
    """A fixed example of every format a stored run resumes through, so a change of one is seen.

    The flag that says a turn's skill inputs were resolved, the digest of a call's
    arguments that marks its attempt, the id a clarification of ``ask_user`` gets,
    the id under which a parked gate finds its approval again, the stamp of the
    rules a parked approval was asked under (a resumed run compares it with the stamp
    of its own process), the id of a limit card with what every segment start reads
    back from it, and the id of a clarification that asks a skill's missing inputs.
    """
    from dataclasses import asdict

    from inqtrix.agents.kernel.algorithm import _tool_approval_id
    from inqtrix.agents.kernel.projections.interaction import ask_user_clarification_id
    from inqtrix.harness.contracts.markers import SKILL_INPUTS_RESOLVED_FLAG, USER_INPUT_FLAG
    from inqtrix.harness.contracts.ports import INPUT_MESSAGE_PREFIX
    from inqtrix.agents.limit_contract import AgentLimitGate, parse_limit_gate
    from inqtrix.harness import gate_stamp_entry
    from inqtrix.harness import interrupt_config_hash
    from inqtrix.harness.contracts.operations import ApprovalRule, GateMode
    from inqtrix.harness.dispatch import args_sha256
    from inqtrix.plugins.skills.inputs import skill_round_id

    # A condition enters the stamp by its module and its name only; ``json.dumps`` stands in for
    # one because it has the same name in every process and however this module runs.
    rule = ApprovalRule(
        strict=GateMode.GATE,
        balanced=GateMode.GATE_UNLESS_GRANTED,
        autonomous=GateMode.FREE,
        when=json.dumps,  # type: ignore[arg-type]
        user_conditional=True,
    )
    limit_id = AgentLimitGate(kind="tool_calls", current=30, proposed=45, ceiling=60, used=30).clarification_id(
        "run_0123456789abcdef"
    )
    limit_read = parse_limit_gate(SimpleNamespace(clarification_id=limit_id))  # type: ignore[arg-type]
    return {
        "user_input_flag": USER_INPUT_FLAG,
        "input_message_prefix": INPUT_MESSAGE_PREFIX,
        "skill_inputs_resolved_flag": SKILL_INPUTS_RESOLVED_FLAG,
        "args_sha256": args_sha256({"query": "Marktlage Wärmepumpen 2026", "limit": 3, "window": {"b": [1, 2], "a": None}}),
        "ask_user_clarification_id": ask_user_clarification_id("run_example", "call_example"),
        "tool_approval_id": _tool_approval_id("run_0123456789abcdef", "0123456789abcdef0123"),
        "gate_stamp": interrupt_config_hash(
            "balanced", {"probe_read": gate_stamp_entry(rule, "balanced", "probe.read", 2)}
        ),
        "limit_card_id": f"{limit_id} {json.dumps(asdict(limit_read) if limit_read else None, sort_keys=True)}",
        "skill_inputs_clarification_id": skill_round_id(
            "run_0123456789abcdef", "skill:sk_example:call_example", 1
        ),
    }


def current_shapes() -> dict[str, dict[str, Any]]:
    """The shape of every checkpointed workflow, as its algorithm compiles it."""
    from inqtrix.agents.work_profiles import _PROFILES
    from inqtrix.harness.contracts.results import SourcePolicy

    registry = _container().registry
    definition = registry.workflow("agent_kernel")
    kernel = definition.runner
    graphs: dict[str, Any] = {}
    tools: dict[str, str] = {}
    variant_tools: dict[str, dict[str, str]] = {}
    reducers: dict[str, dict[str, str]] = {}
    # A run whose web or knowledge is switched off runs, and resumes, in a graph of its own with fewer tools.
    policies = [
        ("", SourcePolicy()),
        (":web_off", SourcePolicy(web="disabled")),
        (":knowledge_off", SourcePolicy(knowledge="disabled")),
        (":sources_off", SourcePolicy(web="disabled", knowledge="disabled")),
    ]
    variants = [
        (f"{autonomy}{suffix}", autonomy, None, policy)
        for autonomy in _KERNEL_AUTONOMY
        for suffix, policy in policies
    ]
    variants += [
        (f"profile:{name}{suffix}", "strict", profile, policy)
        for name, profile in sorted(_PROFILES.items())
        for suffix, policy in policies
    ]
    for label, autonomy, profile, policy in variants:
        graph = kernel._compiled_graph(
            autonomy, source_policy=policy, profile=profile
        )
        graphs[label] = graph_shape(graph)
        variant_tools[label] = graph_tools(graph)
        reducers[label] = graph_reducers(graph)
        tools.update(variant_tools[label])
    # The checkpointer's type list is part of what a stored run resumes into.
    from inqtrix.runs.checkpointing import CHECKPOINT_TYPES

    checkpoint_types = [list(entry) for entry in sorted(CHECKPOINT_TYPES)]
    from inqtrix.agents.kernel.projections.editor import EDITOR_READ_MARKER
    from inqtrix.harness.contracts.markers import SKILL_LOADED_MARKER

    return {
        "agent_kernel": {
            "contract_version": definition.contract_version,
            "graphs": graphs,
            "tools": dict(sorted(tools.items())),
            # A variant that loses a tool another variant keeps leaves the union
            # unchanged: a run stored by that variant would still not resume.
            "variant_tools": dict(sorted(variant_tools.items())),
            "tool_versions": {
                name: version for name, version in sorted(tool_versions().items()) if name in tools
            },
            "interrupts": kernel_interrupts(),
            "checkpoint_types": checkpoint_types,
            # A resumed segment restores active skills and read receipts from
            # these lines of the stored transcript.
            "transcript_markers": [SKILL_LOADED_MARKER, EDITOR_READ_MARKER],
            "reducers": dict(sorted(reducers.items())),
            "resume_formats": resume_formats(),
        },
    }


def compare(pinned: dict[str, Any], current: dict[str, Any]) -> tuple[str, list[str]]:
    """Classify the change from a pinned shape to the current one.

    A tool or a graph variant that only appears is an addition: no stored run
    was written by it. Everything else that differs is a break: a node, an
    edge, a channel or its kind in a variant, a variant that disappeared, an
    interrupt kind, the types a checkpoint may hold, the format of a
    transcript marker, a tool that disappeared or changed its arguments, in all
    variants or in one of them, a tool whose operation raised its spec version,
    a channel's reducer, and the example of a format a run resumes through that
    changed or disappeared. A spec version, the tools or reducers of a variant,
    the resume formats or one of them recorded for the first time are an
    addition: the format was in force before, only its example is new.
    """
    breaks: list[str] = []
    additions: list[str] = []
    pinned_reducers = pinned.get("reducers")
    current_reducers = current.get("reducers", {})
    if pinned_reducers is None:
        additions += ["reducers recorded"] if current_reducers else []
    else:
        for variant, folded in pinned_reducers.items():
            held = current_reducers.get(variant)
            if held is not None and held != folded:
                breaks.append(f"reducers of {variant} changed")
        additions += [
            f"reducers of {variant} recorded" for variant in current_reducers if variant not in pinned_reducers
        ]
    pinned_formats = pinned.get("resume_formats")
    current_formats = current.get("resume_formats", {})
    if pinned_formats is None:
        additions += ["resume formats recorded"] if current_formats else []
    else:
        for name, example in pinned_formats.items():
            if name not in current_formats:
                breaks.append(f"resume format {name} removed")
            elif current_formats[name] != example:
                breaks.append(f"resume format {name} changed")
        additions += [f"resume format {name} recorded" for name in current_formats if name not in pinned_formats]
    pinned_graphs = pinned.get("graphs", {})
    current_graphs = current.get("graphs", {})
    for variant, shape in pinned_graphs.items():
        if variant not in current_graphs:
            breaks.append(f"graph {variant} removed")
        elif current_graphs[variant] != shape:
            breaks.append(f"graph {variant} changed")
    additions += [
        f"graph {variant} added" for variant in current_graphs if variant not in pinned_graphs
    ]
    if pinned.get("interrupts") != current.get("interrupts"):
        breaks.append("interrupts")
    if pinned.get("checkpoint_types") != current.get("checkpoint_types"):
        breaks.append("checkpoint types")
    if pinned.get("transcript_markers") != current.get("transcript_markers"):
        breaks.append("transcript markers")
    pinned_tools = pinned.get("tools", {})
    current_tools = current.get("tools", {})
    for name, schema in pinned_tools.items():
        if name not in current_tools:
            breaks.append(f"tool {name} removed")
        elif current_tools[name] != schema:
            breaks.append(f"tool {name} changed its arguments")
    additions += [
        f"tool {name} added" for name in current_tools if name not in pinned_tools
    ]
    pinned_variant_tools = pinned.get("variant_tools", {})
    current_variant_tools = current.get("variant_tools", {})
    for variant, variant_pins in pinned_variant_tools.items():
        held = current_variant_tools.get(variant)
        if held is None:
            continue
        for name, schema in variant_pins.items():
            if name not in held:
                breaks.append(f"tool {name} removed from {variant}")
            elif held[name] != schema:
                breaks.append(f"tool {name} changed its arguments in {variant}")
        additions += [f"tool {name} added to {variant}" for name in held if name not in variant_pins]
    additions += [
        f"tools of {variant} recorded"
        for variant in current_variant_tools
        if variant not in pinned_variant_tools
    ]
    pinned_versions = pinned.get("tool_versions", {})
    current_versions = current.get("tool_versions", {})
    for name, version in pinned_versions.items():
        if name in current_versions and current_versions[name] != version:
            breaks.append(f"tool {name} changed its spec version")
    additions += [
        f"tool {name} recorded its spec version"
        for name in current_versions
        if name not in pinned_versions
    ]
    if breaks:
        return BREAK, breaks
    if additions:
        return ADDITION, additions
    return SAME, []


def load_pins() -> dict[str, dict[str, Any]]:
    return json.loads(PIN_FILE.read_text(encoding="utf-8"))


def render(shapes: dict[str, dict[str, Any]]) -> str:
    return json.dumps(shapes, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> int:
    shapes = current_shapes()
    pins = load_pins() if PIN_FILE.exists() else {}
    for mode, shape in shapes.items():
        pinned = pins.get(mode)
        if pinned is None or pinned["contract_version"] != shape["contract_version"]:
            continue
        verdict, changes = compare(pinned, shape)
        if verdict == BREAK:
            print(
                f"{mode}: {', '.join(changes)} is a break; raise its contract_version "
                "before re-pinning.",
                file=sys.stderr,
            )
            return 1
    PIN_FILE.write_text(render(shapes), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
