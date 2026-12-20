"""The published manifest matches its snapshot, which the interface reads as the same contract.

An operation or a run event type added, removed or renamed, a changed risk word, version, label,
tool name, schema or presentation, and a raised event contract show here first. Regenerate the
snapshot with ``uv run python -m tests.architecture.registry_snapshot``, or with
``INQTRIX_RECORD_GOLDEN=1`` over this file, and read the diff. The interface's test of backend
names (``noBackendNames.test.ts``), its descriptor test and its event contract test read the
snapshot.
"""

from __future__ import annotations

import json
import os

import pytest

from inqtrix.harness.contracts.operations import IconKey
from tests._catalog import declared_catalog
from tests.architecture.registry_snapshot import DECLARATIONS, SNAPSHOT, current_declarations, current_manifest, main


def test_the_published_manifest_matches_its_snapshot():
    if os.environ.get("INQTRIX_RECORD_GOLDEN") == "1":
        main()
        pytest.skip("snapshots recorded")

    assert current_manifest() == json.loads(SNAPSHOT.read_text(encoding="utf-8")), (
        "the manifest changed: regenerate the snapshot with "
        "`uv run python -m tests.architecture.registry_snapshot` and read the diff"
    )


def test_the_declarations_the_server_keeps_match_their_snapshot():
    """Approval rules, sources, skill fields, interrupts and argument shapes change only with a visible diff."""
    assert current_declarations() == json.loads(DECLARATIONS.read_text(encoding="utf-8")), (
        "a declaration changed: regenerate the snapshots with "
        "`uv run python -m tests.architecture.registry_snapshot` and read the diff of registry_declarations.json"
    )


def test_the_declarations_name_every_tool_and_every_mode_of_its_rule():
    entries = json.loads(DECLARATIONS.read_text(encoding="utf-8"))
    tools = {entry["tool"]["name"] for entry in entries if entry["tool"] is not None}
    published = json.loads(SNAPSHOT.read_text(encoding="utf-8"))["tools"]

    assert tools == {entry["tool"] for entry in published if entry["tool"]}
    assert all({"strict", "balanced", "autonomous", "always"} <= set(entry["approval"]) for entry in entries)


def test_the_snapshot_shows_every_tool_of_the_model_with_a_glyph_of_the_closed_set():
    entries = json.loads(SNAPSHOT.read_text(encoding="utf-8"))["tools"]
    published_tools = {entry["tool"] for entry in entries if entry["tool"] is not None}
    model_tools = {
        spec.model_tool.name for spec in declared_catalog().operations() if spec.model_tool is not None
    }

    assert published_tools == model_tools
    assert len(published_tools) == 18
    assert {entry["icon_key"] for entry in entries} <= {key.value for key in IconKey}
    # The interface derives nothing from an operation's name: no entry carries one as its presentation.
    assert all("activity_operation" not in entry for entry in entries)
