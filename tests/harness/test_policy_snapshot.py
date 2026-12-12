"""A segment's policy is one value: what a guard reads of it never changes after the fold."""

from __future__ import annotations

import pytest

from inqtrix.harness.contracts.context import PolicySnapshot


def test_the_policy_holds_frozen_copies_of_what_it_was_given():
    sources = {"web": "available"}
    tools = {"read_canvas"}
    policy = PolicySnapshot(source_access=sources, role_tools=tools, tier_blocked_tools=tools, skill_tools=tools)

    sources["web"] = "disabled"
    tools.add("web_instant")

    assert policy.source_access == {"web": "available"}
    for name in ("role_tools", "tier_blocked_tools", "skill_tools"):
        value = getattr(policy, name)
        assert value == frozenset({"read_canvas"}), name
        assert isinstance(value, frozenset), name
    with pytest.raises(TypeError):
        policy.source_access["web"] = "disabled"  # type: ignore[index]


def test_a_policy_without_a_restriction_keeps_none():
    policy = PolicySnapshot()

    assert policy.role_tools is None
    assert policy.skill_tools is None
    assert policy.tier_blocked_tools == frozenset()
