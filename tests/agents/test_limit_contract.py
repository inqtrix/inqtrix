"""Durable Agent Desk limit-decision contract."""

from __future__ import annotations

from dataclasses import replace

from inqtrix.agents.control_memory import MemoryAgentControlStore
from inqtrix.agents.kernel.deps import run_coro
from inqtrix.agents.limit_contract import (
    LIMIT_CHOICE_CANCEL,
    LIMIT_CHOICE_PARTIAL,
    AgentLimitGate,
    create_or_get_limit_gate,
    effective_extended_limit,
    latest_terminal_limit_choice,
    next_extended_limit,
    parse_limit_gate,
    recorded_limit_choice,
)
from tests._process_loop import run_on_configured_loop


def test_extension_is_monotonic_and_operator_bounded() -> None:
    assert next_extended_limit(current=30, ceiling=60) == 60
    assert next_extended_limit(current=30, ceiling=45, required=44) == 45
    assert next_extended_limit(current=60, ceiling=60) == 60


def test_gate_creation_is_idempotent_and_persists_exact_reason() -> None:
    store = MemoryAgentControlStore()
    gate = AgentLimitGate(
        kind="tool_calls",
        used=29,
        current=30,
        proposed=33,
        ceiling=60,
    )
    first, first_created = run_on_configured_loop(create_or_get_limit_gate(
        store,
        run_id="run_1234567890ab",
        gate=gate,
        language="de",
    ))
    second, second_created = run_on_configured_loop(create_or_get_limit_gate(
        store,
        run_id="run_1234567890ab",
        gate=gate,
        language="de",
    ))

    assert first_created is True
    assert second_created is False
    assert second == first
    assert "29 Werkzeugaufrufe" in first.question
    assert "Kein Aufruf dieses Batches wurde ausgeführt" in first.question
    assert parse_limit_gate(first) == gate


def test_the_limit_card_is_written_in_the_runs_answer_language() -> None:
    """A gate card is a dialogue turn: it must reach the reader in the
    language the run is held in, and an unresolved language must fall back
    to English rather than silently to German."""
    gate = AgentLimitGate(kind="model_calls", used=4, current=3, proposed=6, ceiling=241)
    store = MemoryAgentControlStore()

    german, _ = run_on_configured_loop(create_or_get_limit_gate(
        store, run_id="run_de0000000000", gate=gate, 
        language="de",
    ))
    assert "Grenze von 3 Modellaufrufen" in german.question
    assert "Wie soll der Lauf fortgesetzt werden?" in german.question
    assert [option["label"] for option in german.options] == [
        "Auf 6 erweitern", "Teilstand übernehmen", "Lauf abbrechen",
    ]

    english, _ = run_on_configured_loop(create_or_get_limit_gate(
        store, run_id="run_en0000000000", gate=gate, 
        language="en",
    ))
    assert "limit of 3 model calls" in english.question
    assert "Modellaufrufen" not in english.question
    assert [option["label"] for option in english.options] == [
        "Extend to 6", "Take the partial result", "Cancel the run",
    ]

    neutral, _ = run_on_configured_loop(create_or_get_limit_gate(
        store, run_id="run_xx0000000000", gate=gate, 
        language="",
    ))
    assert "model calls" in neutral.question


def test_a_fixed_ceiling_asks_without_counters_a_reader_cannot_place() -> None:
    gate = AgentLimitGate(kind="model_calls", used=98, current=97, proposed=97, ceiling=97)
    store = MemoryAgentControlStore()

    german, _ = run_on_configured_loop(create_or_get_limit_gate(
        store, run_id="run_de1111111111", gate=gate, language="de",
    ))
    english, _ = run_on_configured_loop(create_or_get_limit_gate(
        store, run_id="run_en1111111111", gate=gate, language="en",
    ))

    assert german.question == (
        "Der Agent hat seine Grenze von 97 Modellaufrufen erreicht."
        " Eine Erweiterung ist hier nicht möglich."
        " Wie soll der Lauf fortgesetzt werden?"
    )
    assert "98" not in english.question and "operator" not in english.question
    assert [option["label"] for option in german.options] == [
        "Teilstand übernehmen", "Lauf abbrechen",
    ]


