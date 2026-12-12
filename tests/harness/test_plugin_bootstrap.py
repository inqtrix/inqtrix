"""The one start of the plugin catalog: every plugin with its ports, every other one said aloud.

``bootstrap`` registers the plugins in their fixed order, leaves a plugin whose port
is missing out with a WARNING and a status that names the port, stops the start on a
manifest that breaks a rule, and freezes the catalog before anything reads it. The
container runs it exactly once, on the services the capability catalog wraps.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from types import SimpleNamespace

import pytest

from inqtrix import plugins
from inqtrix.harness import PluginRegistry
from inqtrix.harness.contracts.plugins import (
    PLUGIN_CONTRACT_VERSION,
    PluginFactory,
    PluginManifest,
    PluginStatus,
)
from inqtrix.plugins import PluginPorts, bootstrap

PORTS = PluginPorts(
    segment_host=object(),
    context_sources=object(),
    knowledge=object(),
    search=object(),
    editor_documents=object(),
    editor_patches=object(),
    skills=object(),
    analysis_sources=SimpleNamespace(document_limit=3),
)
PLUGIN_ORDER = ["context", "knowledge", "documents", "web_research", "editor", "canvas", "skills"]
OPERATION_ORDER = [
    "context.read",
    "context.search",
    "knowledge.collections.list",
    "knowledge.search",
    "knowledge.document.read",
    "knowledge.document.cite",
    "documents.analyze",
    "web.search.instant",
    "editor.document.read",
    "editor.document.search",
    "editor.patch.propose",
    "canvas.write",
    "canvas.read",
    "skills.load",
]


def _factory(plugin_id: str, *, manifest_id: str | None = None, **changes) -> PluginFactory:
    fields = {
        "plugin_id": manifest_id or plugin_id,
        "version": "1.0.0",
        "contract_version": PLUGIN_CONTRACT_VERSION,
        "namespaces": (plugin_id,),
        "requires": (),
        "operations": (),
    }
    fields.update(changes)
    return PluginFactory(plugin_id=plugin_id, requires=(), build=lambda ports: PluginManifest(**fields))


def test_every_plugin_with_its_ports_is_registered_in_the_fixed_order(caplog):
    registry = PluginRegistry()

    with caplog.at_level(logging.INFO, logger="inqtrix.plugins"):
        statuses = bootstrap(registry, PORTS)

    assert registry.frozen
    # The kernel's own operations come first; the statuses name the plugins of the list only.
    assert [manifest.plugin_id for manifest in registry.plugins()] == ["harness", *PLUGIN_ORDER]
    assert [spec.operation_id for spec in registry.operations()] == ["agent.delegate", "evidence.read", "interaction.ask_user", "research.report.read", "web.research", *OPERATION_ORDER]
    assert statuses == tuple(PluginStatus(plugin_id, registered=True) for plugin_id in PLUGIN_ORDER)
    assert (
        "Plugin catalog frozen with 19 operations from harness, context, knowledge, documents, web_research, editor, canvas, skills."
        in caplog.messages
    )


def test_a_plugin_without_its_port_is_left_out_aloud(caplog):
    registry = PluginRegistry()

    with caplog.at_level(logging.WARNING, logger="inqtrix.plugins"):
        statuses = bootstrap(registry, dataclasses.replace(PORTS, knowledge=None))

    assert registry.frozen
    assert statuses[1] == PluginStatus(
        "knowledge", registered=False, reason_code="ports_missing", detail="knowledge"
    )
    assert [status.plugin_id for status in statuses if status.registered] == ["context", "web_research", "editor", "canvas", "skills"]
    assert not [spec for spec in registry.operations() if spec.operation_id.startswith("knowledge.")]
    assert "Plugin knowledge not built: ports missing (knowledge)." in caplog.messages


def test_a_plugin_missing_two_ports_names_both():
    registry = PluginRegistry()

    statuses = bootstrap(registry, dataclasses.replace(PORTS, editor_documents=None, segment_host=None))

    by_plugin = {status.plugin_id: status for status in statuses}
    assert by_plugin["editor"].detail == "editor_documents, segment_host"
    assert by_plugin["knowledge"].detail == "segment_host"
    # The analysis reads through the knowledge plugin: it stays out with it.
    assert by_plugin["documents"].detail == "segment_host"
    assert by_plugin["web_research"].detail == "segment_host"
    assert by_plugin["context"].registered


def test_without_any_port_the_catalog_is_still_frozen_with_the_plugins_that_need_none():
    """The canvas writes over the segment's own artifact port, so no service is missing for it, and the
    kernel's own operations need no port either; the skills plugin, and with it its guard, needs the
    skill catalog."""
    registry = PluginRegistry()

    statuses = bootstrap(registry, PluginPorts())

    assert registry.frozen
    assert [spec.operation_id for spec in registry.operations()] == ["agent.delegate", "evidence.read", "interaction.ask_user", "research.report.read", "web.research", "canvas.write", "canvas.read"]
    assert [status.plugin_id for status in statuses if status.registered] == ["canvas"]
    assert statuses[-1] == PluginStatus("skills", registered=False, reason_code="ports_missing", detail="skills")


def test_a_manifest_that_breaks_a_rule_stops_the_start_before_the_freeze(monkeypatch):
    monkeypatch.setattr(plugins, "PLUGIN_BUILDERS", (_factory("alpha", contract_version=PLUGIN_CONTRACT_VERSION + 1),))
    registry = PluginRegistry()

    with pytest.raises(ValueError, match="contract version"):
        bootstrap(registry, PORTS)
    assert not registry.frozen


def test_a_factory_that_builds_another_plugin_stops_the_start(monkeypatch):
    monkeypatch.setattr(plugins, "PLUGIN_BUILDERS", (_factory("alpha", manifest_id="beta", namespaces=("beta",)),))
    registry = PluginRegistry()

    with pytest.raises(ValueError, match="built the manifest of 'beta'"):
        bootstrap(registry, PORTS)
    assert not registry.frozen


def test_a_port_name_the_ports_do_not_have_is_a_composition_bug(monkeypatch):
    monkeypatch.setattr(
        plugins, "PLUGIN_BUILDERS", (dataclasses.replace(_factory("alpha"), requires=("knowlege",)),)
    )

    with pytest.raises(AttributeError, match="knowlege"):
        bootstrap(PluginRegistry(), PORTS)


def test_the_container_starts_the_catalog_once_on_its_services(monkeypatch):
    from inqtrix.providers.base import ProviderContext
    from inqtrix.server import container as composition
    from inqtrix.settings import Settings
    from tests.contract._app import StubSearch
    from tests.test_knowledge_routes import KnowledgeStubLLM

    calls = []
    original = composition.bootstrap

    def counting(registry, ports):
        calls.append(ports)
        return original(registry, ports)

    monkeypatch.setattr(composition, "bootstrap", counting)
    container = composition.build_container(
        providers=ProviderContext(llm=KnowledgeStubLLM(), search=StubSearch()),
        strategies=None,
        settings=Settings(),
        semaphore_factory=lambda: asyncio.Semaphore(1),
    )
    try:
        assert len(calls) == 1
        catalog = container.plugin_registry
        assert catalog.frozen
        registered = {status.plugin_id for status in container.plugin_statuses if status.registered}
        assert {"harness", *registered} == {manifest.plugin_id for manifest in catalog.plugins()}
        assert calls[0].editor_documents is container.editor_persistence_service
    finally:
        container.execution_lanes.close()
