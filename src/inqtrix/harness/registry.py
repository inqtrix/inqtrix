"""One catalog of the operations the plugins bring: open while it is filled, frozen while it is read.

The composition root fills it once at start and freezes it; from then on it only
answers. A manifest that breaks a rule stops the start loudly, and nothing of it is
registered. Registering, freezing and reading are plain data work without I/O.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType

from inqtrix.harness.events import EventCatalog

from inqtrix.harness.contracts.budget import require_budget_purpose
from inqtrix.harness.contracts.tiers import TierId, WorkPlan
from inqtrix.harness.contracts.operations import (
    Effect,
    ExecutionKind,
    GateMode,
    IconKey,
    InterruptKind,
    OperationSpec,
    Presentation,
)
from inqtrix.harness.contracts.plugins import (
    BUILTIN_PLUGIN_ID,
    PLUGIN_CONTRACT_VERSION,
    OperationGuard,
    PluginManifest,
    TurnHook,
)

_TOOL_NAME = re.compile(r"[a-z_]+")
"""A tool name as a whole: matched with ``fullmatch``, so no line break slips past the end."""
_EFFECT_RANK = {Effect.READ: 0, Effect.WRITE: 1, Effect.DESTRUCTIVE: 2}
"""How much an effect changes, for the rule of a tool checked under another's name."""


class RegistryFrozen(RuntimeError):
    """A plugin was registered after the catalog was frozen."""


class UnknownOperation(KeyError):
    """No registered operation has this id or tool name."""


def _manifest_errors(manifest: PluginManifest) -> list[str]:
    """The rules one manifest breaks on its own, in English."""
    errors: list[str] = []
    if manifest.contract_version != PLUGIN_CONTRACT_VERSION:
        errors.append(
            f"contract version {manifest.contract_version} is not {PLUGIN_CONTRACT_VERSION}"
        )
    seen: set[str] = set()
    tools: set[str] = set()
    for spec in manifest.operations:
        where = f"operation {spec.operation_id!r}"
        if spec.operation_id in seen:
            errors.append(f"{where} is declared twice")
        seen.add(spec.operation_id)
        if not any(spec.operation_id.startswith(f"{namespace}.") for namespace in manifest.namespaces):
            errors.append(f"{where} lies outside the namespaces {list(manifest.namespaces)}")
        if spec.model_tool is not None:
            name = spec.model_tool.name
            if not _TOOL_NAME.fullmatch(name):
                errors.append(f"{where}: tool name {name!r} is not lower case letters and underscores")
            if name in tools:
                errors.append(f"{where}: tool name {name!r} is declared twice")
            tools.add(name)
            # A skill's restriction holds for every tool but two kinds: the kernel's own question to
            # the user, and a read that reaches no kind of source and halts for nothing.
            asks_the_user = manifest.plugin_id == BUILTIN_PLUGIN_ID and spec.model_tool.interrupts is InterruptKind.INPUT
            only_reads = (
                spec.effect is Effect.READ
                and spec.source_kind is None
                and spec.model_tool.interrupts is InterruptKind.NONE
            )
            if spec.model_tool.skill_exempt and not (asks_the_user or only_reads):
                errors.append(
                    f"{where}: only the kernel's question to the user, or a read that reaches no source and "
                    "halts for nothing, may be free of a skill's tool list"
                )
        halts = spec.execution_kind is ExecutionKind.WORKFLOW or (
            spec.model_tool is not None and spec.model_tool.interrupts is not InterruptKind.NONE
        )
        if halts and not spec.idempotent:
            # A call that halts runs its handler again when the run resumes; only an idempotent call may run twice.
            errors.append(f"{where}: an operation that can halt runs again when it resumes, so it is idempotent")
        rule = spec.approval
        if GateMode.GATE_UNLESS_GRANTED in (rule.strict, rule.autonomous):
            errors.append(f"{where}: a run grant applies in the balanced mode only")
        if rule.always and {rule.strict, rule.balanced, rule.autonomous} != {GateMode.GATE}:
            errors.append(f"{where}: an operation gated always gates in every mode, and no grant frees it")
        if rule.consented is not None and rule.balanced is not GateMode.GATE_UNLESS_GRANTED:
            errors.append(f"{where}: a reading of consent needs a mode that asks until the user consented")
        if rule.user_conditional and rule.consented is None:
            errors.append(f"{where}: only a rule's own reading of consent leaves a path ungated")
        for label, condition in (("when", rule.when), ("consented", rule.consented)):
            # The digest of the rules names a condition by its module and name: a lambda, a nested
            # function or a callable object has none that tells it apart.
            if condition is not None and "<" in getattr(condition, "__qualname__", "<"):
                errors.append(f"{where}: the condition {label} is a function of its module, named there")
        if spec.effect is Effect.WRITE and rule.strict is not GateMode.GATE:
            errors.append(f"{where}: a write gates in the strict mode")
        if spec.effect is Effect.DESTRUCTIVE and not rule.always:
            errors.append(f"{where}: a destructive operation is gated always")
        if spec.effect is Effect.DESTRUCTIVE and rule.when is not None:
            errors.append(f"{where}: a destructive operation asks about every call and takes no condition")
        if not spec.presentation.label_key:
            errors.append(f"{where} has no label key")
        if not isinstance(spec.presentation.icon_key, IconKey):
            # The frontend draws only the glyphs of the closed set; any other key would show a guess.
            errors.append(
                f"{where}: icon key {spec.presentation.icon_key!r} is not one of {[key.value for key in IconKey]}"
            )
        # A target that names no argument of the tool would leave the approval card silent about it.
        tool_args = (spec.model_tool.args_model if spec.model_tool is not None else None) or spec.input_model
        unknown_targets = [name for name, _kind in spec.presentation.target_args if name not in tool_args.model_fields]
        if unknown_targets:
            errors.append(f"{where}: the targets {unknown_targets} are no arguments of its tool")
    guard_ids = [guard.guard_id for guard in manifest.guards]
    # The trace names the guard that refused a call: two of one name could not be told apart.
    errors.extend(f"guard id {guard_id!r} is declared twice" for guard_id in sorted(set(guard_ids)) if guard_ids.count(guard_id) > 1)
    return errors


