"""Place claimed user hints immediately before the model and verify their saved delivery."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage

from inqtrix.harness.contracts.errors import CheckpointInputUnsafe, CheckpointTypeBlocked
from inqtrix.harness.contracts.markers import FOLLOWUP_FLAG, USER_INPUT_FLAG
from inqtrix.harness.contracts.ports import INPUT_MESSAGE_PREFIX, AgentInput, InputInboxPort


def _documents(row: AgentInput) -> str:
    return "".join(
        f"Attached canvas document: {source.artifact_id} (revision {source.revision}).\n"
        for source in row.source_refs
    )


def bind_assignment(messages: list[Any], order: AgentInput) -> None:
    """Attach the durable identity to the one opening prompt, keeping it an assignment."""
    if len(messages) != 1 or not isinstance(messages[0], dict) or messages[0].get("role") != "user":
        raise CheckpointInputUnsafe()
    messages[0] = HumanMessage(
        id=order.message_id, content=_documents(order) + messages[0]["content"],
        additional_kwargs={FOLLOWUP_FLAG: order.input_id},
    )


def input_message(row: AgentInput) -> HumanMessage:
    """Preserve the user's entire instruction. References point to existing session documents."""
    return HumanMessage(
        id=row.message_id, content=f"{_documents(row)}Additional instructions from the user:\n{row.text}",
        additional_kwargs={USER_INPUT_FLAG: row.input_id},
    )


def is_hint(message: Any) -> bool:
    """Only the inbox node assigns the private origin and matching stable identity."""
    if not isinstance(message, HumanMessage):
        return False
    source = message.additional_kwargs.get(USER_INPUT_FLAG)
    return bool(source and message.id == INPUT_MESSAGE_PREFIX + str(source))


def delivery_ids(messages: Sequence[Any], claimed: Sequence[AgentInput]) -> frozenset[str]:
    """Refuse an unrelated message that happens to carry one of the claimed ids."""
    expected = {row.message_id: row for row in claimed}
    found: set[str] = set()
    for index, message in enumerate(messages):
        key = getattr(message, "id", None)
        if key in expected:
            row = expected[key]
            if row.delivery == "next_turn":
                if (index != 0 or not isinstance(message, HumanMessage)
                        or message.additional_kwargs.get(FOLLOWUP_FLAG) != row.input_id):
                    raise CheckpointInputUnsafe()
            elif not is_hint(message) or message.content != input_message(row).content:
                raise CheckpointInputUnsafe()
            found.add(key)
    return frozenset(found)


async def reconcile_inputs(
    graph: Any, saver: Any, config: Mapping[str, Any], head: Any, inbox: InputInboxPort,
    *, blocked: Sequence[Any],
) -> None:
    """Only the fixed checkpoint is evidence. The live head also projects unfinished work."""
    claims = inbox.claimed
    if not claims:
        return
    checkpoint_id = head.checkpoint_id
    if not checkpoint_id:
        raise CheckpointInputUnsafe()
    fixed_config = {"configurable": {**config["configurable"], "checkpoint_id": checkpoint_id}}
    fixed = await graph.aget_state(fixed_config)
    if fixed.metadata is None or fixed.config["configurable"].get("checkpoint_id") != checkpoint_id:
        raise CheckpointInputUnsafe()
    saved = delivery_ids(fixed.values.get("messages", ()), claims)
    current = delivery_ids(head.values.get("messages", ()), claims)
    if not saved <= current:
        raise CheckpointInputUnsafe()
    if saved:
        # Even the explicit snapshot applies thread-wide pending writes. A
        # claimed id in such a write cannot prove that the node committed it.
        record = await saver.aget_tuple(fixed_config)
        if record is None or record.checkpoint["id"] != checkpoint_id:
            raise CheckpointInputUnsafe()
        for _, channel, update in record.pending_writes or ():
            if channel == "messages":
                writes = update if isinstance(update, list) else [update]
                if any(
                    (m.get("id") if isinstance(m, dict) else getattr(m, "id", None)) in saved for m in writes
                ):
                    raise CheckpointInputUnsafe()
    if blocked:
        raise CheckpointTypeBlocked()
    await inbox.reconcile(saved, current)


class KernelInputInboxMiddleware(AgentMiddleware):
    """The last preparation step of a conversation. Role graphs have no inbox."""

    name = "KernelInputInboxMiddleware"

    async def abefore_model(self, state: dict[str, Any], runtime: Any) -> dict[str, Any] | None:
        inbox = runtime.context.inbox
        if inbox is None:
            return None
        rows = await inbox.claim_next_step()
        return {"messages": [input_message(row) for row in rows]} if rows else None
