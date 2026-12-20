"""The inputs a skill needs before it applies: what the user already said, and the rounds that ask the rest.

One check on the fast tier reads which declared points the user's own words already answer. The
required points left over are asked in rounds; the port shapes a round and caps it as every round is
capped. A round has a deterministic id, so a call that runs again after the run woke finds it. Answers
are read from the rounds only, never from a resume value; a round that is still pending is waited for,
and once every asked round is answered, the next round asks only points no round asked yet.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from inqtrix.harness.contracts.errors import AgentStructuredOutputError, ErrorCode, OperationError
from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.events import CLARIFICATION_REQUESTED_EVENT
from inqtrix.harness.contracts.model import ModelReply, ModelRequest
from inqtrix.harness.contracts.ports import CLARIFICATION_INTERRUPT, ClarificationNotFound, ClarificationRecord
from inqtrix.plugins.skills.ports import SkillCatalogPort, SkillView

log = logging.getLogger(__name__)

POINT_CHECK_PURPOSE = "agent_skill_point_check"
"""The purpose of the check, which routes it to the fast tier and names it in traces and billing."""

INPUTS_UNAVAILABLE = "Skills cannot ask for their inputs on this server. Continue without the skill."
"""What a skill answers where the host wires no model, skills or questions to the user."""


class SkillPointVerdict(BaseModel):
    """One point's answerability verdict from the fast-tier check."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="The point id being judged (e.g. 'p1').")
    answered: bool = Field(description="True when question+history already contain the information.")
    answer_from_context: str = Field(description="The extracted answer when answered=true, '' otherwise.")


class SkillPointCheck(BaseModel):
    """Structured output of one skill's point check."""

    model_config = ConfigDict(extra="forbid")

    points: list[SkillPointVerdict] = Field(description="One verdict per declared clarification point.")


POINT_CHECK_TOOL: Mapping[str, Any] = {
    "type": "function",
    "function": {
        "name": SkillPointCheck.__name__,
        "description": "Record one verdict per declared point of the skill.",
        "parameters": SkillPointCheck.model_json_schema(),
    },
}
"""The one tool the check is forced to call; its arguments are the check's result."""


@dataclass(frozen=True)
class SkillInputs:
    """Where a skill's inputs stand.

    Attributes:
        answers: The answers by point key, from the user's own words and the answered rounds.
        waiting: What the run waits for while a round is pending; ``None`` once every required point
            was asked and every round answered.
    """

    answers: Mapping[str, str]
    waiting: Mapping[str, object] | None = None


def skill_round_id(run_id: str, scope: str, batch: int) -> str:
    """The id of the round *batch* that asks a skill's inputs in *scope*.

    A call that runs again after the run woke computes it again to find the round and read its answers;
    another form of it would ask a second time and never read the first answers.
    """
    scope_hash = hashlib.sha1(scope.encode("utf-8")).hexdigest()[:10]
    return f"clr_{run_id[-12:]}_skill_{scope_hash}_{batch}"


async def resolve_inputs(
    skill: SkillView, *, scope: str, ctx: ExecutionContext, catalog: SkillCatalogPort
) -> SkillInputs:
    """The inputs of *skill* in *scope*: answered, or the round the run waits for.

    Raises:
        OperationError: The host wires no model, no skills or no questions to the user where the skill
            needs them.
    """
    answers = dict(await _point_check(skill, ctx))
    interaction = ctx.interaction
    asked: set[str] = set()
    batch = 0
    while interaction is not None:
        clarification_id = skill_round_id(ctx.run_id, scope, batch)
        try:
            record = await interaction.get(clarification_id)
        except ClarificationNotFound:
            break
        asked.update(str(question.get("skill_key") or "") for question in record.questions)
        if record.status != "answered":
            return SkillInputs(answers, _waiting(clarification_id))
        answers.update(_round_answers(record))
        batch += 1
    missing = [
        point
        for point in skill.points
        if point.get("required") and not answers.get(point["key"]) and point["key"] not in asked
    ]
    if not missing:
        return SkillInputs(answers)
    if interaction is None:
        raise OperationError(ErrorCode.RESOURCE_UNAVAILABLE, INPUTS_UNAVAILABLE)
    clarification_id = skill_round_id(ctx.run_id, scope, batch)
    # The round is its own write: the events before it are in the log first.
    await ctx.events.flush()
    record = await interaction.ensure_clarification(
        catalog.input_round(missing, run_id=ctx.run_id, clarification_id=clarification_id)
    )
    ctx.events.emit(
        CLARIFICATION_REQUESTED_EVENT,
        {
            "clarification_id": record.clarification_id,
            "question": record.question,
            "options": [dict(option) for option in record.options],
            "question_count": len(record.questions),
        },
    )
    return SkillInputs(answers, _waiting(clarification_id))


