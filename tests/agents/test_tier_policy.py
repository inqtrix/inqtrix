"""Offered agent tiers, their plugin plans and the settings accepted on the wire."""

from __future__ import annotations

import pytest

from inqtrix.agents.presets import TIER_PRESETS, blocked_kernel_tools, review_required, tiers_manifest
from inqtrix.harness.contracts.tiers import TierId
from tests._catalog import declared_catalog


def test_web_policy_per_tier_matches_the_table():
    catalog = declared_catalog()
    assert catalog.plans_for(TierId.SCHNELL)["web_research"].profile is None
    assert catalog.plans_for(TierId.GRUENDLICH)["web_research"].profile == "compact"
    assert catalog.plans_for(TierId.TIEF)["web_research"].profile == "deep"
    assert catalog.plans_for(TierId.STANDARD)["web_research"].profile == "schnell"


def test_capabilities_payload_mirrors_the_policy_table():
    catalog = declared_catalog()
    payload = tiers_manifest(catalog, maximum=TierId.TIEF, token_cap=0, cost_cap=0)
    assert [entry["id"] for entry in payload] == list(TierId)
    for entry in payload:
        tier = TierId(entry["id"])
        preset = TIER_PRESETS[tier]
        assert entry["clarification_rounds"] == preset.interaction.clarification_rounds
        assert entry["response_form"] == preset.response_form
        assert entry["plans"] == {k: v.model_dump(mode="json") for k, v in catalog.plans_for(tier).items()}
        assert not {"latency_hint", "mission"} & entry.keys()
        assert entry["verify"] == preset.quality.verify
        assert review_required(entry["verify"]) is (tier in {TierId.GRUENDLICH, TierId.TIEF, TierId.ULTRA})


def test_schnell_caps_both_source_searches_at_one():
    catalog = declared_catalog()
    quick = catalog.plans_for(TierId.SCHNELL)
    assert quick["web_research"].operation_caps["web.search.instant"] == 1
    assert quick["knowledge"].operation_caps["knowledge.search"] == 1
    for tier in [TierId.GRUENDLICH, TierId.TIEF]:
        assert "knowledge.search" not in catalog.plans_for(tier)["knowledge"].operation_caps


def test_unknown_tier_fails_loudly():
    with pytest.raises(ValueError):
        TierId("extrem")


def test_the_kernel_tools_a_stufe_removes_are_derived_from_the_table():
    """The ladder is one search, then research children: ``schnell`` starts
    no child at all, a batch included, and the kernel tools a Stufe removes
    are DERIVED from the table — never a second list. ``write_canvas`` is
    never removed: a document on request is possible in every Stufe."""
    assert blocked_kernel_tools(TIER_PRESETS["schnell"]) == frozenset(
        {"ask_user", "run_web_research", "delegate_batch", "analyze_document"}
    )
    assert blocked_kernel_tools(TIER_PRESETS["gruendlich"]) == frozenset()
    assert blocked_kernel_tools(TIER_PRESETS["tief"]) == frozenset()
    assert all(
        "write_canvas" not in blocked_kernel_tools(TIER_PRESETS[t])
        for t in TierId
    )


@pytest.mark.parametrize("tier,maximum,higher", [
    ("schnell", "standard", True), ("schnell", "schnell", False),
    ("standard", "gruendlich", True), ("standard", "standard", False),
    ("gruendlich", "tief", True), ("tief", "ultra", False),
])
def test_the_partial_answer_only_suggests_an_available_tier(tier, maximum, higher):
    from inqtrix.agents.kernel.algorithm import _partial_limit_answer
    from inqtrix.agents.limit_contract import AgentLimitGate
    from inqtrix.agents.presets import has_higher_tier

    gate = AgentLimitGate(kind="tool_calls", current=1, ceiling=1, proposed=1, used=1)
    receipt = _partial_limit_answer(
        gate, [], language="de", higher_tier=has_higher_tier(TierId(tier), TierId(maximum)),
    )
    assert ("höheren Stufe" in receipt) is higher
    assert "grenze" in receipt.lower()