def test_a_free_text_answer_is_matched_in_both_languages() -> None:
    """The stable option_id is the contract; the label aliases are only a
    convenience for free-text answers and must not stay German-only once the
    card itself can be English."""
    gate = AgentLimitGate(kind="model_calls", used=4, current=3, proposed=6, ceiling=241)
    record, _ = run_on_configured_loop(create_or_get_limit_gate(
        MemoryAgentControlStore(), run_id="run_1234567890ab", gate=gate,
        language="de",
    ))
    for answer, expected in [
        ("Teilstand übernehmen", LIMIT_CHOICE_PARTIAL),
        ("Take the partial result", LIMIT_CHOICE_PARTIAL),
        ("Lauf abbrechen", LIMIT_CHOICE_CANCEL),
        ("Cancel the run", LIMIT_CHOICE_CANCEL),
    ]:
        answered = replace(record, status="answered", answer=answer, option_id="")
        assert recorded_limit_choice(answered) == expected, answer


def test_operator_ceiling_never_offers_a_fake_extension() -> None:
    store = MemoryAgentControlStore()
    gate = AgentLimitGate(
        kind="model_calls", used=145, current=145, proposed=145, ceiling=145
    )
    record, _ = run_on_configured_loop(create_or_get_limit_gate(
        store,
        run_id="run_1234567890ab",
        gate=gate,
        language="de",
    ))
    assert [option["id"] for option in record.options] == ["partial", "cancel"]
    assert "Eine Erweiterung ist hier nicht möglich." in record.question


def test_answered_extension_folds_idempotently_without_resetting_usage() -> None:
    store = MemoryAgentControlStore()
    gate = AgentLimitGate(
        kind="tool_calls", used=30, current=30, proposed=60, ceiling=60
    )
    record, _ = run_on_configured_loop(create_or_get_limit_gate(
        store,
        run_id="run_1234567890ab",
        gate=gate,
        language="de",
    ))
    # The store never overwrites a round; the answer is put in place directly.
    store._clarifications[record.clarification_id] = replace(
        record, status="answered", option_id="extend"
    )

    first = run_on_configured_loop(effective_extended_limit(
        store,
        run_id=record.run_id,
        kind="tool_calls",
        base=30,
        ceiling=60,
    ))
    second = run_on_configured_loop(effective_extended_limit(
        store,
        run_id=record.run_id,
        kind="tool_calls",
        base=30,
        ceiling=60,
    ))
    assert first == second == 60
    assert parse_limit_gate(record).used == 30  # type: ignore[union-attr]


def test_partial_choice_is_terminal_only_after_answer_is_persisted() -> None:
    store = MemoryAgentControlStore()
    gate = AgentLimitGate(
        kind="model_calls", used=73, current=73, proposed=145, ceiling=145
    )
    pending, _ = run_on_configured_loop(create_or_get_limit_gate(
        store,
        run_id="run_1234567890ab",
        gate=gate,
        language="de",
    ))
    assert run_on_configured_loop(latest_terminal_limit_choice(
        store, run_id=pending.run_id
    )) is None

    store._clarifications[pending.clarification_id] = replace(
        pending,
        status="answered",
        option_id=LIMIT_CHOICE_PARTIAL,
    )
    terminal = run_on_configured_loop(latest_terminal_limit_choice(
        store, run_id=pending.run_id
    ))
    assert terminal is not None
    parsed, choice, record = terminal
    assert parsed == gate
    assert choice == LIMIT_CHOICE_PARTIAL
    assert record.status == "answered"


