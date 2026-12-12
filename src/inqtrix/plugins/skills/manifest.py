"""The manifest of the skills plugin: the load of a skill, the step before every model turn, and the guard
that holds an activated skill's tool list.

Every call of the catalog meets the guard. The model loads a skill through ``skills.load``
(:mod:`inqtrix.plugins.skills.operations`); the step before every model turn applies the loads of the turn
that ended and asks the inputs of the skills a run was started with (:mod:`inqtrix.plugins.skills.turn_hook`).
The kernel folds every activated skill's tool list into the segment's snapshot.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from inqtrix.harness import skill_refusal
from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.operations import Invocation, OperationSpec
from inqtrix.harness.contracts.plugins import PLUGIN_CONTRACT_VERSION, PluginFactory, PluginManifest
from inqtrix.plugins.skills.operations import build_skill_operations
from inqtrix.plugins.skills.turn_hook import SkillInputsHook
from inqtrix.version import __display_version__

PLUGIN_ID = "skills"
REQUIRES: tuple[str, ...] = ("skills",)


@dataclass(frozen=True)
class SkillAllowedToolsGuard:
    """Refuses a tool outside the tool lists of the activated skills."""

    guard_id: str = "skill_allowed_tools"

    def deny(self, spec: OperationSpec, invocation: Invocation, ctx: ExecutionContext) -> str | None:
        tool = spec.model_tool
        if ctx.policy is None or tool is None:
            return None
        return skill_refusal(ctx.policy, tool.name, check_as=tool.skill_check_as, exempt=tool.skill_exempt)


def build_manifest(skills: Any) -> PluginManifest:
    """The skills plugin over the catalog port *skills*: one operation, one turn hook, one guard."""
    return PluginManifest(
        plugin_id=PLUGIN_ID,
        version=__display_version__,
        contract_version=PLUGIN_CONTRACT_VERSION,
        namespaces=("skills",),
        requires=REQUIRES,
        operations=build_skill_operations(skills),
        guards=(SkillAllowedToolsGuard(),),
        turn_hooks=(SkillInputsHook(skills),),
    )


FACTORY = PluginFactory(plugin_id=PLUGIN_ID, requires=REQUIRES, build=lambda ports: build_manifest(ports.skills))
