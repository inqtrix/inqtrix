"""Reserve the final answer and reject overflowing tool batches before dispatch."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Mapping
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from inqtrix.harness.contracts.budget import BudgetPurpose, bind_budget_purpose, current_budget_report
from inqtrix.harness.contracts.errors import BudgetExhausted
from inqtrix.harness.contracts.events import TOOL_LIMIT_REACHED_EVENT
from inqtrix.harness.runtime.transcript import requested_call_names, requested_tool_calls

log = logging.getLogger(__name__)


def over_limit_calls(messages: list[Any], caps: Mapping[str, int]) -> dict[str, int]:
    """The same excess requests for the approval card and the tool node, even after resume."""
    if not caps:
        return {}
    ai = [m for m in messages if isinstance(m, AIMessage)]
    if not ai:
        return {}
    counts = Counter(requested_call_names(ai[:-1]))
    blocked = {}
    for call in ai[-1].tool_calls:
        name = call["name"]
        if name in caps:
            counts[name] += 1
            if counts[name] > caps[name]:
                blocked[call["id"]] = caps[name]
    return blocked


class KernelToolBudgetExceeded(RuntimeError):
    """The model requested a tool-call batch beyond the run limit."""

    def __init__(self, *, attempted: int, limit: int, batch_size: int) -> None:
        self.attempted = attempted
        self.limit = limit
        self.batch_size = batch_size
        super().__init__(
            f'Kernel tool budget exceeded: {attempted} requested, maximum {limit}.'
        )


class KernelToolBudgetMiddleware(AgentMiddleware):
    """Reject an overflowing model batch before any tool is dispatched.

    Counts are derived from checkpointed AI messages rather than mutable
    process state.  Re-entry and park/resume therefore produce the same total
    without double-counting, including multiple calls in one assistant turn.

    The run-wide call limit is the segment's (``runtime.context.limits``), read at every
    batch: one compiled graph serves every limit, a raised one included. The entire model
    batch is rejected when its cumulative total exceeds the limit.

    Args:
        uncounted_tools: Call names that execute nothing and therefore spend
            no budget (a role's typed result).
    """

    name = "KernelToolBudgetMiddleware"
    """The name of its node, which checkpoints and the workflow contract carry."""

    def __init__(self, *, uncounted_tools: frozenset[str] = frozenset()) -> None:
        self.uncounted_tools = frozenset(uncounted_tools)

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        """Turn a refused exploration request into an answer within the remaining allowance."""
        report = current_budget_report()
        if report is not None:
            notice = report.take_notice()
            if notice:
                request = request.override(messages=[*request.messages, HumanMessage(content=notice)])
        try:
            return await handler(request)
        except BudgetExhausted as exc:
            if not exc.soft or request.runtime.context.route.purpose != "agent_kernel":
                raise
            instruction = HumanMessage(content=(
                "Exploration has ended. Answer the user's request now without calling tools. "
                "Use the evidence already gathered, preserve its citations, and state any remaining gaps."
            ))
            final = request.override(tool_choice="none", messages=[*request.messages, instruction])
            with bind_budget_purpose(BudgetPurpose.ANSWER):
                response = await handler(final)
            # Some providers can only be asked in prose to avoid tools.
            if requested_tool_calls(response.result[-1:]):
                raise
            return response

    async def aafter_model(
        self, state: dict[str, Any], runtime: Any
    ) -> dict[str, Any] | None:
        """Validate the latest model batch at the pre-dispatch boundary."""
        limit = runtime.context.limits.tool_call_limit
        messages = state.get("messages") or []
        ai_messages = [
            message for message in messages if isinstance(message, AIMessage)
        ]
        if not ai_messages:
            return None
        latest_calls = [
            *(ai_messages[-1].tool_calls or []),
            *(ai_messages[-1].invalid_tool_calls or []),
        ]
        attempted = requested_tool_calls(ai_messages, uncounted=self.uncounted_tools)
        report = current_budget_report()
        if report is not None:
            used = attempted if attempted <= limit else max(0, attempted - len(latest_calls))
            report.tools(used, limit)
        if attempted <= limit:
            blocked = over_limit_calls(ai_messages, runtime.context.limits.tool_caps)
            if not blocked:
                return None
            answered = set()
            for message in reversed(messages):
                if message is ai_messages[-1]:
                    break
                if isinstance(message, ToolMessage):
                    answered.add(message.tool_call_id)
            replies = [
                ToolMessage(
                    tool_call_id=call["id"], name=call["name"], status="error",
                    content=(
                        f"Tool blocked: this tier allows at most {blocked[call['id']]} "
                        f"request(s) for {call['name']} per run. Answer from the results you already have."
                    ),
                )
                for call in ai_messages[-1].tool_calls
                if call["id"] in blocked and call["id"] not in answered
            ]
            return {"messages": replies} if replies else None

        payload = {
            "attempted": attempted,
            "limit": limit,
            "batch_size": len(latest_calls),
        }
        log.warning(
            "Kernel tool budget exceeded: attempted=%d limit=%d batch_size=%d; the "
            "entire batch is not executed.",
            attempted,
            limit,
            len(latest_calls),
        )
        await runtime.context.product.aemit(TOOL_LIMIT_REACHED_EVENT, payload)
        raise KernelToolBudgetExceeded(
            attempted=attempted,
            limit=limit,
            batch_size=len(latest_calls),
        )