def test_effective_tool_grants_folds_only_run_scoped_tool_approves() -> None:
    """The grant fold: only approve + kind=tool + approval_scope=run grants;
    always-gated tools stay excluded even if such a row slipped in."""
    from inqtrix.harness.contracts.ports import ApprovalRecord
    from inqtrix.agents.limit_contract import effective_tool_grants

    store = MemoryAgentControlStore()
    run_id = "run_grants567890"

    def _row(
        approval_id: str,
        *,
        kind: str = "tool",
        decision: str = "approve",
        scope: str | None = "run",
        tool: str = "web_instant",
    ) -> ApprovalRecord:
        return ApprovalRecord(
            approval_id=approval_id,
            run_id=run_id,
            kind=kind,
            status="approved" if decision else "pending",
            payload={"actions": [{"tool": tool, "args": {}, "summary": ""}]},
            decision=decision,
            decision_payload=(
                {"approval_scope": scope} if scope is not None else {}
            ),
        )

    rows = [
        _row("apr_granted"),
        _row("apr_once", scope=None),
        _row("apr_rejected", decision="reject"),
        _row("apr_plan", kind="plan"),
        _row("apr_skill", tool="load_skill"),
        # Defense in depth: the service refuses this, and the fold
        # refuses to honor one that slipped in anyway.
        _row("apr_patch", tool="propose_editor_patch"),
    ]
    for row in rows:
        if row.kind == "tool":
            run_coro(store.create_approval(row))
        else:
            # A stored approval of a mission run: data no run creates any
            # more, put into the store as stored.
            with store._lock:
                store._approvals[row.approval_id] = row

    always_gated = frozenset({"propose_editor_patch"})
    grants = run_on_configured_loop(effective_tool_grants(store, run_id=run_id, decided_by=None, always_gated=always_gated))
    assert grants == frozenset({"web_instant", "load_skill"})
    assert (
        run_on_configured_loop(effective_tool_grants(store, run_id="run_other", decided_by=None, always_gated=always_gated))
        == frozenset()
    )


def test_a_run_grant_of_one_reading_tool_holds_for_every_reading_tool() -> None:
    """Reading changes nothing: one search or read freed for the run frees the
    run's searching and reading; a tool that writes keeps its own grant."""
    from inqtrix.harness.contracts.ports import ApprovalRecord
    from inqtrix.agents.limit_contract import effective_tool_grants

    store = MemoryAgentControlStore()
    reading = frozenset({"web_instant", "search_project_knowledge", "load_skill", "delegate_batch"})

    def _grant(run_id: str, tool: str) -> None:
        run_coro(store.create_approval(ApprovalRecord(
            approval_id=f"apr_{run_id}_{tool}", run_id=run_id, kind="tool", status="approved",
            payload={"actions": [{"tool": tool, "args": {}, "summary": ""}]},
            decision="approve", decision_payload={"approval_scope": "run"},
        )))

    def _fold(run_id: str, always_gated: frozenset[str] = frozenset()) -> frozenset[str]:
        return run_on_configured_loop(effective_tool_grants(
            store, run_id=run_id, decided_by=None, always_gated=always_gated, read_only=reading,
        ))

    _grant("run_reads", "web_instant")
    assert _fold("run_reads") == reading
    # A tool that asks about every call stays out, even where it only reads.
    assert _fold("run_reads", always_gated=frozenset({"load_skill"})) == reading - {"load_skill"}
    _grant("run_writes", "write_canvas")
    assert _fold("run_writes") == frozenset({"write_canvas"})
    assert _fold("run_none") == frozenset()


def test_model_call_and_tool_extensions_cannot_authorize_each_other() -> None:
    from inqtrix.agents.kernel.algorithm import _partial_limit_answer

    for kind in ("model_calls", "tool_calls"):
        store = MemoryAgentControlStore()
        gate = AgentLimitGate(kind=kind, used=60, current=60, proposed=120, ceiling=120)
        record, _ = run_on_configured_loop(create_or_get_limit_gate(
            store, run_id="run_1234567890ab", gate=gate, language="de",
        ))
        assert parse_limit_gate(record) == gate
        if kind == "model_calls":
            assert "60 Modellaufrufen" in record.question
            assert "Modellaufrufe" in _partial_limit_answer(gate, [], language="de")
            assert gate.narration() == (
                "agent_limit_model_calls_extendable", {"current": 60, "proposed": 120, "ceiling": 120},
            )
            fixed = replace(gate, proposed=60, ceiling=60)
            assert fixed.narration() == ("agent_limit_model_calls_fixed", {"current": 60})
            english, _ = run_on_configured_loop(create_or_get_limit_gate(
                store, run_id=record.run_id, gate=fixed, language="en",
            ))
            assert "60 model calls" in english.question
            assert [item["id"] for item in english.options] == ["partial", "cancel"]
        store._clarifications[record.clarification_id] = replace(record, status="answered", option_id="extend")
        for meter in ("tool_calls", "model_calls"):
            assert run_on_configured_loop(effective_extended_limit(
                store, run_id=record.run_id, kind=meter, base=60, ceiling=120,
            )) == (120 if meter == kind else 60)
