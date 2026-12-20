"""Kernel interrupt translation.

Two interrupt ORIGINS, one outer machinery (park -> control rows ->
decide/answer -> wake -> resume-from-rows):

* **A — the ``ask_user`` tool** raises ``interrupt()`` itself after an
  idempotent clarification create. Its payload is our own
  ``{"kind": "clarification", "id": ...}`` and the resume value is
  delivered as the tool-internal ``interrupt()`` return.
* **B — the LangChain HITL middleware** (``interrupt_on`` policy gates)
  raises payloads shaped ``{"action_requests": [...], "review_configs":
  [...]}`` and resumes through ``{"decisions": [...]}`` (shape frozen by
  the harness contract tests).

:func:`translate_kernel_interrupt` is the ONE discriminator between the
two — the algorithm never pattern-matches payloads inline. The runtime hands
each interrupt to the product as a parked interrupt (:func:`parked_interrupt`)
and resumes a parked thread with the product's answer
(:func:`resume_command`).
"""

from __future__ import annotations

from typing import Any

from inqtrix.harness.contracts.ports import CLARIFICATION_INTERRUPT, TOOL_APPROVAL_INTERRUPT, ApprovalRecord
from inqtrix.harness.contracts.segments import ParkedInterrupt
from inqtrix.harness.contracts.workflows import CHILDREN_INTERRUPT


def translate_kernel_interrupt(payload: Any) -> tuple[str, dict[str, Any]]:
    """Classify one raw interrupt payload into (origin, payload).

    Returns ``(CLARIFICATION_INTERRUPT, {"id": ...})`` for origin A and
    ``(TOOL_APPROVAL_INTERRUPT, <full payload>)`` for origin B.

    Raises:
        ValueError: The payload matches neither origin — a LangChain
            upgrade changed the HITL shape (the loud upgrade tripwire;
            resuming blind would corrupt the run).
    """
    if isinstance(payload, dict):
        if payload.get("kind") == CLARIFICATION_INTERRUPT and payload.get(
            "id"
        ):
            return CLARIFICATION_INTERRUPT, {"id": str(payload["id"])}
        if payload.get("kind") == CHILDREN_INTERRUPT:
            return CHILDREN_INTERRUPT, {}
        actions = payload.get("action_requests")
        # Non-empty required: an actionless HITL payload has nothing to
        # approve — routing it would park a run no decision can wake.
        if isinstance(actions, list) and actions:
            return TOOL_APPROVAL_INTERRUPT, dict(payload)
    raise ValueError(
        f'Unknown kernel interrupt payload: {type(payload).__name__} {str(payload)[:200]!r}'
    )


def shown_gate(messages: Any, action_requests: Any) -> tuple[frozenset[str], frozenset[str]]:
    """The calls of the parked turn and those its card showed, as tool-call ids.

    The card lists its actions in the order of the turn's calls, so each action is the next
    call with its name and arguments.

    Raises:
        RuntimeError: The parked turn does not hold the calls the card showed; resuming
            would decide calls nobody saw.
    """
    calls = next(
        (list(getattr(message, "tool_calls", None) or []) for message in reversed(list(messages or []))
         if getattr(message, "type", "") == "ai"),
        [],
    )
    shown = list(action_requests or [])
    gated: set[str] = set()
    for call in calls:
        index = len(gated)
        if index < len(shown) and shown[index].get("name") == call.get("name") and shown[index].get("args") == call.get("args"):
            gated.add(str(call.get("id")))
    if len(gated) != len(shown):
        raise RuntimeError("The parked turn does not hold the calls its approval card showed; the run cannot resume.")
    return frozenset(str(call.get("id")) for call in calls), frozenset(gated)


def hitl_decisions(
    approval: ApprovalRecord, *, action_count: int
) -> list[dict[str, Any]]:
    """Map one decided approval row onto HITL resume decisions.

    Approve/reject fan out over ALL actions of the gate (one row
    approves the whole batch); an edit is validated to exactly one
    action by the service, so its mapping is single-action by
    construction.
    """
    if approval.decision == "approve":
        return [{"type": "approve"} for _ in range(action_count)]
    if approval.decision == "reject":
        decision: dict[str, Any] = {"type": "reject"}
        if approval.note:
            decision["message"] = approval.note
        return [dict(decision) for _ in range(action_count)]
    if approval.decision == "edit":
        edited = (approval.decision_payload.get("actions") or [{}])[0]
        return [
            {
                "type": "edit",
                "edited_action": {
                    "name": str(edited.get("tool", "")),
                    "args": dict(edited.get("args") or {}),
                },
            }
        ]
    raise RuntimeError(
        f'Unknown tool decision {approval.decision!r} for approval {approval.approval_id}.'
    )


def parked_interrupt(interrupt_id: str, value: Any, messages: Any = None) -> ParkedInterrupt:
    """One interrupt of the framework as the product reads it (see :class:`ParkedInterrupt`).

    Its kind and payload are translated at first use; read from its thread's checkpoint with the
    thread's *messages*, a tool approval also gives the calls its card showed (:func:`shown_gate`).
    """
    def shown(payload: Any) -> tuple[frozenset[str], frozenset[str]]:
        return shown_gate(messages, payload.get("action_requests"))

    return ParkedInterrupt(
        interrupt_id, value, read=translate_kernel_interrupt, read_shown=None if messages is None else shown
    )


def resume_command(parked: ParkedInterrupt, answer: Any) -> Any:
    """The graph input that resumes a thread parked at *parked* with the product's *answer*.

    A tool approval's answer is its decided approval row, which the approval middleware reads as one
    decision per action of the card (:func:`hitl_decisions`); any other answer is the value the
    interrupted call resumes with.
    """
    from langgraph.types import Command

    if parked.kind == TOOL_APPROVAL_INTERRUPT:
        return Command(
            resume={"decisions": hitl_decisions(answer, action_count=len(parked.payload["action_requests"]))}
        )
    return Command(resume=answer)
