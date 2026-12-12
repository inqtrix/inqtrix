"""What a plugin's call reads of the kernel segment that runs it: its model calls and its active skills.

The tool host hands both over in the call's execution context (``ExecutionContext.model`` and
``ExecutionContext.skills``), built over the segment's deps at the call.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import BaseModel

from inqtrix.agents.report_quality import user_authored_text
from inqtrix.agents.telemetry import model_retry_activity
from inqtrix.exceptions import AgentRequiredToolCallMissing, AgentToolArgumentsError
from inqtrix.harness.contracts.events import ACTIVITY_EVENT
from inqtrix.harness.contracts.model import ModelReply, ModelRequest, ModelRoute, StructuredOutcome
from inqtrix.observability.context import bind_purpose
from inqtrix.providers.attempts import await_reporting_retries, observe_retries
from inqtrix.providers.base import counted_input_tokens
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
    its route and its retries, and books its usage on the segment. A port serves one call of a
    plugin; the structured answers of that call report their route once per purpose, however many
    the call asks for.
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
        try:
            with observe_retries("model") as retries, bind_purpose(purpose):
                reply = await await_reporting_retries(
                    deps.model_gateway.invoke(request),
                    retries,
                    lambda notice: deps.aemit(
                        ACTIVITY_EVENT, model_retry_activity(notice, node=purpose, language=deps.answer_language.code)
                    ),
                )
        except (AgentToolArgumentsError, AgentRequiredToolCallMissing) as exc:
            # A refused turn was generated all the same, and it is paid for.
            deps.book_usage(counted_input_tokens(exc.turn), exc.turn.completion_tokens)
            raise
        deps.book_usage(max(0, reply.input_tokens - (reply.cache_read_tokens or 0)), reply.output_tokens)
        return reply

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
        with observe_retries("model") as retries, bind_purpose(purpose):
            outcome = await await_reporting_retries(
                deps.model_gateway.complete_structured(
                    route, prompt, schema=schema, system=system, max_output_tokens=max_output_tokens
                ),
                retries,
                lambda notice: deps.aemit(
                    ACTIVITY_EVENT, model_retry_activity(notice, node=purpose, language=deps.answer_language.code)
                ),
            )
        deps.book_usage(outcome.usage.get("prompt_tokens", 0), outcome.usage.get("completion_tokens", 0))
        return outcome


class KernelActiveSkills:
    """The skills of the segment *deps* runs, as the skills plugin reads and changes them (``ActiveSkills``)."""

    def __init__(self, deps: KernelDeps) -> None:
        self._deps = deps

    def user_text(self) -> tuple[str, str]:
        # Only the user's own lines of the conversation: an earlier answer of the agent that names a
        # value would otherwise answer a skill's input for the user.
        return self._deps.question, user_authored_text(history=self._deps.session_history)

    def record_load(self, skill_id: str, revision: int, allowed_tools: Sequence[str]) -> None:
        self._deps.record_loaded_skill(LoadedSkill(skill_id, revision, tuple(allowed_tools)))

    def apply_loaded(self) -> None:
        self._deps.apply_loaded_skills()
