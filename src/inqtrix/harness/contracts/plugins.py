"""What a plugin declares to the registry: standard library and pydantic only."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.events import EventTypeSpec
from inqtrix.harness.contracts.tiers import PlanResolver
from inqtrix.harness.contracts.operations import Invocation, OperationSpec

PLUGIN_CONTRACT_VERSION = 1
"""The plugin contract this kernel accepts; the registry refuses any other value."""

BUILTIN_PLUGIN_ID = "harness"
"""The id of the manifest of the kernel's own operations."""


class OperationGuard(Protocol):
    """A rule that may refuse a call before it starts; no guard can allow a call another refuses.

    A guard is pure and synchronous: it reads the call and the segment's context, never I/O.
    """

    guard_id: str

    def deny(self, spec: OperationSpec, invocation: Invocation, ctx: ExecutionContext) -> str | None:
        """Why the call may not start, in English for the model, or ``None`` when this rule lets it."""
        ...


@dataclass(frozen=True)
class TurnView:
    """What a turn hook reads of the turn it runs before.

    Attributes:
        flags: The flags of the notes the server placed in the transcript so far; a hook that adds one
            note per run finds its own flag here.
    """

    flags: frozenset[str] = frozenset()


@dataclass(frozen=True)
class TurnDirective:
    """What a turn hook asks before the model turn: one note in the transcript, or a wait.

    Attributes:
        note: The note the transcript gets as the server's.
        flag: The flag the note carries; only the server sets one, so no user's text can pose as the note.
        waiting: What the run waits for first, with the id of the wait; once it is answered, the hook runs
            again.
    """

    note: str = ""
    flag: str = ""
    waiting: Mapping[str, object] | None = None


class TurnHook(Protocol):
    """A plugin's step before every model turn; the runtime adds it to the graph under *node_name*."""

    node_name: str

    async def before_model(self, view: TurnView, ctx: ExecutionContext) -> TurnDirective | None:
        """What the turn needs first, or ``None`` when it needs nothing."""
        ...


@dataclass(frozen=True)
class PluginManifest:
    """One plugin and the operations it contributes.

    Attributes:
        plugin_id: The plugin's id.
        version: The plugin's own version, published for information.
        contract_version: The plugin contract the plugin was written against.
        namespaces: The prefixes its operation ids start with; the kernel's own manifest may share one with a plugin.
        requires: The host ports the plugin needs, published with its status.
        operations: The operations the plugin contributes.
        guards: The rules the plugin adds to every call of the catalog; they only refuse.
        turn_hooks: The plugin's steps before every model turn, in the order the runtime runs them.
        events: The run event types the plugin sends, each under its own prefix.
        plan_resolver: Optional pure translation from the selected tier to a plugin profile.
    """

    plugin_id: str
    version: str
    contract_version: int
    namespaces: tuple[str, ...]
    requires: tuple[str, ...]
    operations: tuple[OperationSpec, ...]
    guards: tuple[OperationGuard, ...] = ()
    turn_hooks: tuple[TurnHook, ...] = ()
    events: tuple[EventTypeSpec, ...] = ()
    plan_resolver: PlanResolver | None = None


@dataclass(frozen=True)
class PluginFactory:
    """How the composition root builds one plugin.

    Attributes:
        plugin_id: The id of the plugin it builds.
        requires: The names of the ports the plugin needs; with one of them missing
            the plugin is left out, loudly.
        build: Builds the manifest from the composition root's ports, without I/O. The
            ports are typed where the composition root defines them, not here.
    """

    plugin_id: str
    requires: tuple[str, ...]
    build: Callable[[Any], PluginManifest]


@dataclass(frozen=True)
class PluginStatus:
    """Whether a plugin is registered, and why not.

    Attributes:
        plugin_id: The plugin's id.
        registered: Whether its operations are in the catalog.
        reason_code: Why it is not, for example ``ports_missing``.
        detail: The English detail of that reason.
    """

    plugin_id: str
    registered: bool
    reason_code: str = ""
    detail: str = ""
