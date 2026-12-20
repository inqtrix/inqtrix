"""``skills.load``: the model loads a skill of the user, and the skill applies from its next turn on.

A skill the model may load is read through the catalog port; one the port refuses, or one that needs
approval gates in a run that has none, ends the call as an error. Its required inputs are taken from
the user's own words or asked in rounds (:mod:`inqtrix.plugins.skills.inputs`); while a round is
pending the call waits. Once the inputs are there, the segment holds the skill until the next model
turn begins, and the model reads the skill's block behind a marker the kernel finds again on resume.
"""

from __future__ import annotations

import logging

from pydantic import BaseModel, ConfigDict, Field, create_model

from inqtrix.harness.contracts.budget import BudgetPurpose
from inqtrix.harness.contracts.errors import ErrorCode, OperationError
from inqtrix.harness.contracts.events import SKILL_LOADED_EVENT
from inqtrix.harness.contracts.markers import SKILL_INPUTS_RESOLVED_MARKER, SKILL_LOADED_MARKER
from inqtrix.harness.contracts.operations import (
    ApprovalRule,
    Effect,
    ExecutionKind,
    GateMode,
    HandlerContext,
    InterruptKind,
    InvocationStatus,
    ModelToolSpec,
    OperationResult,
    OperationSpec,
    Presentation,
    TargetKind,
    TrustedArtifact,
)
from inqtrix.plugins.skills.inputs import INPUTS_UNAVAILABLE, resolve_inputs
from inqtrix.plugins.skills.ports import SkillCatalogPort, SkillRefused

log = logging.getLogger(__name__)

LOAD_SKILL_DESCRIPTION = """Activate an available skill and read its instructions.

        Use this tool when a skill from the list of available skills fits
        the assignment. The instructions become part of your working
        context; if the skill declares tool limits, they apply from now
        on.

        Args:
            skill_id: The id from the skill list (sk_...).

        Returns:
            The skill's instructions including its declared input points."""
"""What the model reads of the tool, word for word as before the tool was generated."""

LoadSkillArgs = create_model("load_skill", skill_id=(str, ...))
"""The argument the model sends: the id from the skill list."""

LOAD_SKILL_TOOL = ModelToolSpec(
    name="load_skill",
    description=LOAD_SKILL_DESCRIPTION,
    args_model=LoadSkillArgs,
    interrupts=InterruptKind.INPUT,
    trusted_artifacts=frozenset({TrustedArtifact.SKILL_ACTIVATION}),
)
"""Not exempt from the skills' tool lists: once a restrictive skill is active, the model cannot widen its
own tools by loading a more permissive one; the user can, by attaching it."""


class SkillLoadInput(BaseModel):
    """One load of a skill.

    Attributes:
        skill_id: The skill the model loads.
    """

    model_config = ConfigDict(extra="forbid")

    skill_id: str = Field(..., min_length=1)


class SkillLoadOutput(BaseModel):
    """A loaded skill.

    Attributes:
        skill_id: The skill.
        label: The name the user gave it.
        revision: The revision loaded.
    """

    skill_id: str
    label: str
    revision: int


def build_skill_operations(catalog: SkillCatalogPort) -> tuple[OperationSpec, ...]:
    """The plugin's operations over the catalog port *catalog*."""

    async def _load(payload: SkillLoadInput, call: HandlerContext) -> OperationResult:
        ctx = call.ctx
        if ctx.skills is None:
            raise OperationError(ErrorCode.RESOURCE_UNAVAILABLE, INPUTS_UNAVAILABLE)
        try:
            skill = await catalog.get_activatable(payload.skill_id, ctx)
        except SkillRefused as refused:
            code = ErrorCode.RESOURCE_UNAVAILABLE if refused.unavailable else ErrorCode.POLICY_DENIED
            raise OperationError(code, str(refused)) from None
        if skill.requires_plan == "always" and ctx.policy is not None and ctx.policy.autonomy == "autonomous":
            # Attached always-skills put the run on its gated variant when it starts; a load in the
            # middle of the run cannot, because the gates are fixed when the graph is compiled.
            log.warning(
                "load_skill: %s requires requires_plan=always; it cannot be loaded in auto mode.", skill.skill_id
            )
            raise OperationError(
                ErrorCode.POLICY_DENIED,
                f"The skill '{skill.label}' requires approval gates and cannot be loaded mid-run in auto mode. "
                "The user can attach it at the start.",
            )
        inputs = await resolve_inputs(skill, scope=f"load:{call.invocation.invocation_id}", ctx=ctx, catalog=catalog)
        if inputs.waiting is not None:
            return OperationResult(
                status=InvocationStatus.DEFERRED, output=None, model_text="", interrupt_payload=inputs.waiting
            )
        ctx.skills.record_load(skill.skill_id, skill.revision, skill.allowed_tools)
        ctx.events.emit(SKILL_LOADED_EVENT, {"skill_id": skill.skill_id, "label": skill.label})
        marker = SKILL_LOADED_MARKER.format(skill_id=skill.skill_id, revision=skill.revision)
        return OperationResult(
            status=InvocationStatus.COMPLETED,
            output=SkillLoadOutput(skill_id=skill.skill_id, label=skill.label, revision=skill.revision),
            model_text=f"{marker}\n{SKILL_INPUTS_RESOLVED_MARKER}\n{catalog.render_body(skill, inputs.answers, ctx)}",
        )

    return (
        OperationSpec(
            operation_id="skills.load",
            budget_purpose=BudgetPurpose.EXTRACTION,
            version=1,
            summary="Load a skill of the user, ask for its missing inputs, and apply it from the next model turn on.",
            input_model=SkillLoadInput,
            output_model=SkillLoadOutput,
            effect=Effect.READ,
            idempotent=True,
            execution_kind=ExecutionKind.INLINE,
            approval=ApprovalRule(
                strict=GateMode.GATE, balanced=GateMode.GATE_UNLESS_GRANTED, autonomous=GateMode.FREE
            ),
            handler=_load,
            presentation=Presentation(
                label_key="agent.tools.loadSkill",
                gate_title_key="agent.timeline.gateSkillTitle",
                gate_hint_key="agent.timeline.gateSkillHint",
                approval_row="skill_activation",
                target_args=(("skill_id", TargetKind.SKILL),),
            ),
            model_tool=LOAD_SKILL_TOOL,
            source_kind=None,
            counts_source_use=False,
        ),
    )