def _waiting(clarification_id: str) -> Mapping[str, object]:
    return {"kind": CLARIFICATION_INTERRUPT, "id": clarification_id}


def _round_answers(record: ClarificationRecord) -> dict[str, str]:
    """The answer to each question of an answered round, by the key of the point it asked."""
    answers: dict[str, str] = {}
    for question in record.questions:
        value = _answer(question, record)
        if value:
            answers[str(question.get("skill_key") or "")] = value
    return answers


def _answer(question: Mapping[str, Any], record: ClarificationRecord) -> str:
    """The picked options and the text given for *question*; the round's whole answer where it has none."""
    entry = record.answers.get(str(question.get("id", ""))) or {}
    labels = {option["id"]: option["label"] for option in question.get("options", [])}
    parts = [labels[item] for item in entry.get("option_ids", []) if item in labels]
    text = str(entry.get("text") or "").strip()
    if text:
        parts.append(text)
    if parts:
        return ", ".join(parts)
    return str(record.answer or "").strip()


async def _point_check(skill: SkillView, ctx: ExecutionContext) -> dict[str, str]:
    """Which declared points the user's own words already answer, by point key.

    A check that returns no valid result answers nothing: the run then asks the user for every required
    point instead of trusting a broken extraction, and says so in the log.
    """
    if not skill.points:
        return {}
    if ctx.model is None or ctx.skills is None:
        raise OperationError(ErrorCode.RESOURCE_UNAVAILABLE, INPUTS_UNAVAILABLE)
    assignment, earlier = ctx.skills.user_text()
    request = ModelRequest(
        route=ctx.model.route(POINT_CHECK_PURPOSE),
        messages=({"role": "user", "content": _point_check_prompt(skill, assignment, earlier)},),
        tools=(POINT_CHECK_TOOL,),
        tool_choice="required",
    )
    try:
        reply = await ctx.model.invoke(request)
    except AgentStructuredOutputError:
        # The model answered without the check, or with arguments that do not parse.
        reply = None
    check = _parsed_check(reply)
    if check is None:
        log.warning(
            "SkillPointCheck for skill %s returned no valid result; all points are treated as unanswered.",
            skill.skill_id,
        )
        return {}
    keys = {str(point.get("id", "")): str(point["key"]) for point in skill.points}
    answers: dict[str, str] = {}
    for verdict in check.points:
        key = keys.get(verdict.id)
        if key is None:
            # The point id is model text; the skill id is the server's.
            log.warning("SkillPointCheck for skill %s named an unknown point; discarded.", skill.skill_id)
            continue
        if verdict.answered and verdict.answer_from_context.strip():
            answers[key] = verdict.answer_from_context.strip()
    return answers


def _parsed_check(reply: ModelReply | None) -> SkillPointCheck | None:
    call = next((call for call in reply.tool_calls if call.name == SkillPointCheck.__name__), None) if reply else None
    if call is None:
        return None
    try:
        return SkillPointCheck.model_validate(dict(call.arguments))
    except ValidationError:
        return None


def _point_check_prompt(skill: SkillView, assignment: str, earlier: str) -> str:
    """The check sees only words the user wrote.

    Its answers enter the skill frame as "Skill inputs", read as the user's own; an earlier answer of the
    agent that names a value would otherwise answer a point for the user.
    """
    point_lines = "\n".join(f"- {point['id']}: {point['question']}" for point in skill.points)
    history_block = f"\n\nThe user's own earlier messages in this conversation:\n{earlier}" if earlier else ""
    return (
        f"The user's assignment:\n{assignment}{history_block}\n\n"
        f"The skill '{skill.label}' needs these details:\n{point_lines}\n\n"
        "Check for EVERY point whether the assignment or the user's earlier "
        "messages already contain the detail. answered=true ONLY for a clear "
        "detail that can be quoted verbatim — do not guess."
    )
