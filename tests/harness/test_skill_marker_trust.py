"""A skill counts as loaded only from a tool the catalog trusts with it, whatever the tool is called.

The marker's reader takes the loaders the catalog declares (``TrustedArtifact.SKILL_ACTIVATION``), so
a renamed loader keeps its trust and a tool that only relays a marker-shaped text never gains it.
"""

from __future__ import annotations

import pytest

pytest.importorskip("langchain")

from langchain_core.messages import ToolMessage  # noqa: E402

from inqtrix.harness.contracts.markers import SKILL_LOADED_MARKER, loaded_skill_result  # noqa: E402


def _result(tool: str) -> ToolMessage:
    marker = SKILL_LOADED_MARKER.format(skill_id="sk_brief", revision="3")
    return ToolMessage(content=f"{marker}\nWrite briefly.", name=tool, tool_call_id="call_1")


def test_a_skill_counts_as_loaded_from_the_tool_the_catalog_declares_whatever_its_name():
    assert loaded_skill_result(_result("open_skill"), frozenset({"open_skill"}))


def test_a_tool_the_catalog_does_not_trust_loads_no_skill_even_under_the_old_name():
    assert not loaded_skill_result(_result("load_skill"), frozenset({"open_skill"}))
    assert not loaded_skill_result(_result("web_instant"), frozenset({"load_skill"}))


def test_the_runtime_keeps_only_the_skills_its_loaders_loaded():
    from inqtrix.harness.runtime.compaction import loaded_skills

    messages = [_result("open_skill"), _result("web_instant")]

    assert loaded_skills(messages, frozenset({"open_skill"})) == [messages[0].content]
