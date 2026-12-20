"""The kernel's side of the approval gates: the table of a mode, the predicate each call is asked,
and the middleware that answers the calls a resumed turn holds back.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain_core.messages import AIMessage

from inqtrix.harness import PluginRegistry, interrupt_config, requires_gate, tool_of, tool_rules
from inqtrix.harness.contracts.errors import ErrorCode
from inqtrix.harness.contracts.markers import CALL_END_FLAG, call_end_record
from inqtrix.harness.contracts.operations import ApprovalRule, ToolCallView
from inqtrix.harness.runtime.middleware.child_batch import held_calls, last_turn_child_calls
from inqtrix.harness.runtime.middleware.tool_budget import over_limit_calls

log = logging.getLogger(__name__)


NOT_ASKED_TEXT = (
    "This call needs an approval of its own: the decision that resumed the run did not ask about it. "
    "Call the tool again if you still need it."
)
"""What the model reads for a call of a resumed turn that nobody was asked about."""


KNOWLEDGE_SEARCH = "knowledge.search"
"""The operation whose grant for the run a batch over the knowledge boundary reads as consent."""


def call_view(
    tool_name: str, request: Any, catalog: PluginRegistry | None, *, caps: Mapping[str, int] | None = None,
) -> ToolCallView:
    """The call the approval middleware asks about, as a rule reads it.

    The name is the table entry's: the middleware asks the entry of the tool the model called.
    Whether the call runs is read from the last model turn of the state the middleware hands
    over, as the batch guard reads it: one authority per call.
    """
    call = getattr(request, "tool_call", None) or {}
    args = call.get("args")
    state = getattr(request, "state", None) or {}
    last_ai, _child_calls = last_turn_child_calls(state.get("messages") or [], catalog)
    held, _kept = held_calls(last_ai, catalog)
    excluded = {str(item.get("id")) for item in held}
    if caps and tool_name in caps:
        excluded.update(over_limit_calls(state.get("messages") or [], caps))
    return ToolCallView(
        name=tool_name,
        args=args if isinstance(args, Mapping) else {},
        runs=str(call.get("id")) not in excluded,
    )


def _asks(
    tool_name: str, rule: ApprovalRule, autonomy: str, knowledge_search_tool: str, catalog: PluginRegistry | None
) -> Any:
    """The predicate the approval middleware asks for the calls of one tool.

    The state is per segment and must not enter the compiled table (the graph cache keys on the
    mode): the product folds it when the predicate is asked, from the segment's context.
    """

    def _when(request: Any) -> bool:
        state = request.runtime.context.product.gate_state(knowledge_search_tool)
        view = call_view(tool_name, request, catalog, caps=request.runtime.context.limits.tool_caps)
        return requires_gate(rule, view, state, autonomy)

    return _when


APPROVAL_NOT_ASKED = (
    "A call of the parked turn needs an approval its card did not ask for; "
    "the run cannot resume on this decision."
)
"""Why a resume fails when the rule gates a call of the parked turn that its card did not show, and
the segment cannot hold that call back (it has no place for calls nobody was asked about)."""


def _as_shown(when: Any) -> Any:
    """Gate predicate wrapper: the decision of a resumed turn meets the calls its card showed.

    The approval middleware asks the rule again when a parked turn resumes and expects one
    decision per call it then gates, in the order of the calls. The rule can answer
    differently by then: the resuming segment folds its own actor's run-wide grants. Asked
    again, a rejected call ran when the new fold freed it, and a decision met another call
    when the fold gated a different one.

    A call the card showed stays gated, whatever the rule says by now. A call of that turn
    the card did not show stays free while the rule frees it. Where the rule gates it by now,
    nobody was asked about it and the card holds no decision for it: the middleware does not
    count it, the segment holds it back (``KernelDeps.not_asked``), and the call is answered
    without running in the same update as the decision
    (:class:`~inqtrix.harness.runtime.middleware.approval.KernelApprovalMiddleware`), so the model calls
    the tool again and that call asks. Every other call is judged by *when*, or always gated
    without one.
    """

    def _rule(request: Any) -> bool:
        return True if when is None else bool(when(request))

    def _when(request: Any) -> bool:
        product = request.runtime.context.product
        shown = product.shown_gate
        # Ids in the form :func:`~inqtrix.harness.runtime.interrupts.shown_gate` keeps them.
        call_id = str((getattr(request, "tool_call", None) or {}).get("id"))
        if shown is None or call_id not in shown[0]:
            return _rule(request)
        if call_id in shown[1]:
            return True
        if _rule(request):
            held_back = product.not_asked
            if held_back is None:
                raise RuntimeError(APPROVAL_NOT_ASKED)
            held_back.add(call_id)
        return False

    return _when


def decided_as_shown(config: dict[str, Any] | None) -> dict[str, Any] | None:
    """The gate table as the graph asks it: each entry's predicate behind :func:`_as_shown`.

    :func:`interrupt_config_for` stays the published table of one mode; this is the form the
    approval middleware receives.
    """
    if config is None:
        return None
    return {name: {**entry, "when": _as_shown(entry.get("when"))} for name, entry in config.items()}


def interrupt_config_for(autonomy: str, catalog: PluginRegistry | None) -> dict[str, Any] | None:
    """The approval middleware's table of the mode *autonomy*: :func:`inqtrix.harness.interrupt_config` with the kernel's condition on every entry.

    Every entry carries the predicate: a call the turn's batch guard holds asks nothing, in every
    mode, and the rule decides the others. ``None`` without a catalog; with one, a mode in which
    no tool gates has an empty table, so the graph keeps its approval node and its shape.

    Raises:
        ValueError: *autonomy* is no mode.
    """
    table = interrupt_config(autonomy, catalog)
    if table is None:
        return None if catalog is None else {}
    rules = tool_rules(catalog)
    knowledge_search_tool = tool_of(catalog, KNOWLEDGE_SEARCH)
    return {
        tool_name: {**entry, "when": _asks(tool_name, rules[tool_name], autonomy, knowledge_search_tool, catalog)}
        for tool_name, entry in table.items()
    }


class KernelApprovalMiddleware(HumanInTheLoopMiddleware):
    """The approval middleware that answers, in its own update, the calls a resumed turn holds back.

    When a decision resumes a parked turn, the gate predicate holds back a call of that turn
    that the card did not show and that the rule gates by now
    (:func:`decided_as_shown`, ``KernelDeps.not_asked``). The
    segment knows that call; a later segment does not. So the answer to it goes into the same
    state update as the decision, and the checkpoint carries it: when the run parks again
    before its tools run (tool limit, step limit) or the process ends there, the tool node of
    a later segment finds the call answered and never runs it. The calls stay on the
    ``AIMessage``, as the library's own reject answers them.

    The node keeps the library's name: the graph's pinned topology and the checkpoints of runs
    parked before this class existed name it so. Only the awaited hook is the class's own: the
    library's synchronous one decides, and the kernel graph never runs it alone.
    """

    name = HumanInTheLoopMiddleware.__name__
    """The name of its node, which checkpoints and the workflow contract carry."""

    async def aafter_model(
        self, state: dict[str, Any], runtime: Any
    ) -> dict[str, Any] | None:
        update = super().after_model(state, runtime)
        held_back = runtime.context.product.not_asked
        if not held_back:
            return update
        written = list((update or {}).get("messages") or [])
        last_ai = next(
            (message for message in reversed([*(state.get("messages") or []), *written]) if isinstance(message, AIMessage)),
            None,
        )
        if last_ai is None:
            return update
        from langchain_core.messages import ToolMessage

        answered = {str(message.tool_call_id) for message in written if isinstance(message, ToolMessage)}
        # The call ends as one that needs an approval of its own (its finished event reads the record).
        answers = [
            ToolMessage(
                content=NOT_ASKED_TEXT, name=call["name"], tool_call_id=call["id"], status="error",
                additional_kwargs={CALL_END_FLAG: call_end_record(ErrorCode.APPROVAL_REQUIRED)},
            )
            for call in last_ai.tool_calls or []
            if str(call.get("id")) in held_back and str(call.get("id")) not in answered
        ]
        if not answers:
            return update
        log.info(
            "The resumed turn holds %d call(s) nobody was asked about (%s); answered without running.",
            len(answers),
            ", ".join(sorted({str(answer.name) for answer in answers})),
        )
        return {**(update or {}), "messages": [*written, *answers]}
