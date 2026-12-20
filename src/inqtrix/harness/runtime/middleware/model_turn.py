"""The model boundary of a kernel turn: its progress scope, including the calls that prepare its view.

A turn binds the run's progress scope ``("run", "model_turn")`` for as long as it runs, where the
segment has a progress publisher: its liveness counts the provider attempts of the turn and the retries
they announced, and its stage says whether the turn thinks, compacts the history first or writes a
document (set by the model's bridge, which sees the call begin). No stored row marks a turn; the run's
next stored row of its own ends it in a viewer's eyes.
"""

from __future__ import annotations

import contextlib
from typing import Any

from langchain.agents.middleware import AgentMiddleware

from inqtrix.harness.runtime.middleware.input_inbox import delivery_ids


MODEL_TURN_SCOPE_ID = "model_turn"
"""The id of the run's progress scope that every model turn of the run binds again."""

THINKING_STAGE = "thinking"
"""The stage of a model turn while the model works on its view."""

COMPACTING_STAGE = "compacting"
"""The stage of a model turn while a compaction condenses the history before the model's call."""

WRITING_DOCUMENT_STAGE = "writing_document"
"""The stage of a model turn from the first part of a call that writes a document: the model writes the document
as the call's arguments, which no reader sees while they are written."""


class KernelModelTurnMiddleware(AgentMiddleware):
    """Make the model boundary visible through the run's progress scope of the turn.

    The kernel's longest silent stretches are model turns (deep reasoning
    can run minutes without any event). ``awrap_model_call`` runs INSIDE
    the model node — it adds no graph node, so the pinned superstep price
    (``test_supersteps_per_tool_turn_is_pinned``) stays untouched; a
    ``before_model``/``after_model`` hook would each cost a superstep.
    """

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        # Synchronous durability puts this node after the inbox checkpoint,
        # before any compaction or provider call.
        inbox = request.runtime.context.inbox
        if inbox is not None and inbox.claimed:
            await inbox.mark_consumed(delivery_ids(request.state["messages"], inbox.claimed))
        progress = request.runtime.context.execution.progress
        scope = progress.bind("run", MODEL_TURN_SCOPE_ID) if progress is not None else contextlib.nullcontext()
        # The turn's progress scope: the provider attempts of the turn are its liveness.
        with scope as turn:
            if turn is not None:
                turn.update(stage=THINKING_STAGE)
            return await self._turn(request, handler)

    async def _turn(self, request: Any, handler: Any) -> Any:
        from inqtrix.harness.runtime.model_bridge import THREAD_CALL_IDS, used_call_ids

        # The bridge sees the model's view, which a compaction narrows; the
        # tool-call ids it must not repeat are those of the whole thread.
        request = request.override(
            model_settings={
                **(request.model_settings or {}),
                THREAD_CALL_IDS: frozenset(used_call_ids(request.state.get("messages") or [])),
            }
        )
        return await handler(request)
