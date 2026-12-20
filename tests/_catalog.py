"""Test catalogs built the way the container builds its one, and one call through ``dispatch``.

:func:`catalog` starts the first-party plugins over the services a test passes, as
``build_container`` does. The editor plugin needs both of its services; a test that
passes one gets a stand-in for the other, and any use of a stand-in fails loudly.
:func:`answering` keeps the plugins' own declarations and answers through test
handlers; :func:`answering_plugin` makes such a plugin a factory, which :func:`install`
adds to the container's start and :func:`replace_plugin` puts in the place of a
first-party one. :func:`only` and :func:`replacing` narrow or change a catalog,
:func:`operation_ids` lists it, and :func:`call` runs one operation through the one call
path and returns its output.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from pydantic import BaseModel

from inqtrix.harness import PluginRegistry, dispatch, invocation_for
from inqtrix.harness.contracts.events import EmittedEvent, EventOutcome
from inqtrix.harness.contracts.operations import (
    HandlerContext,
    InvocationStatus,
    OperationResult,
    OperationSpec,
)
from inqtrix.harness.contracts.plugins import PluginFactory, PluginManifest
# Bound at import: the first-party factories as they are before a test adds its own.
from inqtrix.plugins import PLUGIN_BUILDERS as FIRST_PARTY_PLUGINS
from inqtrix.plugins import PluginPorts, bootstrap

Handler = Callable[[BaseModel, Any], Awaitable[BaseModel]]
"""A test handler: the validated input and the call's execution context in, the output out."""


