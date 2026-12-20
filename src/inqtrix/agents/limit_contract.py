"""Durable user decisions for recoverable Agent Desk run limits.

Recoverable limits reuse the existing clarification row plus the native
run's ``waiting_for_input -> queued`` compare-and-swap.  The clarification is
the durable decision record; run events are only signals.  This deliberately
does not add another run lifecycle, queue, or model-authored budget channel.

Only checkpoint-safe limits belong here.  A caller may park after reaching a
limit when replay resumes from an authoritative checkpoint without repeating
already charged work.  Provider/token ceilings whose latest work is not yet
checkpointed remain non-recoverable typed stops.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from collections.abc import Collection
from typing import Any, Literal

from inqtrix.i18n import t, t_count
from inqtrix.harness.contracts.control import AgentControlStore
from inqtrix.harness.contracts.narration import NARRATION_TEMPLATES
from inqtrix.harness.contracts.ports import (
    ClarificationNotFound,
    ClarificationRecord,
)


LIMIT_CHOICE_EXTEND = "extend"
LIMIT_CHOICE_PARTIAL = "partial"
LIMIT_CHOICE_CANCEL = "cancel"

LimitKind = Literal["tool_calls", "model_calls", "wall_seconds", "tokens", "cost_micros"]
LimitChoice = Literal["extend", "partial", "cancel"]

_LIMIT_ID = re.compile(
    r"^clr_[A-Za-z0-9]+_limit_"
    r"(?P<kind>tool_calls|model_calls|wall_seconds|tokens|cost_micros)_"
    r"(?P<used>[0-9]+)_"
    r"(?P<current>[0-9]+)_"
    r"(?P<proposed>[0-9]+)_"
    r"(?P<ceiling>[0-9]+)$"
)


@dataclass(frozen=True)
class AgentLimitGate:
    """One server-authored recoverable limit decision."""

    kind: LimitKind
    current: int
    proposed: int
    ceiling: int
    used: int

    @property
    def extendable(self) -> bool:
        return self.proposed > self.current and self.proposed <= self.ceiling

    def clarification_id(self, run_id: str) -> str:
        return (
            f"clr_{run_id[-12:]}_limit_{self.kind}_"
            f"{self.used}_{self.current}_{self.proposed}_{self.ceiling}"
        )

    def narration(self) -> tuple[str, dict[str, int]]:
        """The gate's transcript line: its template, and the numbers of the gate that template names.

        The line says what the card's question says (:func:`create_or_get_limit_gate`),
        worded by the desk.
        """
        key = f"agent_limit_{self.kind}_{'extendable' if self.extendable else 'fixed'}"
        return key, {name: getattr(self, name) for name in NARRATION_TEMPLATES[key]}

    def payload(self, *, clarification_id: str) -> dict[str, Any]:
        return {
            "clarification_id": clarification_id,
            "kind": self.kind,
            "used": self.used,
            "limit": self.current,
            "next_limit": self.proposed if self.extendable else None,
            "ceiling": self.ceiling,
            "extendable": self.extendable,
            "choices": [
                *([LIMIT_CHOICE_EXTEND] if self.extendable else []),
                LIMIT_CHOICE_PARTIAL,
                LIMIT_CHOICE_CANCEL,
            ],
        }


def next_extended_limit(*, current: int, ceiling: int, required: int = 0) -> int:
    """Return the next monotonic limit inside the operator ceiling.

    The step doubles the current allowance, while an overflowing model batch
    can require a larger minimum.  ``current`` is returned when the ceiling is
    already binding; the UI then offers partial completion or cancellation,
    never a fake extension.
    """

    current = max(1, int(current))
    ceiling = max(current, int(ceiling))
    required = max(current + 1, int(required or 0))
    return min(ceiling, max(current * 2, required))


def _duration(seconds: int) -> str:
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return " ".join(f"{n} {unit}" for n, unit in ((hours, "h"), (minutes, "min"), (seconds, "s")) if n)


def _allowance(kind: LimitKind, value: int, words: dict[str, str]) -> str:
    if kind == "tokens":
        return t_count(words, "agent_limit_token_amount", value)
    whole, fraction = divmod(value, 1_000_000)
    amount = f"{whole}.{fraction:06d}".rstrip("0").rstrip(".")
    if words["language"] == "de":
        amount = amount.replace(".", ",")
    return f"{amount} USD"


async def create_or_get_limit_gate(
    control: AgentControlStore,
    *,
    run_id: str,
    gate: AgentLimitGate,
    language: str,
) -> tuple[ClarificationRecord, bool]:
    """Create the deterministic clarification once; return ``(row, created)``.

    ``language`` is the run's resolved answer language. The card is a dialogue
    turn, so it is written once in the language the run is being held in; the
    stable ``option_id`` (not the label) is what the answer is matched on.
    """

    clarification_id = gate.clarification_id(run_id)
    try:
        return await control.get_clarification(run_id, clarification_id), False
    except ClarificationNotFound:
        pass

    words = {"language": language or ""}
    timed = gate.kind == "wall_seconds"
    spending = gate.kind in ("tokens", "cost_micros")
    proposed: int | str = gate.proposed
    if timed:
        proposed = _duration(gate.proposed)
    elif spending:
        proposed = _allowance(gate.kind, gate.proposed, words)
    options: list[dict[str, str]] = []
    if gate.extendable:
        options.append(
            {
                "id": LIMIT_CHOICE_EXTEND,
                "label": t(
                    words,
                    "agent_limit_option_extend_label",
                    proposed=proposed,
                ),
                "description": t(
                    words, "agent_limit_option_extend_description"
                ),
            }
        )
    options.extend(
        [
            {
                "id": LIMIT_CHOICE_PARTIAL,
                "label": t(words, "agent_limit_option_partial_label"),
                "description": t(
                    words, "agent_limit_option_partial_description"
                ),
            },
            {
                "id": LIMIT_CHOICE_CANCEL,
                "label": t(words, "agent_limit_option_cancel_label"),
                "description": t(
                    words, "agent_limit_option_cancel_description"
                ),
            },
        ]
    )
    if timed:
        question = t(words, "agent_limit_time_question", current=_duration(gate.current))
    elif spending and not gate.extendable:
        question = t(
            words, "agent_limit_spending_fixed",
            current=_allowance(gate.kind, gate.current, words), ceiling=_allowance(gate.kind, gate.ceiling, words),
        )
    elif spending:
        question = t(
            words, "agent_limit_spending_question",
            current=_allowance(gate.kind, gate.current, words), proposed=proposed,
        )
    else:
        noun = t(words, f"agent_limit_noun_{gate.kind}")
        ceiling_text = (
            t(
                words,
                "agent_limit_ceiling_extendable",
                proposed=gate.proposed,
                ceiling=gate.ceiling,
            )
            if gate.extendable
            else t(words, "agent_limit_ceiling_fixed")
        )
        reached_text = t(
            words,
            "agent_limit_reached_tool_calls"
            if gate.kind == "tool_calls"
            else "agent_limit_reached_count",
            used=gate.used,
            noun=noun,
            current=gate.current,
        )
        question = f"{reached_text}{ceiling_text}" + t(words, "agent_limit_question_suffix")
    record = ClarificationRecord(
        clarification_id=clarification_id,
        run_id=run_id,
        question=question,
        options=tuple(options),
        default_assumption="" if timed or spending else t(words, "agent_limit_default_assumption"),
    )
    return await control.create_clarification(record), True


def parse_limit_gate(record: ClarificationRecord) -> AgentLimitGate | None:
    """Parse server-authored coordinates from a clarification id."""

    match = _LIMIT_ID.fullmatch(record.clarification_id)
    if match is None:
        return None
    kind = match.group("kind")
    used = int(match.group("used"))
    current = int(match.group("current"))
    proposed = int(match.group("proposed"))
    ceiling = int(match.group("ceiling"))
    if used < 0 or current < 1 or proposed < current or ceiling < proposed:
        return None
    return AgentLimitGate(
        kind=kind,  # type: ignore[arg-type]
        current=current,
        proposed=proposed,
        ceiling=ceiling,
        used=used,
    )


def recorded_limit_choice(record: ClarificationRecord) -> LimitChoice | None:
    """Return the validated choice of one answered limit clarification."""

    if record.status != "answered" or parse_limit_gate(record) is None:
        return None
    return limit_choice(record.option_id or record.answer)


def limit_choice(value: str) -> LimitChoice | None:
    """Match only an explicit option or its unambiguous text."""
    raw = value.strip().casefold()
    aliases = {
        LIMIT_CHOICE_EXTEND: LIMIT_CHOICE_EXTEND,
        "erweitern": LIMIT_CHOICE_EXTEND,
        "weitermachen": LIMIT_CHOICE_EXTEND,
        "continue": LIMIT_CHOICE_EXTEND,
        LIMIT_CHOICE_PARTIAL: LIMIT_CHOICE_PARTIAL,
        "teilstand übernehmen": LIMIT_CHOICE_PARTIAL,
        "teilstand uebernehmen": LIMIT_CHOICE_PARTIAL,
        "take the partial result": LIMIT_CHOICE_PARTIAL,
        LIMIT_CHOICE_CANCEL: LIMIT_CHOICE_CANCEL,
        "lauf abbrechen": LIMIT_CHOICE_CANCEL,
        "abbrechen": LIMIT_CHOICE_CANCEL,
        "cancel the run": LIMIT_CHOICE_CANCEL,
        "cancel": LIMIT_CHOICE_CANCEL,
    }
    return aliases.get(raw)  # type: ignore[return-value]


async def effective_extended_limit(
    control: AgentControlStore,
    *,
    run_id: str,
    kind: LimitKind,
    base: int,
    ceiling: int,
) -> int:
    """Fold answered extension rows into one bounded effective limit."""

    effective = max(1, int(base))
    hard_ceiling = max(effective, int(ceiling))
    records = await control.list_clarifications(run_id)
    for record in reversed(records):
        gate = parse_limit_gate(record)
        if gate is None or gate.kind != kind:
            continue
        if recorded_limit_choice(record) != LIMIT_CHOICE_EXTEND:
            continue
        effective = max(
            effective,
            min(hard_ceiling, gate.ceiling, gate.proposed),
        )
    return effective


async def latest_terminal_limit_choice(
    control: AgentControlStore,
    *,
    run_id: str,
) -> tuple[AgentLimitGate, LimitChoice, ClarificationRecord] | None:
    """Return the newest explicit partial/cancel choice, if any."""

    for record in await control.list_clarifications(run_id):
        gate = parse_limit_gate(record)
        choice = recorded_limit_choice(record)
        if gate is not None and choice in {
            LIMIT_CHOICE_PARTIAL,
            LIMIT_CHOICE_CANCEL,
        }:
            return gate, choice, record
    return None


async def effective_tool_grants(
    control: AgentControlStore,
    *,
    run_id: str,
    decided_by: "uuid.UUID | None",
    always_gated: Collection[str],
    read_only: Collection[str] = (),
) -> frozenset[str]:
    """Fold approved run-wide tool grants into one per-segment set.

    A run-wide grant counts only in the segments of the person who gave it:
    the decision row names who decided, and only the rows *decided_by* the
    segment's actor count (in the modes without user accounts, the rows
    without a decider). A grant one editor gave never opens a gate for the
    owner, and the owner's never for another editor.

    Mirrors :func:`effective_extended_limit`: the decided approval row is
    the durable decision record, folded fresh at every segment start. A
    grant is exactly an ``approve`` on a ``kind="tool"`` gate whose
    ``decision_payload`` carries ``approval_scope == "run"``; the granted
    names are the action tools of that gate. The tools gated in every mode
    (*always_gated*, as the catalog declares them) are excluded by
    construction — the service refuses to store such a grant, and this fold
    refuses to honor one that slipped in anyway.

    Reading changes nothing: a grant of one of the *read_only* tools (as
    the catalog declares them) holds for every one of them, so a person
    who frees one search or read for the run frees the run's searching and
    reading. A tool that writes keeps its own grant.
    """
    granted: set[str] = set()
    records = await control.list_approvals(run_id)
    for record in records:
        if record.kind != "tool" or record.decision != "approve":
            continue
        if dict(record.decision_payload).get("approval_scope") != "run":
            continue
        if record.decided_by_user_id != decided_by:
            continue
        for action in record.payload.get("actions") or []:
            name = str(action.get("tool") or "")
            if name and name not in always_gated:
                granted.add(name)
    reading = frozenset(read_only).difference(always_gated)
    if granted & reading:
        granted |= reading
    return frozenset(granted)
