"""One trace observation per tool call the graph's tool node executes, ended as the call's result says."""

from __future__ import annotations

import asyncio
from typing import Any

from langchain.agents.middleware import AgentMiddleware



def _executed_tool_message(result: Any, call_id: Any) -> Any:
    """The ToolMessage answering *call_id* in a tool node result, or ``None``.

    The tool node returns a ToolMessage, a Command whose mapping update
    carries the messages (dict entries stay unconverted there) or a list of
    either. Any other shape is unreadable, which the caller reports.
    """
    from collections.abc import Mapping

    from langchain_core.messages import ToolMessage, convert_to_messages
    from langgraph.types import Command

    if isinstance(result, ToolMessage):
        return result if result.tool_call_id == call_id else None
    if isinstance(result, Command):
        update = result.update
        if not isinstance(update, Mapping):
            return None
        entries = update.get("messages")
        if not isinstance(entries, (list, tuple)):
            return None
        for message in convert_to_messages(entries):
            if isinstance(message, ToolMessage) and message.tool_call_id == call_id:
                return message
        return None
    if isinstance(result, list):
        for item in result:
            message = _executed_tool_message(item, call_id)
            if message is not None:
                return message
    return None


def _observe_result(span: Any, result: Any, call_id: Any) -> None:
    """Tell the observation how an executed call ended, as its result says."""
    from inqtrix.harness.contracts.errors import SOURCE_TOOL_FAILURE_PREFIXES

    message = _executed_tool_message(result, call_id)
    if message is None:
        span.unreadable()
        return
    # ``text`` reads a str content and the text blocks of a block list alike.
    text = message.text
    prefix = next(
        (item for item in SOURCE_TOOL_FAILURE_PREFIXES if text.startswith(item)),
        None,
    )
    if prefix is not None:
        span.failed(prefix, message.content)
    elif message.status == "error":
        span.failed(None, message.content)
    else:
        span.completed(message.content)


class KernelToolSpanMiddleware(AgentMiddleware):
    """One trace observation per tool call the kernel's tool node executes.

    The segment's recorder (``spans`` of its context) writes the observation; this middleware
    says how each call ended. It is the first kernel middleware and so wraps every layer that
    can change a result; HITL edits happen before dispatch, so it observes the executed call.
    Only ``awrap_tool_call`` is overridden: a ``before_*``/``after_*`` hook would add a graph
    node and re-price the pinned supersteps.

    The observation never changes the call: the result object and any exception leave
    unchanged, and a result it cannot read is reported as unreadable instead of failing the
    call. A visible failure is a result whose text starts with one of
    :data:`~inqtrix.harness.contracts.errors.SOURCE_TOOL_FAILURE_PREFIXES` or whose message has
    an error status; an interrupt parks the call (the resumed execution is a second
    observation with the same call id), a stop cancels it, the token budget ends it, and any
    other exception is an error.
    """

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        from langgraph.errors import GraphBubbleUp, GraphInterrupt

        from inqtrix.harness.contracts.errors import AgentCancelled, BudgetExhausted

        call = request.tool_call
        with request.runtime.context.spans.tool_call(call, registered=request.tool is not None) as span:
            if span is None:
                return await handler(request)
            try:
                result = await handler(request)
            except GraphInterrupt:
                span.parked()
                raise
            except GraphBubbleUp as exc:
                span.passed(type(exc).__name__)
                raise
            except BudgetExhausted:
                span.budget_exceeded()
                raise
            except (asyncio.CancelledError, AgentCancelled):
                span.cancelled()
                raise
            except Exception as exc:
                span.error(exc)
                raise
            try:
                _observe_result(span, result, call.get("id"))
            except Exception:  # noqa: BLE001 — reading a result for the trace never breaks the call
                span.unreadable()
            return result