class StandIn:
    """A service a test does not use: it has no attributes, so any use fails."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __getattr__(self, attribute: str) -> Any:
        raise AttributeError(f"stand-in for {self._name}: this test uses no {self._name} ({attribute})")


def catalog(
    *,
    context_sources: Any = None,
    knowledge: Any = None,
    search: Any = None,
    editor_documents: Any = None,
    editor_patches: Any = None,
    skills: Any = None,
    sources: Any = None,
) -> PluginRegistry:
    """The first-party catalog over the services given, frozen, as the container builds it.

    The container always builds the skills plugin, whose guard holds every call to the tool lists of
    the activated skills; a test that loads no skill gets a stand-in for its skill catalog. It always
    hands the documents plugin the kernel's port (*sources*, by default :func:`analysis_sources`); the
    plugin is built where the knowledge service is given.
    """
    if (editor_documents is None) != (editor_patches is None):
        editor_documents = editor_documents if editor_documents is not None else StandIn("editor documents")
        editor_patches = editor_patches if editor_patches is not None else StandIn("editor patches")
    registry = PluginRegistry()
    bootstrap(
        registry,
        PluginPorts(
            context_sources=context_sources,
            knowledge=knowledge,
            search=search,
            editor_documents=editor_documents,
            editor_patches=editor_patches,
            skills=skills if skills is not None else StandIn("skill catalog"),
            analysis_sources=sources if sources is not None else analysis_sources(),
        ),
    )
    return registry


def analysis_sources(document_limit: int | None = None) -> Any:
    """The kernel's port of the documents plugin as the container builds it; by default with the setting's default limit."""
    from inqtrix.agents.kernel.segment_host import KernelAnalysisSources
    from inqtrix.settings import AgentPlatformSettings

    default = AgentPlatformSettings.model_fields["document_analysis_max_documents"].default
    return KernelAnalysisSources(default if document_limit is None else document_limit)


def _declared() -> tuple[PluginManifest, ...]:
    """Every first-party plugin as it declares itself, over stand-in services.

    Built from the factories directly, never through ``bootstrap``: a factory of
    :func:`answering_plugin` in the start would otherwise build itself again.
    """
    ports = PluginPorts(
        context_sources=StandIn("conversation sources"),
        knowledge=StandIn("knowledge"),
        search=StandIn("search"),
        editor_documents=StandIn("editor documents"),
        editor_patches=StandIn("editor patches"),
        skills=StandIn("skill catalog"),
        analysis_sources=analysis_sources(),
    )
    return tuple(factory.build(ports) for factory in FIRST_PARTY_PLUGINS)


def _answering_spec(spec: OperationSpec, handler: Handler, models: tuple[type[BaseModel], type[BaseModel]] | None) -> OperationSpec:
    async def run(payload: BaseModel, call: HandlerContext) -> OperationResult:
        return OperationResult(status=InvocationStatus.COMPLETED, output=await handler(payload, call.ctx), model_text="")

    if models is None:
        return dataclasses.replace(spec, handler=run)
    return dataclasses.replace(spec, handler=run, input_model=models[0], output_model=models[1])


def _answering_manifests(
    handlers: Mapping[str, Handler],
    models: Mapping[str, tuple[type[BaseModel], type[BaseModel]]],
) -> list[PluginManifest]:
    manifests: list[PluginManifest] = []
    declared: set[str] = set()
    for manifest in _declared():
        operations = tuple(
            _answering_spec(spec, handlers[spec.operation_id], models.get(spec.operation_id))
            for spec in manifest.operations
            if spec.operation_id in handlers
        )
        declared.update(spec.operation_id for spec in operations)
        if operations:
            manifests.append(dataclasses.replace(manifest, operations=operations))
    unknown = sorted(set(handlers) - declared)
    if unknown:
        raise KeyError(f"No first-party plugin declares {unknown}.")
    return manifests


def answering(
    handlers: Mapping[str, Handler],
    *,
    models: Mapping[str, tuple[type[BaseModel], type[BaseModel]]] | None = None,
) -> PluginRegistry:
    """A frozen catalog of the plugins' declarations whose operations answer through *handlers*.

    Only the operations with a handler are in it. *models* gives an operation whose test
    answers with models of its own its input and output model.
    """
    registry = PluginRegistry()
    for manifest in _answering_manifests(handlers, models or {}):
        registry.register_plugin(manifest)
    registry.freeze()
    return registry


def _not_set_up(operation_id: str) -> Handler:
    async def refuse(payload: BaseModel, call: HandlerContext) -> OperationResult:
        from inqtrix.harness.contracts.errors import ErrorCode, OperationError

        raise OperationError(
            ErrorCode.RESOURCE_UNAVAILABLE, f"{operation_id} is not set up on this server. Name the gap in the answer."
        )

    return refuse


def answering_plugin(
    plugin_id: str,
    handlers: Mapping[str, Handler],
    *,
    models: Mapping[str, tuple[type[BaseModel], type[BaseModel]]] | None = None,
) -> PluginFactory:
    """A factory for ``inqtrix.plugins.PLUGIN_BUILDERS``: plugin *plugin_id*, answering through *handlers*.

    It declares its operations as the first-party plugin of that id does. The first-party
    plugin itself must stay out of the start,
    for example because its service is missing.
    """

    def build(ports: PluginPorts) -> PluginManifest:
        manifests = _answering_manifests(handlers, models or {})
        if [manifest.plugin_id for manifest in manifests] != [plugin_id]:
            raise KeyError(f"The handlers are not all operations of the plugin {plugin_id!r}.")
        answered = {spec.operation_id: spec for spec in manifests[0].operations}
        declared = next(manifest for manifest in _declared() if manifest.plugin_id == plugin_id)
        # The model sees every tool of the plugin, as on a server: an operation the test does not
        # answer is refused at its call, in the words of one that no plugin set up.
        return dataclasses.replace(manifests[0], operations=tuple(
            answered.get(spec.operation_id) or dataclasses.replace(spec, handler=_not_set_up(spec.operation_id))
            for spec in declared.operations
        ))

    return PluginFactory(plugin_id=plugin_id, requires=(), build=build)


def answering_whole(plugin_id: str, handlers: Mapping[str, Handler]) -> PluginRegistry:
    """A frozen catalog of plugin *plugin_id* whole, as a server declares it, answering through *handlers*.

    Every other operation of the plugin is refused at its call (:func:`answering_plugin`): a plugin
    another one reads through, as the documents plugin reads through the knowledge plugin, stays whole.
    """
    registry = PluginRegistry()
    registry.register_plugin(answering_plugin(plugin_id, handlers).build(PluginPorts()))
    registry.freeze()
    return registry


async def call(registry: PluginRegistry, operation_id: str, payload: Mapping[str, Any] | BaseModel, ctx: Any) -> Any:
    """One call through the one call path, as the model makes it: the output, or the raised error.

    A host's own call may only read, so a test of a write calls as the model; the approval the
    model's call owes is the graph's, not this path's.
    """
    invocation = invocation_for(registry, operation_id, payload, run_id=ctx.run_id, tool_call_id="call_test")
    return (await dispatch(registry, operation_id, payload, invocation, ctx)).output


def operation_ids(registry: PluginRegistry) -> tuple[str, ...]:
    """The ids of the catalog's operations, in registration order."""
    return tuple(spec.operation_id for spec in registry.operations())


def only(registry: PluginRegistry, *operation_ids: str) -> PluginRegistry:
    """A frozen catalog with the named operations of *registry* only, declared as there."""
    kept = PluginRegistry()
    for manifest in registry.plugins():
        operations = tuple(spec for spec in manifest.operations if spec.operation_id in operation_ids)
        if operations:
            kept.register_plugin(dataclasses.replace(manifest, operations=operations))
    kept.freeze()
    return kept