class PluginRegistry:
    """The plugins' operations by id and by tool name, in registration order."""

    def __init__(self) -> None:
        self._plugins: dict[str, PluginManifest] = {}
        self._operations: dict[str, OperationSpec] = {}
        self._tools: dict[str, str] = {}
        self._guards: tuple[OperationGuard, ...] = ()
        self._turn_hooks: tuple[TurnHook, ...] = ()
        self._frozen = False

    @property
    def frozen(self) -> bool:
        """Whether the catalog only answers now."""
        return self._frozen

    def register_plugin(self, manifest: PluginManifest) -> None:
        """Add every operation of *manifest*, or nothing of it.

        Raises:
            RegistryFrozen: The catalog is frozen.
            ValueError: The manifest breaks a rule, alone or against the plugins
                registered before it; the message names every broken rule.
        """
        if self._frozen:
            raise RegistryFrozen(f"Plugin {manifest.plugin_id!r} registered after the catalog was frozen.")
        errors = _manifest_errors(manifest)
        if manifest.plugin_id in self._plugins:
            errors.append("the plugin id is registered already")
        for spec in manifest.operations:
            if spec.operation_id in self._operations:
                errors.append(f"operation {spec.operation_id!r} is registered by another plugin")
            if spec.model_tool is not None and spec.model_tool.name in self._tools:
                errors.append(f"tool name {spec.model_tool.name!r} is registered by another plugin")
        registered_guards = {guard.guard_id for guard in self._guards}
        errors.extend(
            f"guard id {guard.guard_id!r} is registered by another plugin"
            for guard in manifest.guards
            if guard.guard_id in registered_guards
        )
        if errors:
            raise ValueError(f"Plugin {manifest.plugin_id!r} breaks the manifest rules: " + "; ".join(errors))
        self._plugins[manifest.plugin_id] = manifest
        for spec in manifest.operations:
            self._operations[spec.operation_id] = spec
            if spec.model_tool is not None:
                self._tools[spec.model_tool.name] = spec.operation_id
        self._guards = (*self._guards, *manifest.guards)
        self._turn_hooks = (*self._turn_hooks, *manifest.turn_hooks)

    def freeze(self) -> None:
        """End the registration; from here on the catalog only answers.

        Raises:
            ValueError: An operation lacks a concrete budget purpose, a tool is
                checked under the name of another that the rules
                do not allow, or the event catalog breaks its rules (a type declared
                twice, a plugin's type outside its prefix); the catalog stays open and
                the message names every one.
        """
        for spec in self._operations.values():
            require_budget_purpose(spec.budget_purpose, f"Operation {spec.operation_id}")
        errors = self._skill_check_errors()
        if errors:
            raise ValueError("The catalog breaks the rules of a tool checked under another name: " + "; ".join(errors))
        self._event_catalog = EventCatalog.build(self._plugins.values())
        self._frozen = True

    def _skill_check_errors(self) -> list[str]:
        # A skill's restriction must hold: a tool takes the name of another only where
        # that one is a registered tool a skill may name, reaches the same kind of source
        # and changes at least as much.
        errors: list[str] = []
        for spec in self._operations.values():
            checked_as = spec.model_tool.skill_check_as if spec.model_tool is not None else None
            if checked_as is None:
                continue
            where = f"tool {spec.model_tool.name!r} checked as {checked_as!r}"
            target = self._operations.get(self._tools.get(checked_as, ""))
            if target is None or target.model_tool is None:
                errors.append(f"{where}: no registered tool has that name")
                continue
            if not target.model_tool.skill_restrictable:
                errors.append(f"{where}: a skill's tool list cannot name it")
            if target.source_kind != spec.source_kind:
                errors.append(f"{where}: it reaches another kind of source")
            if _EFFECT_RANK[target.effect] < _EFFECT_RANK[spec.effect]:
                errors.append(f"{where}: it changes less ({target.effect.value} for {spec.effect.value})")
        return errors

    def _require_frozen(self) -> None:
        if not self._frozen:
            raise RuntimeError("The plugin catalog is read only after it is frozen.")

    def operation(self, operation_id: str) -> OperationSpec:
        """The operation with *operation_id*.

        Raises:
            UnknownOperation: No plugin registered it.
        """
        self._require_frozen()
        try:
            return self._operations[operation_id]
        except KeyError:
            raise UnknownOperation(operation_id) from None

    def operation_for_tool(self, tool_name: str) -> OperationSpec:
        """The operation the model reaches through *tool_name*.

        Raises:
            UnknownOperation: No registered operation has this tool name.
        """
        self._require_frozen()
        try:
            return self._operations[self._tools[tool_name]]
        except KeyError:
            raise UnknownOperation(tool_name) from None

    def operations(self) -> tuple[OperationSpec, ...]:
        """Every operation, in registration order."""
        self._require_frozen()
        return tuple(self._operations.values())

    def guards_for(self, spec: OperationSpec) -> tuple[OperationGuard, ...]:
        """The guards a call of *spec* meets, in registration order.

        Every plugin's guards apply to every operation of the catalog: a plugin may
        refuse a call of another plugin's operation, never allow one.
        """
        self._require_frozen()
        return self._guards

    def turn_hooks(self) -> tuple[TurnHook, ...]:
        """Every plugin's steps before a model turn, in registration order."""
        self._require_frozen()
        return self._turn_hooks

    def event_catalog(self) -> EventCatalog:
        """The run event types of the harness and of every plugin."""
        self._require_frozen()
        return self._event_catalog

    def plans_for(self, tier: TierId) -> Mapping[str, WorkPlan]:
        """Resolve the same declarations for a new segment and for its public description."""
        return MappingProxyType({
            plugin.plugin_id: plugin.plan_resolver(tier)
            for plugin in self.plugins() if plugin.plan_resolver is not None
        })

    def plugins(self) -> tuple[PluginManifest, ...]:
        """Every manifest, in registration order."""
        self._require_frozen()
        return tuple(self._plugins.values())

    def manifest(self) -> list[dict[str, object]]:
        """Every operation as the server publishes it, in registration order.

        The risk words follow the annotations of the Model Context Protocol: a read is
        read only, a destructive operation says so, and every entry names whether a
        repeated call is safe. Each entry also names its version, the tool the model
        calls it by, if any, how the interface shows it (:func:`presentation_entry`),
        whether a skill's tool list may name it, and whether every call of it asks.
        """
        self._require_frozen()
        return [
            {
                "id": spec.operation_id,
                "version": spec.version,
                "summary": spec.summary,
                "effect": spec.effect.value,
                "read_only": spec.effect is Effect.READ,
                "destructive": spec.effect is Effect.DESTRUCTIVE,
                "idempotent": spec.idempotent,
                "tool": spec.model_tool.name if spec.model_tool is not None else None,
                **presentation_entry(spec.presentation),
                "skill_restrictable": spec.model_tool is not None and spec.model_tool.skill_restrictable,
                "always_gated": spec.approval.always,
            }
            for spec in self._operations.values()
        ]


def presentation_entry(presentation: Presentation) -> dict[str, object]:
    """How the interface shows an operation, as the server publishes it.

    The interface reads its wording, glyph, group and approval card from here and never
    from an operation's or a tool's name, and the words of a call's progress: the stages its
    progress declares, each with the translation key of its label, and the unit it counts in
    (``progress``, ``None`` where it declares none).

    Raises:
        ValueError: The icon key is not one of :class:`IconKey`.
    """
    return {
        "label_key": presentation.label_key,
        "icon_key": IconKey(presentation.icon_key).value,
        "group_key": presentation.group_key,
        "gate_title_key": presentation.gate_title_key,
        "gate_hint_key": presentation.gate_hint_key,
        "approval_row": presentation.approval_row,
        "renderer_id": presentation.renderer_id,
        "timeline": presentation.timeline,
        "gate_context": sorted(presentation.gate_context),
        "progress": None if presentation.progress is None else presentation.progress.model_dump(mode="json"),
    }
