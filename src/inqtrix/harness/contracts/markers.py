"""The markers a tool result or a note of the server carries for the kernel to read back when it replays a
transcript.

An operation, a turn hook or the binding of an operation's tool writes them; the kernel finds them again on
resume, in compaction, in the review and in the stream of its segment. One definition here, so writer and
readers cannot drift apart: the readers of a tool result stand here too, for the product and the runtime alike.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from inqtrix.harness.contracts.errors import SOURCE_TOOL_FAILURE_PREFIXES

FOLLOWUP_FLAG = "inqtrix_followup"
"""The server-assigned input id on a bound run's opening message."""

USER_INPUT_FLAG = "inqtrix_user_input"
"""The server-assigned input id of a user hint, never a tool result or a clarification."""

SKILL_LOADED_MARKER = "[skill_loaded:{skill_id}@{revision}]"
"""Machine-readable first line of a successful ``load_skill`` result.

The kernel reads it back on resume to apply the skill's tool list again, at the revision it was loaded in.
"""

SKILL_LOADED_PREFIX = SKILL_LOADED_MARKER.split("{", 1)[0]
"""The marker's fixed start, which a reader matches."""

SKILL_INPUTS_RESOLVED_MARKER = "[skill_inputs_resolved]"
"""The line before a skill block whose inputs are resolved; human-readable, never a trust anchor."""

SKILL_INPUTS_RESOLVED_FLAG = "inqtrix_skill_inputs_resolved"
"""The flag of the note that carries the block of the skills a run was started with: the trust anchor.

Only the server sets a message flag; a user's words reach the transcript as content alone. So the marker
text in a user's message can neither stop the inputs from being asked nor pass a block to the review as
the server's.
"""

CALL_END_FLAG = "inqtrix_call_end"
"""The flag of a tool result that keeps how its call ended (:func:`call_end_record`): the binding of an
operation's tool sets it, and so does the approval middleware where it answers a call nobody was asked about;
the stream reads it for the call's finished event (:func:`recorded_call_end`). A tool result reaches the model
as its text, so the provider never reads it."""


def call_end_record(
    outcome: str,
    *,
    operation_id: str | None = None,
    facts: Mapping[str, int] | None = None,
    warnings: Sequence[str] = (),
) -> dict[str, Any]:
    """How a call ended, in plain values a checkpoint keeps: its outcome, the operation it reached, and the facts
    and the warning codes of its result."""
    return {
        "outcome": str(outcome),
        "operation_id": operation_id,
        "facts": {str(fact): int(count) for fact, count in (facts or {}).items()},
        "warnings": [str(code) for code in warnings],
    }


def recorded_call_end(message: Any) -> Mapping[str, Any] | None:
    """How the call of the tool result *message* ended, as its producer recorded it; ``None`` where none did."""
    record = (getattr(message, "additional_kwargs", None) or {}).get(CALL_END_FLAG)
    return record if isinstance(record, Mapping) else None


def tool_message_text(message: Any) -> str:
    """The text of a tool result: a str content, or the text blocks of a list."""
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            block if isinstance(block, str)
            else str(block.get("text") or "")
            if isinstance(block, dict) and block.get("type") == "text"
            else ""
            for block in content
        )
    return str(content or "")


def loaded_skill_result(message: Any, loaders: frozenset[str]) -> bool:
    """Whether *message* is the result of a call that loaded a skill.

    Trust is anchored on the producing tool, never on the content alone: other
    tools relay provider-controlled text verbatim, so a marker-shaped result
    from them must never count. *loaders* are the tools the catalog declares
    with ``TrustedArtifact.SKILL_ACTIVATION``. A refused load (unknown skill,
    one only the user may attach, one that needs approval gates) carries no
    marker and is no loaded skill either.
    """
    return (
        getattr(message, "type", "") == "tool"
        and getattr(message, "name", "") in loaders
        and tool_message_text(message).startswith(SKILL_LOADED_PREFIX)
    )


def failed_tool_message(message: Any) -> bool:
    """Whether a tool result is a failure under the one contract.

    An error-status ToolMessage (a rejected or raising call) or a result
    whose text starts with one of
    :data:`~inqtrix.harness.contracts.errors.SOURCE_TOOL_FAILURE_PREFIXES`.
    Only the start counts: a successful result may quote such words.
    """
    if str(getattr(message, "status", "") or "") == "error":
        return True
    return tool_message_text(message).startswith(SOURCE_TOOL_FAILURE_PREFIXES)
