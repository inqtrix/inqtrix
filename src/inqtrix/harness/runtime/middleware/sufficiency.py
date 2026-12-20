"""The advisory sufficiency nudge before a model turn: the product judges, the runtime places the advice."""

from __future__ import annotations

from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage



SUFFICIENCY_NUDGE_FLAG = "inqtrix_sufficiency_nudge"
"""``additional_kwargs`` key of one advisory sufficiency nudge message.

Carries the evidence state (successful source-tool count) the verdict
was formed over. Both idempotency anchors key on it: the same state is
never judged twice (park/resume replays included), and the flagged
messages ARE the run-wide judgement count — checkpointed with the
transcript, unforgeable through user content (the same pattern as
``SKILL_INPUTS_RESOLVED_FLAG``)."""


class KernelSufficiencyMiddleware(AgentMiddleware):
    """Advisory evidence-sufficiency nudge before the next model turn.

    The product judges (``SegmentProduct.judge_sufficiency``, in
    :mod:`inqtrix.agents.kernel.sufficiency`); the middleware reads the
    evidence states advised before from the model's view and places the
    advice as a flagged ``HumanMessage``. The nudge can never become the
    final answer (``_final_answer`` accepts only AI messages) and runs
    ``before_model``, so it never breaks a pending tool call.
    """

    name = "KernelSufficiencyMiddleware"
    """The name of its node, which checkpoints and the workflow contract carry."""

    async def abefore_model(
        self, state: dict[str, Any], runtime: Any
    ) -> dict[str, Any] | None:
        judged = [
            kwargs.get(SUFFICIENCY_NUDGE_FLAG)
            for message in (state.get("messages") or [])
            if (
                kwargs := getattr(message, "additional_kwargs", None) or {}
            ).get(SUFFICIENCY_NUDGE_FLAG)
            is not None
        ]
        advice = await runtime.context.product.judge_sufficiency(judged)
        if advice is None:
            return None
        return {
            "messages": [
                HumanMessage(
                    content=advice.text,
                    additional_kwargs={SUFFICIENCY_NUDGE_FLAG: advice.tool_uses},
                )
            ]
        }