def replacing(registry: PluginRegistry, *specs: OperationSpec) -> PluginRegistry:
    """A frozen copy of *registry* in which each of *specs* takes the place of the operation of its id."""
    by_id = {spec.operation_id: spec for spec in specs}
    copy = PluginRegistry()
    for manifest in registry.plugins():
        operations = tuple(by_id.get(spec.operation_id, spec) for spec in manifest.operations)
        copy.register_plugin(dataclasses.replace(manifest, operations=operations))
    copy.freeze()
    return copy


def install(monkeypatch: Any, *factories: PluginFactory) -> None:
    """Add *factories* to the start of every container this test builds from now on."""
    import inqtrix.plugins

    monkeypatch.setattr(inqtrix.plugins, "PLUGIN_BUILDERS", (*inqtrix.plugins.PLUGIN_BUILDERS, *factories))


def replace_plugin(monkeypatch: Any, factory: PluginFactory) -> None:
    """Put *factory* in the place of the first-party plugin of its id, for every container built from now on."""
    import inqtrix.plugins

    builders = inqtrix.plugins.PLUGIN_BUILDERS
    if [builder.plugin_id for builder in builders].count(factory.plugin_id) != 1:
        raise KeyError(f"No single first-party plugin {factory.plugin_id!r} to replace.")
    monkeypatch.setattr(
        inqtrix.plugins,
        "PLUGIN_BUILDERS",
        tuple(factory if builder.plugin_id == factory.plugin_id else builder for builder in builders),
    )


def kernel_model_tools(registry: PluginRegistry | None) -> dict[str, Any]:
    """The tools the kernel generates from its operations, by name, as the composition root builds them over *registry*.

    A kernel a test builds by hand takes them as its ``model_tools``. Without a catalog they stand over an
    empty one, as over a server without plugins.
    """
    if registry is None:
        registry = PluginRegistry()
        registry.freeze()
    from inqtrix.agents.kernel.tool_host import KERNEL_OPERATIONS, KernelToolHost
    from inqtrix.harness.runtime.tool_binding import build_model_tools

    generated = build_model_tools(registry, set(KERNEL_OPERATIONS), KernelToolHost, declared=declared_catalog(registry))
    return {tool.name: tool for tool in generated}


def declared_catalog(registry: PluginRegistry | None = None) -> PluginRegistry:
    """Every first-party plugin as it declares itself: built where *registry* built it, over stand-ins otherwise.

    The model's tools and their approval rules are read from it, so both are the same in every configuration.
    """
    if registry is None:
        registry = PluginRegistry()
        registry.freeze()
    from inqtrix.plugins import PluginPorts, declarations

    return declarations(PluginPorts(analysis_sources=analysis_sources()), registry)


def kernel_turn_middleware(registry: PluginRegistry | None = None) -> tuple[Any, ...]:
    """The plugins' steps before every model turn, as the composition root builds them."""
    from inqtrix.agents.kernel.tool_host import KernelToolHost
    from inqtrix.agents.prompts import HARNESS_NOTE_PREFIX
    from inqtrix.harness.runtime.middleware.turn_hooks import build_turn_middleware

    return tuple(build_turn_middleware(declared_catalog(registry), KernelToolHost, note_prefix=HARNESS_NOTE_PREFIX))


def kernel_tooling(registry: PluginRegistry | None = None) -> dict[str, Any]:
    """What the composition root hands a kernel about its tools.

    The generated tools, the catalog that declares them, and the runtime's builder of the kernel's
    graphs over the product's model turn, the plugins' steps before every model turn and the
    planner's texts.
    """
    from inqtrix.harness.runtime.graph_build import KernelGraphs
    from inqtrix.agents.kernel.algorithm import kernel_chat, kernel_stream
    from inqtrix.agents.prompts import KERNEL_TODO_TEXTS
    from inqtrix.harness.runtime.segment import segment_of_call

    declared = declared_catalog(registry)
    return {
        "model_tools": kernel_model_tools(registry),
        "tool_catalog": declared,
        "graphs": KernelGraphs(
            chat=kernel_chat,
            stream=kernel_stream,
            segment_of=segment_of_call,
            catalog=declared,
            turn_middleware=kernel_turn_middleware(registry),
            todo_texts=KERNEL_TODO_TEXTS,
        ),
    }


def declared_tool_names() -> dict[str, str]:
    """The model tool of each operation every declared plugin names, as the kernel's prompt reads them."""
    from inqtrix.harness import tool_names_by_operation

    return tool_names_by_operation(declared_catalog())


def declared_trusted_tools() -> dict[Any, frozenset[str]]:
    """The model tools every declared plugin trusts, by artifact, as the kernel's deps carry them."""
    from inqtrix.harness import tools_by_trusted_artifact

    return tools_by_trusted_artifact(declared_catalog())


