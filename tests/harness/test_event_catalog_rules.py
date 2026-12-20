"""The event catalog takes each type once, a plugin's types under its own prefix, and names no unknown type."""

from __future__ import annotations

import dataclasses

import pytest

from inqtrix.harness.contracts.events import CORE_EVENT_TYPES, EventTypeSpec
from inqtrix.harness.contracts.plugins import PluginManifest
from inqtrix.harness.events import EventCatalog, UnknownEventType


def _manifest(plugin_id: str, *events: EventTypeSpec) -> PluginManifest:
    return PluginManifest(
        plugin_id=plugin_id, version="1", contract_version=1, namespaces=(plugin_id,), requires=(), operations=(),
        events=events,
    )


def test_a_plugin_declares_its_types_under_its_own_prefix() -> None:
    catalog = EventCatalog.build([_manifest("notes", EventTypeSpec("inqtrix.notes.saved", "notes"))])

    assert "inqtrix.notes.saved" in catalog
    assert catalog.spec("inqtrix.notes.saved").owner == "notes"


def test_a_type_outside_the_plugins_prefix_is_refused() -> None:
    with pytest.raises(ValueError, match="outside"):
        EventCatalog.build([_manifest("notes", EventTypeSpec("inqtrix.canvas.saved", "notes"))])


def test_a_type_declared_twice_is_refused() -> None:
    core = dataclasses.replace(CORE_EVENT_TYPES[0])
    with pytest.raises(ValueError, match="twice"):
        EventCatalog.build([_manifest("notes", EventTypeSpec("inqtrix.notes.saved", "notes")), _manifest("other", core)])


def test_an_unknown_type_is_named_and_refused() -> None:
    catalog = EventCatalog.build([])

    with pytest.raises(UnknownEventType, match="inqtrix.never.sent"):
        catalog.spec("inqtrix.never.sent")
