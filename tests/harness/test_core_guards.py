"""The kernel's guards: role, tier and source access, one pure rule each, in the order the host always checked them.

A rule reads the segment's snapshot and words its refusal as the kernel always did. A call
without a model tool, or in a context without a snapshot, meets none of them: the host's own
calls, such as the collection listing of an approval card, stay unchecked as before.
"""

from __future__ import annotations

import dataclasses

import pytest

from inqtrix.harness import builtins_manifest
from inqtrix.harness.contracts.context import PolicySnapshot
from inqtrix.harness.contracts.evidence import SourceKind
from inqtrix.harness.contracts.operations import ModelToolSpec
from inqtrix.harness.core_guards import CORE_GUARDS, role_refusal, source_refusal, tier_refusal
from tests.harness.dispatch_probe import answering, invocation, segment, spec

ROLE = PolicySnapshot(role="review", role_tools=frozenset({"read_evidence"}))
TIER = PolicySnapshot(tier="schnell", tier_blocked_tools=frozenset({"ask_user"}))
WEB_OFF = PolicySnapshot(source_access={"web": "disabled", "knowledge": "available"})


def test_a_role_refuses_every_tool_outside_its_list():
    assert role_refusal(ROLE, "read_evidence") is None
    assert role_refusal(ROLE, "web_instant") == "Tool web_instant is not part of the 'review' role."
    assert role_refusal(PolicySnapshot(), "web_instant") is None


def test_a_tier_names_what_to_do_instead_of_a_tool_it_takes_away():
    assert tier_refusal(TIER, "ask_user", "make a visibly named assumption") == (
        "Tool ask_user is not available in the tier 'schnell' — make a visibly named assumption."
    )
    assert tier_refusal(TIER, "ask_user", "") == "Tool ask_user is not available in the tier 'schnell' — answer in the chat."
    assert tier_refusal(TIER, "read_evidence", "") is None
    assert tier_refusal(PolicySnapshot(tier_blocked_tools=frozenset({"ask_user"})), "ask_user", "") is None


def test_a_source_the_run_may_not_reach_refuses_its_tools():
    assert source_refusal(WEB_OFF, "web_instant", "web") == (
        "Tool web_instant is denied by the source policy (source_policy.web=disabled)."
    )
    assert source_refusal(WEB_OFF, "search_project_knowledge", "knowledge") is None
    assert source_refusal(WEB_OFF, "read_canvas", None) is None
    # A kind the snapshot does not name is closed.
    assert source_refusal(PolicySnapshot(), "web_instant", "web") is not None


def _tool_spec(name: str, *, source_kind: SourceKind | None = None, hint: str = ""):
    return dataclasses.replace(
        spec("probe.read", answering()),
        model_tool=ModelToolSpec(name=name, description="A probe.", blocked_hint=hint),
        source_kind=source_kind,
    )


@pytest.mark.parametrize(
    ("policy", "tool", "source_kind", "hint", "refusal"),
    [
        (ROLE, "web_instant", None, "", "Tool web_instant is not part of the 'review' role."),
        (TIER, "ask_user", None, "make a visibly named assumption",
         "Tool ask_user is not available in the tier 'schnell' — make a visibly named assumption."),
        (WEB_OFF, "web_instant", SourceKind.WEB, "", "Tool web_instant is denied by the source policy (source_policy.web=disabled)."),
    ],
    ids=["role", "tier", "source"],
)
def test_the_guards_ask_the_rules_with_what_the_manifest_declares(policy, tool, source_kind, hint, refusal):
    operation = _tool_spec(tool, source_kind=source_kind, hint=hint)
    ctx = dataclasses.replace(segment(), policy=policy)

    refusals = [guard.deny(operation, invocation("probe.read"), ctx) for guard in CORE_GUARDS]

    assert [text for text in refusals if text] == [refusal]


def test_a_call_without_a_snapshot_or_without_a_tool_meets_no_rule():
    everything_off = PolicySnapshot(role="review", role_tools=frozenset(), tier="schnell",
                                    tier_blocked_tools=frozenset({"web_instant"}))
    with_tool = _tool_spec("web_instant", source_kind=SourceKind.WEB)
    without_tool = spec("probe.read", answering())

    assert [guard.deny(with_tool, invocation("probe.read"), segment()) for guard in CORE_GUARDS] == [None, None, None]
    closed = dataclasses.replace(segment(), policy=everything_off)
    assert [guard.deny(without_tool, invocation("probe.read"), closed) for guard in CORE_GUARDS] == [None, None, None]


def test_the_kernels_manifest_carries_its_guards_in_the_order_the_host_checked_them():
    assert [guard.guard_id for guard in builtins_manifest().guards] == [
        "core.role", "core.tier", "core.source_access",
    ]
