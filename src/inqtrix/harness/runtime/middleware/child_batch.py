"""At most one call per model turn that halts the segment reaches dispatch.

The batch guard answers the others before anything runs; the approval gates read the same
holding (:func:`held_calls`), so each call has one answering authority.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage

from inqtrix.harness import PluginRegistry, tool_names_by_operation
from inqtrix.harness.contracts.operations import render_tool_names
from inqtrix.harness.contracts.events import CHILD_BATCH_GUARDED_EVENT
from inqtrix.harness.contracts.narration import RelatedKey

log = logging.getLogger(__name__)


def halting_tools(kind: Any, catalog: PluginRegistry | None) -> frozenset[str]:
    """The tools whose call halts the segment for *kind* (``InterruptKind``), as the catalog declares them.

    Child tools submit child runs and wait for them; a tool that asks the user parks for input.
    At most one call that halts may dispatch per model turn: a child submission next to a
    question to the user would trip the multi-interrupt backstop AFTER the submission, an
    orphaned child burning quota behind a crashed parent. *catalog* is the catalog the graph was
    compiled for; without one only the kernel's own manifest stands for it, so a plugin's tool that
    halts, such as ``load_skill``, is not among them; the kernel always compiles with its catalog.
    """
    from inqtrix.harness import builtins_manifest

    specs = catalog.operations() if catalog is not None and catalog.frozen else builtins_manifest().operations
    return frozenset(
        spec.model_tool.name for spec in specs if spec.model_tool is not None and spec.model_tool.interrupts is kind
    )


def held_calls(last_ai: Any, catalog: PluginRegistry | None) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """The calls of a turn that halt the segment but do not run, in call order, and the one that runs.

    At most one call that halts runs per turn. A call that waits for the user wins over a call
    that starts children, and of several such calls the first one runs. One child call alone
    runs; several child calls without a call that waits for the user all stay held, because the
    batch tool starts several children at once. The batch guard answers the held calls, and the
    approval rules ask nothing about them: one authority per call.
    """
    from inqtrix.harness.contracts.operations import InterruptKind

    calls = list(getattr(last_ai, "tool_calls", None) or [])
    asking = halting_tools(InterruptKind.INPUT, catalog)
    children = halting_tools(InterruptKind.CHILDREN, catalog)
    inputs = [call for call in calls if call.get("name") in asking]
    child_calls = [call for call in calls if call.get("name") in children]
    if inputs:
        kept: dict[str, Any] | None = inputs[0]
    elif len(child_calls) == 1:
        kept = child_calls[0]
    else:
        kept = None
    held = [call for call in calls if (call in inputs or call in child_calls) and call is not kept]
    return held, kept


def last_turn_child_calls(
    messages: list[Any], catalog: PluginRegistry | None
) -> tuple[Any | None, list[dict[str, Any]]]:
    """The last AIMessage and its child-tool calls (the current turn).

    THE shared reading of "how many child dispatches does this turn
    carry" — the batch guard voids multi-child turns with it, and the
    approval rules ask nothing about the calls it holds
    (:func:`held_calls`, ``ToolCallView.runs``; one authority per call:
    gating a doomed batch would park an approval whose actions never
    execute, and a reject would answer the calls twice — once by HITL,
    once by the guard).
    """
    last_ai = next(
        (
            message
            for message in reversed(messages or [])
            if isinstance(message, AIMessage)
        ),
        None,
    )
    if last_ai is None:
        return None, []
    from inqtrix.harness.contracts.operations import InterruptKind

    children = halting_tools(InterruptKind.CHILDREN, catalog)
    return last_ai, [
        call
        for call in (last_ai.tool_calls or [])
        if call["name"] in children
    ]


def _held_text(
    call: dict[str, Any], kept: dict[str, Any] | None, ask_turn: bool, child_calls: list[dict[str, Any]],
    catalog: PluginRegistry | None,
) -> str:
    """Why a held call did not run, in words the model reads; a tool is named as *catalog* declares it."""
    if not ask_turn:
        return render_tool_names(
            "Several subtask tools in ONE turn are not allowed. Use "
            "{tool:agent.delegate} with up to 3 assignments for parallel "
            "research or knowledge subtasks. For document analysis, group documents with the "
            "same questions in one call. Otherwise call the tools in separate turns.",
            tool_names_by_operation(catalog),
        )
    assert kept is not None
    if call in child_calls:
        return (
            "A clarifying question and a subtask do not fit into ONE "
            f"turn: {kept['name']} runs now; start the subtask only in the "
            "next turn, once the answer is available."
        )
    return (
        "Only one call that waits for the user fits into ONE turn: "
        f"{kept['name']} runs now; call {call['name']} again in the next "
        "turn if it is still needed."
    )


class KernelChildBatchGuardMiddleware(AgentMiddleware):
    """At most one call per model turn that halts the segment reaches dispatch.

    Each child tool and each call that waits for the user interrupts inside
    its body; two of them dispatched in one segment would trip the
    multi-interrupt guard AFTER both ran — orphaned children burning quota
    behind a crashed parent. :func:`held_calls` keeps at most one of them;
    this guard answers every other one PRE-dispatch with an error
    ToolMessage (pointing at ``delegate_batch`` for a batch of children,
    and at the call that runs now where one waits for the user), so none
    of them ran. The calls stay on the AIMessage: the tool node skips answered
    calls, the HITL middleware's own reject mechanics. The algorithm's
    multi-interrupt RuntimeError stays as the loud backstop for unknown
    future interrupt sources.

    The approval rules ask nothing about the calls this guard holds
    (:func:`held_calls`, ``ToolCallView.runs``), so the guard is the ONE
    answering authority; the already-answered skip below stays as the
    structural double-answer backstop should middleware ordering ever
    change (a second ToolMessage per call id corrupts the transcript
    and providers reject the next model call).
    """

    name = "KernelChildBatchGuardMiddleware"
    """The name of its node, which checkpoints and the workflow contract carry."""

    def __init__(self, *, catalog: PluginRegistry | None = None) -> None:
        super().__init__()
        self.catalog = catalog

    async def aafter_model(
        self, state: dict[str, Any], runtime: Any
    ) -> dict[str, Any] | None:
        messages = state.get("messages") or []
        last_ai, child_calls = last_turn_child_calls(messages, self.catalog)
        if last_ai is None:
            return None
        # ask_user + child in ONE turn is the same orphan trap as two
        # children: the child submits, then BOTH bodies interrupt. The
        # clarification wins; the child is voided pre-dispatch. So does a
        # second call that waits for the user: both would interrupt.
        held, kept = held_calls(last_ai, self.catalog)
        if not held:
            return None
        ask_turn = kept is not None and kept not in child_calls
        answered: set[str] = set()
        for message in reversed(messages):
            if message is last_ai:
                break
            if getattr(message, "type", "") == "tool":
                answered.add(
                    str(getattr(message, "tool_call_id", "") or "")
                )
        open_calls = [
            call for call in held if call["id"] not in answered
        ]
        if not open_calls:
            return None
        from langchain_core.messages import ToolMessage

        # The calls STAY on the AIMessage — an artificial ToolMessage per
        # call answers them (the tool node skips answered calls), exactly
        # the HITL middleware's reject mechanics. Removing them would
        # leave orphan ToolMessages the next model call rejects.
        corrective = [
            ToolMessage(
                content=_held_text(call, kept, ask_turn, child_calls, self.catalog),
                name=call["name"],
                tool_call_id=call["id"],
                status="error",
            )
            for call in open_calls
        ]
        subject = child_calls or held
        payload = {
            "batch_size": len(subject),
            "tools": sorted({call["name"] for call in subject}),
        }
        log.warning(
            "Kernel child batch guard answered %d halting call(s) of one turn without running "
            "them (%s); kept: %s.",
            len(open_calls),
            ", ".join(sorted(call["name"] for call in open_calls)),
            kept["name"] if kept is not None else "none",
        )
        await runtime.context.product.aemit(CHILD_BATCH_GUARDED_EVENT, payload)
        # Visible interception (No Silent Fallbacks): a guarded batch
        # flows through the same narration channel as compaction, so
        # the user sees WHY nothing was dispatched, beside the calls it
        # answered. Content-hash id over the answered call ids keeps a
        # replayed segment stable.
        digest = hashlib.sha1(
            ",".join(sorted(call["id"] for call in open_calls)).encode(
                "utf-8"
            )
        ).hexdigest()[:8]
        await runtime.context.narrate(
            narration_id=f"batchguard_{digest}",
            kind="decision",
            template_key="kernel_batchguard_ask_first" if ask_turn else "kernel_batchguard_bundled",
            related=tuple(RelatedKey(kind="invocation", key=call["id"]) for call in open_calls),
        )
        return {"messages": [last_ai, *corrective]}
