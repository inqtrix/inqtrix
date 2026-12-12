"""The first-party plugins and the one start that builds their catalog.

The composition root hands :class:`PluginPorts` to :func:`bootstrap` exactly once per
process. Every plugin whose ports are all there is registered; every other one is
left out with a WARNING and a status that names its missing ports, never silently.
The catalog is frozen before anything reads it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from inqtrix.harness import PluginRegistry, builtins_manifest
from inqtrix.harness.contracts.plugins import PluginFactory, PluginStatus
from inqtrix.plugins.canvas.manifest import FACTORY as CANVAS
from inqtrix.plugins.context.manifest import FACTORY as CONTEXT
from inqtrix.plugins.documents.manifest import FACTORY as DOCUMENTS
from inqtrix.plugins.editor.manifest import FACTORY as EDITOR
from inqtrix.plugins.knowledge.manifest import FACTORY as KNOWLEDGE
from inqtrix.plugins.skills.manifest import FACTORY as SKILLS
from inqtrix.plugins.web_research.manifest import FACTORY as WEB_RESEARCH

log = logging.getLogger(__name__)

PLUGIN_BUILDERS: tuple[PluginFactory, ...] = (CONTEXT, KNOWLEDGE, DOCUMENTS, WEB_RESEARCH, EDITOR, CANVAS, SKILLS)
"""The plugins in their fixed order, which the catalog keeps. A new plugin is added
here, never at runtime."""


@dataclass(frozen=True)
class PluginPorts:
    """What the composition root hands the plugins; ``None`` is a missing port.

    The ports are the services the plugins' handlers call, and the segment host
    answers what a call still asks the host for in its segment.

    Attributes:
        segment_host: The host of the segment that runs a call.
        context_sources: The sources of the executing conversation
            (``plugins.context.ports.ContextSourcesPort``).
        knowledge: The knowledge service.
        search: The search provider of the default stack.
        editor_documents: The editor documents.
        editor_patches: The proposals to editor documents.
        skills: The user's skills (``plugins.skills.ports.SkillCatalogPort``).
        analysis_sources: The documents a document analysis reads, its budget and its frame
            (``plugins.documents.ports.AnalysisSourcesPort``).
    """

    segment_host: Any = None
    context_sources: Any = None
    knowledge: Any = None
    search: Any = None
    editor_documents: Any = None
    editor_patches: Any = None
    skills: Any = None
    analysis_sources: Any = None


class _NotBuilt:
    """The port of a plugin the start left out: a declaration needs no service, and no call reaches it."""

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(f"The plugin of this port is not built ({name}).")


def declarations(ports: PluginPorts, built: PluginRegistry) -> PluginRegistry:
    """Every plugin as it declares itself, built or not, frozen: what the model's tools are made of.

    A plugin *built* holds keeps its manifest; a plugin the start left out is declared over
    stand-ins for its missing ports, which no call reaches, because every call goes through
    the catalog of :func:`bootstrap`, which refuses an operation of a plugin it left out.
    """
    filled = PluginPorts(**{
        name: value if value is not None else _NotBuilt()
        for name, value in ((name, getattr(ports, name)) for name in PluginPorts.__dataclass_fields__)
    })
    registry = PluginRegistry()
    present = set()
    for manifest in built.plugins():
        registry.register_plugin(manifest)
        present.add(manifest.plugin_id)
    builtins = builtins_manifest()
    if builtins.plugin_id not in present:
        registry.register_plugin(builtins)
    for factory in PLUGIN_BUILDERS:
        if factory.plugin_id not in present:
            registry.register_plugin(factory.build(filled))
    registry.freeze()
    return registry


def bootstrap(registry: PluginRegistry, ports: PluginPorts) -> tuple[PluginStatus, ...]:
    """Register the kernel's own operations and every plugin whose ports are there, then freeze *registry*.

    Returns:
        One status per plugin, in the order of :data:`PLUGIN_BUILDERS`.

    Raises:
        ValueError: A manifest breaks a rule or names another plugin; the start
            stops and the catalog stays unfrozen.
        AttributeError: A factory requires a port :class:`PluginPorts` does not have.
    """
    # The kernel's own operations come first; they need no port and are no plugin of the list.
    builtins = builtins_manifest()
    registry.register_plugin(builtins)
    statuses: list[PluginStatus] = []
    for factory in PLUGIN_BUILDERS:
        # A name the ports do not have fails here: a typo is a composition bug,
        # not a missing port.
        missing = [name for name in factory.requires if getattr(ports, name) is None]
        if missing:
            log.warning(
                "Plugin %s not built: ports missing (%s).",
                factory.plugin_id,
                ", ".join(missing),
            )
            statuses.append(
                PluginStatus(
                    factory.plugin_id,
                    registered=False,
                    reason_code="ports_missing",
                    detail=", ".join(missing),
                )
            )
            continue
        manifest = factory.build(ports)
        if manifest.plugin_id != factory.plugin_id:
            raise ValueError(
                f"Plugin factory {factory.plugin_id!r} built the manifest of {manifest.plugin_id!r}."
            )
        registry.register_plugin(manifest)
        statuses.append(PluginStatus(factory.plugin_id, registered=True))
    registry.freeze()
    registered = [builtins.plugin_id, *(status.plugin_id for status in statuses if status.registered)]
    log.info(
        "Plugin catalog frozen with %d operations from %s.",
        len(registry.operations()),
        ", ".join(registered),
    )
    return tuple(statuses)
