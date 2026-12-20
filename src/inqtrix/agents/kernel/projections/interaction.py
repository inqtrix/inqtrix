"""What the kernel still does around ``interaction.ask_user``.

The questions of a clarification round, the segment's interaction port, and the answers as
the model reads them.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping
from typing import Any

from inqtrix.agents.clarification import (
    build_clarification,
    guarded_questions,
    round_qa_lines,
    sanitize_questions,
)
from inqtrix.agents.kernel.deps import KernelDeps
from inqtrix.agents.phase_models import ClarificationOptionModel, ClarificationQuestionModel
from inqtrix.harness.contracts.ports import InteractionPort


def ask_user_clarification_id(run_id: str, tool_call_id: str) -> str:
    """The DETERMINISTIC clarification id of one ``ask_user`` call.

    Derived from the tool_call_id, which is frozen inside the
    checkpointed AIMessage — the tool function re-executes on resume and
    must find the row it created before parking. The id HASHES the full
    tool_call_id: provider ids share long constant prefixes
    (``call_...``, ``toolu_01...``), so a plain prefix slice would
    collide across rounds — round 2 would silently reuse round 1's
    answered row and strand the run parked with nothing pending.
    """
    digest = hashlib.sha1(tool_call_id.encode("utf-8")).hexdigest()[:8]
    return f"clr_{run_id[-12:]}_ask_{digest}"

log = logging.getLogger(__name__)


def ask_user_input(deps: KernelDeps, tool_call_id: str, args: Mapping[str, Any]) -> Mapping[str, object] | str:
    """The one round a question asks, built, cleaned and checked as reader text; or why it is discarded.

    A round is a reader surface: its prompt and its option labels are what the
    person is asked, so the kernel checks them with its own guard after the
    cleanup, before the round becomes durable. Its id derives from the call,
    so the call that runs again after the run woke finds the round it asked.
    """
    run_id = deps.run_id
    default_assumption = str(args.get("default_assumption") or "")
    questions = sanitize_questions(
        [
            ClarificationQuestionModel(
                prompt=str(args.get("question") or ""),
                options=[
                    ClarificationOptionModel(label=str(option), description="")
                    for option in args.get("options") or []
                ],
                multi_select=False,
            )
        ]
    )
    if not questions:
        # An empty prompt cannot be asked — parking on it would
        # strand the run on a question no one can see.
        log.warning(
            "ask_user discarded because it has no usable question (run=%s).",
            run_id,
        )
        return (
            "The clarifying question was empty and was discarded. "
            "Continue with your best assumption"
            + (f": {default_assumption}" if default_assumption else ".")
        )
    record = build_clarification(
        run_id,
        questions=guarded_questions(questions, deps.guard_reader_text),
        default_assumption=deps.guard_reader_text(default_assumption),
        clarification_id=ask_user_clarification_id(run_id, tool_call_id),
    )
    return {
        "clarification_id": record.clarification_id,
        "question": record.question,
        "options": [dict(option) for option in record.options],
        "questions": [dict(question) for question in record.questions],
        "default_assumption": record.default_assumption,
    }


def ask_user_text(deps: KernelDeps, output: Any) -> tuple[str, Mapping[str, object]]:
    """The answered round as question/answer text, recorded as clarified on the run."""
    lines = round_qa_lines(
        questions=list(output.questions),
        question=output.question,
        options=list(output.options),
        answers=dict(output.answers),
        answer=output.answer,
        option_id=output.option_id,
    )
    if not lines:
        # An answered round always yields at least the legacy pair;
        # an empty transcript means the row resumed unanswered.
        return (
            "The user did not answer. Continue with the assumption: "
            f"{output.default_assumption or 'none'}."
        ), {}
    transcript = "\n".join(
        f"Question: {prompt}\nUser's answer: {answer}"
        for prompt, answer in lines
    )
    # The model gets this back as the tool result, but the coverage
    # judge only ever saw the ORIGINAL question — so a gap the user
    # had just closed would stay reported as open. Record
    # it on the run. Deduped because the call runs again on resume.
    if transcript not in deps.clarified_answers:
        deps.clarified_answers.append(transcript)
    return transcript, {}


def kernel_interaction_port(deps: KernelDeps) -> InteractionPort | None:
    """The interaction port of the kernel segment *deps*.

    The host builds it over the run's control store; ``None`` where the server
    wires no questions to the user.
    """
    if deps.interaction_ports is None or deps.control is None:
        return None
    return deps.interaction_ports(
        control=deps.control,
        run_id=deps.run_id,
        fence_attempt=deps.fence_attempt,
    )
