"""The rule that decides whether a call waits for the user's approval, read for one call in one mode.

A free mode asks nothing and a gated one always asks; a mode that asks until the user consented
reads the run grant of the tool, or the rule's own reading of consent; a rule's condition must
hold in every mode. A mode nobody knows fails instead of running without its gate.
"""

from __future__ import annotations

import dataclasses

import pytest

from inqtrix.harness import AUTONOMY_MODES, PluginRegistry, always_gated_tools, read_only_tools, requires_gate
from inqtrix.harness.contracts.operations import ApprovalRule, GateMode, GateState, ToolCallView

GATED_IN_STRICT = ApprovalRule(strict=GateMode.GATE, balanced=GateMode.FREE, autonomous=GateMode.FREE)
GRANTABLE = ApprovalRule(strict=GateMode.GATE, balanced=GateMode.GATE_UNLESS_GRANTED, autonomous=GateMode.FREE)
NOTHING = GateState()
GRANTED = GateState(granted_tools=frozenset({"probe"}))


def _call(*, scoped: bool = False, effective: bool = True, runs: bool = True) -> ToolCallView:
    return ToolCallView(name="probe", args={"scoped": scoped, "effective": effective}, runs=runs)


def _scoped(call: ToolCallView, state: GateState) -> bool:
    return bool(call.args.get("scoped"))


def _takes_effect(call: ToolCallView, state: GateState) -> bool:
    """A condition of the kind a rule may name: the call can take effect at all."""
    return bool(call.args.get("effective"))


def test_a_free_mode_asks_nothing_and_a_gated_mode_always_asks():
    assert [requires_gate(GATED_IN_STRICT, _call(), NOTHING, mode) for mode in AUTONOMY_MODES] == [True, False, False]
    # A grant frees nothing where the mode does not ask for consent.
    assert requires_gate(GATED_IN_STRICT, _call(), GRANTED, "strict") is True


def test_a_mode_that_asks_until_consent_reads_the_run_grant_of_the_tool():
    assert requires_gate(GRANTABLE, _call(), NOTHING, "balanced") is True
    assert requires_gate(GRANTABLE, _call(), GateState(granted_tools=frozenset({"another"})), "balanced") is True
    assert requires_gate(GRANTABLE, _call(), GRANTED, "balanced") is False
    # The grant counts in the balanced mode only: strict asks about every call.
    assert requires_gate(GRANTABLE, _call(), GRANTED, "strict") is True


def test_a_rules_own_reading_of_consent_replaces_the_run_grant():
    """The rule says what counts as consent; a grant of the tool counts only where the rule reads it."""
    rule = dataclasses.replace(GRANTABLE, consented=_scoped)

    assert requires_gate(rule, _call(scoped=True), NOTHING, "balanced") is False
    assert requires_gate(rule, _call(scoped=False), NOTHING, "balanced") is True
    assert requires_gate(rule, _call(scoped=False), GRANTED, "balanced") is True
    # Consent is read only where the mode asks until the user consented.
    assert requires_gate(rule, _call(scoped=True), NOTHING, "strict") is True


def test_a_rules_condition_must_hold_in_every_mode():
    rule = dataclasses.replace(GRANTABLE, when=_takes_effect)

    for mode in ("strict", "balanced"):
        assert requires_gate(rule, _call(effective=True), NOTHING, mode) is True
        assert requires_gate(rule, _call(effective=False), NOTHING, mode) is False
    # The condition holds and the user consented: nothing to ask.
    assert requires_gate(rule, _call(effective=True), GRANTED, "balanced") is False
    # A condition cannot gate a call its mode leaves free.
    assert requires_gate(rule, _call(effective=True), NOTHING, "autonomous") is False


@pytest.mark.parametrize("rule", [GATED_IN_STRICT, GRANTABLE], ids=["gated-in-strict", "grantable"])
def test_a_call_that_does_not_run_asks_nothing_in_any_mode(rule):
    """A call its turn's guard answers instead, such as a second call that would halt the segment, never runs:
    a card for it could never take effect."""
    assert [requires_gate(rule, _call(runs=False), NOTHING, mode) for mode in AUTONOMY_MODES] == [False, False, False]


@pytest.mark.parametrize("rule", [GATED_IN_STRICT, GRANTABLE], ids=["gated-in-strict", "grantable"])
def test_a_mode_nobody_knows_fails_instead_of_running_without_its_gate(rule):
    with pytest.raises(ValueError, match="Unknown autonomy mode: 'balancd'"):
        requires_gate(rule, _call(), NOTHING, "balancd")


def test_the_tools_gated_in_every_mode_are_read_from_the_catalog():
    from tests._catalog import declared_catalog

    built = PluginRegistry()
    built.freeze()

    assert always_gated_tools(built) == frozenset()
    assert always_gated_tools(declared_catalog(built)) == frozenset()


def test_the_reading_tools_a_run_grant_frees_together_are_the_catalogs_reading_operations():
    from tests._catalog import declared_catalog

    reading = read_only_tools(declared_catalog())
    assert {"web_instant", "search_project_knowledge", "run_web_research", "delegate_batch", "load_skill"} <= reading
    assert not reading & {"write_canvas", "propose_editor_patch"}
    assert read_only_tools(None) == frozenset()


def test_a_rules_signature_names_its_conditions_by_module_and_name():
    """A function object reads differently in every process; its module and name do not."""
    from inqtrix.harness import rule_signature

    rule = dataclasses.replace(GRANTABLE, when=_takes_effect, consented=_scoped, user_conditional=True)

    assert rule_signature(rule, "balanced") == {
        "gate": "gate_unless_granted",
        "always": False,
        "when": f"{__name__}._takes_effect",
        "consented": f"{__name__}._scoped",
        "user_conditional": True,
    }
    assert (rule_signature(rule, "strict")["gate"], rule_signature(rule, "autonomous")["gate"]) == ("gate", "free")
    assert rule_signature(GATED_IN_STRICT, "strict")["when"] is None


def test_the_digest_of_the_rules_is_the_same_for_the_same_entries_and_changes_with_any_of_them():
    from inqtrix.harness import interrupt_config_hash

    entries = {"alpha": {"gate": "gate", "version": 1}, "beta": {"gate": "free", "version": 1}}
    digest = interrupt_config_hash("balanced", entries)

    # The order the entries come in changes nothing.
    assert digest == interrupt_config_hash("balanced", dict(reversed(list(entries.items()))))
    others = [
        interrupt_config_hash("strict", entries),
        interrupt_config_hash("balanced", {**entries, "alpha": {"gate": "free", "version": 1}}),
        interrupt_config_hash("balanced", {**entries, "alpha": {"gate": "gate", "version": 2}}),
        interrupt_config_hash("balanced", {"alpha": entries["alpha"]}),
    ]
    assert len({digest, *others}) == 5
