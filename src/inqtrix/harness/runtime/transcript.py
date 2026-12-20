"""What a thread's checkpoint holds, read as plain values: requested calls, tool events, steps, its view.

Storing a transcript is the product's (``agents/kernel/transcript_archive.py``); the one
serialization of a message stands in the contracts (``public_message_dump``).
"""

from __future__ import annotations

import hashlib
import json

from typing import Any

from inqtrix.harness.runtime.model_bridge import REJECTED_TOOL_ARGUMENTS_FLAG
from inqtrix.harness.contracts.segments import CheckpointView
from inqtrix.harness.runtime.interrupts import parked_interrupt


def requested_tool_calls(
    messages: Any, *, uncounted: frozenset[str] = frozenset()
) -> int:
    """Count the tool calls the model requested, from checkpointed AI messages.

    THE one count behind the pre-dispatch budget and the segment-start
    rehydration, so the two can never disagree. Rejected argument batches
    count (they spent a model turn on a tool request). A call named in
    *uncounted* does not: a role's typed result rides the tool-call channel
    of the framework but executes nothing, and a role that spent its whole
    budget on reading must still be able to deliver what it found.
    """
    return sum(1 for name in requested_call_names(messages) if name not in uncounted)


def requested_call_names(messages: Any) -> tuple[str, ...]:
    """The names of the tool calls the model requested in *messages*, valid or not, in order."""
    names: list[str] = []
    for message in messages or []:
        if isinstance(message, dict):
            role = message.get("role") or message.get("type")
            calls = [*(message.get("tool_calls") or []), *(message.get("invalid_tool_calls") or [])]
        else:
            role = getattr(message, "type", "")
            calls = [
                *(getattr(message, "tool_calls", None) or []),
                *(getattr(message, "invalid_tool_calls", None) or []),
            ]
        if role in {"ai", "assistant"}:
            names.extend(str(call.get("name") or "") for call in calls)
    return tuple(names)


def tool_call_invocation_id(
    message_id: str,
    call: dict[str, Any],
    ordinal: int,
) -> str:
    """Return the provider id or a deterministic fallback invocation id."""
    explicit = str(call.get("id", "") or "")
    if explicit:
        return explicit
    identity = {
        "args": call.get("args", {}),
        "message_id": message_id,
        "name": str(call.get("name", "") or ""),
        "ordinal": ordinal,
    }
    digest = hashlib.sha1(
        json.dumps(
            identity,
            default=str,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:20]
    return f"call_{digest}"


def checkpointed_steps(snapshot: Any) -> int:
    """Return the cumulative committed LangGraph super-step coordinate."""
    if snapshot is None:
        return 0
    metadata = getattr(snapshot, "metadata", None) or {}
    try:
        # LangGraph starts at -1 before the first committed graph step.
        return max(0, int(metadata.get("step", -1)) + 1)
    except (TypeError, ValueError):
        return 0


def checkpointed_tool_calls(
    snapshot: Any, *, uncounted: frozenset[str] = frozenset()
) -> int:
    """Count all model-requested calls from checkpointed AI messages."""
    if snapshot is None or not snapshot.values:
        return 0
    return requested_tool_calls(
        snapshot.values.get("messages") or [], uncounted=uncounted
    )


def checkpointed_tool_event_ids(
    snapshot: Any,
) -> tuple[dict[str, str], set[str]]:
    """Reconstruct durable logical tool events from checkpointed messages."""
    starts: dict[str, str] = {}
    finishes: set[str] = set()
    if snapshot is None or not snapshot.values:
        return starts, finishes
    for message in snapshot.values.get("messages") or []:
        if isinstance(message, dict):
            role = str(message.get("role") or message.get("type") or "")
            message_id = str(message.get("id", "") or "")
            calls = message.get("tool_calls") or []
            tool_call_id = str(message.get("tool_call_id", "") or "")
        else:
            role = str(getattr(message, "type", "") or "")
            message_id = str(getattr(message, "id", "") or "")
            calls = getattr(message, "tool_calls", None) or []
            tool_call_id = str(
                getattr(message, "tool_call_id", "") or ""
            )
        if role in {"ai", "assistant"}:
            for index, call in enumerate(calls):
                if isinstance(call, dict):
                    starts[
                        tool_call_invocation_id(message_id, call, index)
                    ] = str(call.get("name", "") or "")
        elif role == "tool":
            additional = (
                message.get("additional_kwargs", {})
                if isinstance(message, dict)
                else getattr(message, "additional_kwargs", {})
            )
            if additional.get(REJECTED_TOOL_ARGUMENTS_FLAG):
                continue
            finishes.add(tool_call_id or message_id)
    finishes.discard("")
    return starts, finishes


def checkpoint_view(snapshot: Any) -> CheckpointView:
    """The plain view of a framework snapshot of a thread (see :class:`CheckpointView`)."""
    configurable = (getattr(snapshot, "config", None) or {}).get("configurable") or {}
    values = getattr(snapshot, "values", None) or {}
    return CheckpointView(
        requested_calls=requested_call_names(values.get("messages") or []),
        values=values,
        step=checkpointed_steps(snapshot),
        pending=tuple(getattr(snapshot, "next", None) or ()),
        interrupts=tuple(
            parked_interrupt(str(interrupt.id), interrupt.value, values.get("messages"))
            for task in getattr(snapshot, "tasks", None) or ()
            for interrupt in getattr(task, "interrupts", None) or ()
        ),
        checkpoint_id=str(configurable.get("checkpoint_id") or ""),
    )
