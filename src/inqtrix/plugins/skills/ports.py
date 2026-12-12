"""What the skills plugin reads of the user's skills, through the one port the application implements.

``services/skill_service.py`` implements :class:`SkillCatalogPort` and may import exactly this module
of the plugin; the plugin never imports the application. The port answers what lives with the skills
of the application: who may read a skill, whether the model may load it, which skills a run was started
with, the shape of a round that asks a skill's inputs, and the block the model reads once it applies.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.ports import ClarificationRecord


class SkillRefused(Exception):
    """The model may not load the skill; the message says why, as the model reads it.

    Args:
        message: The English reason.
        unavailable: The skill does not exist, or the actor may not read it; otherwise a rule refuses it.
    """

    def __init__(self, message: str, *, unavailable: bool) -> None:
        super().__init__(message)
        self.unavailable = unavailable


@dataclass(frozen=True)
class SkillView:
    """One skill, as the plugin works with it.

    Attributes:
        skill_id: The skill's id.
        label: The name the user gave it.
        revision: The revision the port read.
        requires_plan: ``never``, ``auto`` or ``always``: when the run's steps wait for an approval.
        allowed_tools: The tools the skill allows; empty restricts nothing.
        points: The inputs the skill declares, as stored.
        record: The port's own record of the skill, handed back to it unread.
    """

    skill_id: str
    label: str
    revision: int
    requires_plan: str
    allowed_tools: tuple[str, ...]
    points: tuple[Mapping[str, Any], ...]
    record: Any = field(default=None, repr=False, compare=False)


class SkillCatalogPort(Protocol):
    """The user's skills in one segment: the ones the model may load, and the ones the run was started with."""

    async def get_activatable(self, skill_id: str, ctx: ExecutionContext) -> SkillView:
        """The skill *skill_id* as the model may load it in *ctx*'s segment.

        Raises:
            SkillRefused: The skill is not there for the actor, another editor continues the run and the
                skill is not attached to it, or only the user may activate it.
        """
        ...

    def attached(self, ctx: ExecutionContext) -> tuple[SkillView, ...]:
        """The skills *ctx*'s run was started with, at the revisions the run admitted.

        The user chose them, so the rule of what the model may load does not apply to them.
        """
        ...

    def input_round(
        self, points: Sequence[Mapping[str, Any]], *, run_id: str, clarification_id: str
    ) -> ClarificationRecord:
        """The pending round that asks *points*, shaped as every round is; each question keeps its point's key."""
        ...

    def render_body(self, skill: SkillView, answers: Mapping[str, str], ctx: ExecutionContext) -> str:
        """The delimited block of *skill* with *answers* in its slots, as the model reads an activated skill."""
        ...