def gate_table(mode: str) -> dict[str, Any] | None:
    """The kernel's gates of the autonomy mode *mode* over every declared plugin."""
    from inqtrix.harness.runtime.middleware.approval import interrupt_config_for

    return interrupt_config_for(mode, declared_catalog())


def kernel_tool_guidance() -> list[str]:
    """The prompt guidance of every tool of the kernel over every declared plugin, in the order of its tool list."""
    from inqtrix.harness import tool_guidance

    catalog = declared_catalog()
    return tool_guidance(catalog, [tool.name for tool in kernel_tools(catalog)])


def kernel_system_prompt() -> str:
    """The kernel's system prompt of its variant with every tool, over every declared plugin."""
    from inqtrix.agents.prompts import build_agent_kernel_system_prompt

    return build_agent_kernel_system_prompt(declared_tool_names(), kernel_tool_guidance())


def kernel_tools(registry: PluginRegistry | None) -> list[Any]:
    """The kernel's tools as the composition root assembles them: the generated ones over *registry*."""
    from inqtrix.agents.kernel.tool_host import build_kernel_tools

    return build_kernel_tools(kernel_model_tools(registry))




def bound_kernel_tools(deps: Any) -> list[Any]:
    """:func:`kernel_tools` over the catalog of kernel *deps*, each call in the context of their segment.

    Each comes as an :class:`~tests._process_loop.AwaitedRunnable`: a test calls ``invoke``, and the
    tool runs awaited on a configured loop, as in the graph.
    """
    from tests._process_loop import AwaitedRunnable

    return [
        AwaitedRunnable(tool, tool_context=deps.segment_context)
        for tool in kernel_tools(deps.plugin_registry)
    ]


def _landed() -> EmittedEvent:
    ticket = EmittedEvent()
    ticket.outcome = EventOutcome.LANDED
    return ticket


class SinkEvents:
    """The event port of a test segment: every event reaches the sink of its kernel deps."""

    def __init__(self, deps: Any) -> None:
        self._deps = deps

    def emit(self, event_type: str, data: Any) -> EmittedEvent:
        self._deps.emit(event_type, dict(data))
        return _landed()

    async def flush(self) -> list[EventOutcome]:
        return []


def kernel_segment(deps: Any) -> Any:
    """Ready kernel *deps* that a test builds by hand as the kernel readies a segment's.

    Its context carries the kernel's host over the deps; the subjects a test host holds for the
    context become the deps' where they name none.

    What the test left unset gets the first-party catalog of the stores it has, and a
    context whose documents live in its control store, read under the rule of the kernel
    segment (both subjects may see the anchoring run), and whose events reach its sink.
    """
    from inqtrix.agents.kernel.segment_host import KernelSegmentHost
    from inqtrix.agents.run_access import arun_visible_to_both
    from inqtrix.runs.harness_ports import ControlArtifactPort
    from tests._segments import SegmentsHost, lend_subjects

    if deps.plugin_registry is None:
        deps.plugin_registry = catalog()
    if deps.execution is None:

        async def run_readable(run_id: str) -> bool:
            return await arun_visible_to_both(
                getattr(deps.run_service, "run_store", None),
                run_id,
                actor_visible_to=deps.visible_to,
                owner_visible_to=deps.owner_visible_to,
            )

        deps.execution = SegmentsHost().open(
            run_id=deps.run_id,
            session_id=deps.session_id or None,
            artifacts=ControlArtifactPort(
                deps.control,
                run_id=deps.run_id,
                session_id=deps.session_id or None,
                fence_attempt=None,
                run_readable=run_readable,
            ),
            events=SinkEvents(deps),
        )
    # The kernel's segment context carries the kernel's host over the deps, as the kernel builds it;
    # a test host's subjects become the deps'.
    lend_subjects(deps)
    deps.execution = dataclasses.replace(deps.execution, host=KernelSegmentHost(deps))
    return deps


def set_tool_allowance(monkeypatch, amount: int, *, tier: str = "standard", ceiling: int | None = None):
    """Exercise a boundary with a small preset while keeping admission and execution in sync."""
    from inqtrix.agents.presets import TIER_PRESETS
    from inqtrix.harness.contracts.budget import BudgetLimits, BudgetMeter
    from inqtrix.harness.contracts.tiers import TierId

    key = TierId(tier)
    preset = TIER_PRESETS[key]
    limits = preset.limits
    patched = BudgetLimits.model_validate({
        **dict(limits),
        "limits": {**limits.limits, BudgetMeter.TOOL_CALLS: amount},
        "ceilings": {**limits.ceilings, BudgetMeter.TOOL_CALLS: ceiling or limits.ceilings[BudgetMeter.TOOL_CALLS]},
    })
    monkeypatch.setitem(TIER_PRESETS, key, preset.model_copy(update={"limits": patched}))
