"""The step of the skills plugin before every model turn: the loads of the turn that ended, then the inputs
of the skills attached to the run.

A skill the model loaded in a turn holds from the next turn on, so every call of one turn meets the same
tool lists. The skills a run is started with need their inputs before the model's first turn: the
resolver the load uses takes them from the user's own words or asks them in rounds, and the run waits
for each round. Once every input is there, the transcript gets the skills' block as a note of the server,
once per run.
"""

from __future__ import annotations

from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.markers import SKILL_INPUTS_RESOLVED_FLAG, SKILL_INPUTS_RESOLVED_MARKER
from inqtrix.harness.contracts.plugins import TurnDirective, TurnView
from inqtrix.plugins.skills.inputs import resolve_inputs
from inqtrix.plugins.skills.ports import SkillCatalogPort


class SkillInputsHook:
    """Applies the loads of the turn that ended and asks the inputs of the attached skills."""

    node_name = "KernelSkillInputMiddleware"
    """The node keeps the name it had while the kernel wrote it; the pinned graph names it so."""

    def __init__(self, catalog: SkillCatalogPort) -> None:
        self._catalog = catalog

    async def before_model(self, view: TurnView, ctx: ExecutionContext) -> TurnDirective | None:
        if ctx.skills is not None:
            ctx.skills.apply_loaded()
        if SKILL_INPUTS_RESOLVED_FLAG in view.flags or not ctx.pins.skill_revisions:
            # The block is in the transcript already, or the run was started without a skill.
            return None
        attached = self._catalog.attached(ctx)
        if not attached:
            return None
        blocks: list[str] = []
        for skill in attached:
            inputs = await resolve_inputs(skill, scope=f"attached:{skill.skill_id}", ctx=ctx, catalog=self._catalog)
            if inputs.waiting is not None:
                return TurnDirective(waiting=inputs.waiting)
            blocks.append(self._catalog.render_body(skill, inputs.answers, ctx))
        return TurnDirective(
            note=f"{SKILL_INPUTS_RESOLVED_MARKER}\n" + "\n\n".join(blocks), flag=SKILL_INPUTS_RESOLVED_FLAG
        )
