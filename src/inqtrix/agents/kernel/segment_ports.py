"""What a plugin's call reads of the kernel segment that runs it: its model calls and its active skills.

The tool host hands both over in the call's execution context (``ExecutionContext.model`` and
``ExecutionContext.skills``), built over the segment's deps at the call.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import BaseModel

from inqtrix.harness.contracts.model import (
    ModelDelta,
    ModelReply,
    ModelRequest,
    ModelRoute,
    StructuredOutcome,
)
from inqtrix.observability.context import bind_purpose
from inqtrix.providers.gateway import resolution_event

if TYPE_CHECKING:
    from inqtrix.agents.kernel.deps import KernelDeps


@dataclass(frozen=True)
class LoadedSkill:
    """A skill the model loaded, as the segment holds it: what its rules and its transcript read of it.

    Attributes:
        id: The skill.
        revision: The revision loaded.
        allowed_tools: The tools the skill allows; empty for no limit.
    """

    id: str
    revision: int
    allowed_tools: tuple[str, ...]


class KernelModelPort:
    """The model calls of a plugin in the segment *deps* runs (``ModelPort``).

    Such a call is the server's own: it runs on the tier of its purpose, never on the model the run
    asked for. Like every model turn of the segment it stops at the segment's abort check, reports
    its route and charges transport attempts. Its retries count in the liveness of the plugin's
    call, which ``dispatch`` binds. A port serves one call of a plugin; the structured answers of that
    call report their route once per purpose, however many the call asks for.
    """

    def __init__(self, deps: KernelDeps) -> None:
        self._deps = deps
        self._reported: set[str] = set()

    def route(self, purpose: str) -> ModelRoute:
        return self._deps.model_gateway.tier_route(purpose)

    async def invoke(self, request: ModelRequest) -> ModelReply:
        deps = self._deps
        await deps.acheck_abort()
        purpose = request.route.purpose
        await deps.aemit("inqtrix.node.model_resolution", resolution_event(request.route))
        with bind_purpose(purpose):
            return await deps.model_gateway.invoke(request)

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelDelta]:
        """The call of :meth:`invoke` in parts while the model writes.

        The provider accounts for usage as each attempt ends.
        """
        deps = self._deps
        await deps.acheck_abort()
        purpose = request.route.purpose
        await deps.aemit("inqtrix.node.model_resolution", resolution_event(request.route))
        async with aclosing(deps.model_gateway.stream(request)) as deltas:
            while True:
                with bind_purpose(purpose):
                    try:
                        delta = await anext(deltas)
                    except StopAsyncIteration:
                        break
                yield delta

    async def complete_structured(
        self,
        route: ModelRoute,
        prompt: str,
        *,
        schema: type[BaseModel],
        system: str | None = None,
        max_output_tokens: int | None = None,
    ) -> StructuredOutcome:
        deps = self._deps
        await deps.acheck_abort()
        purpose = route.purpose
        if purpose not in self._reported:
            self._reported.add(purpose)
            await deps.aemit("inqtrix.node.model_resolution", resolution_event(route))
        return await deps.model_gateway.complete_structured(
            route, prompt, schema=schema, system=system, max_output_tokens=max_output_tokens
        )


class KernelActiveSkills:
    """The skills of the segment *deps* runs, as the skills plugin reads and changes them (``ActiveSkills``)."""

    def __init__(self, deps: KernelDeps) -> None:
        self._deps = deps

    def user_text(self) -> tuple[str, str]:
        # Only the user's own lines of the conversation: an earlier answer of the agent that names a
        # value would otherwise answer a skill's input for the user.
        return self._deps.question, self._deps.earlier_user_text()

    def record_load(self, skill_id: str, revision: int, allowed_tools: Sequence[str]) -> None:
        self._deps.record_loaded_skill(LoadedSkill(skill_id, revision, tuple(allowed_tools)))

    def apply_loaded(self) -> None:
        self._deps.apply_loaded_skills()
