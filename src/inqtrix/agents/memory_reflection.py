"""Candidate-only memory reflection for completed agent runs."""

from __future__ import annotations

from typing import TYPE_CHECKING

from inqtrix.harness.contracts.model import StructuredOutcome
from inqtrix.agents.phase_models import MemoryReflection
from inqtrix.agents.prompts import (
    agent_memory_system_prompt,
    build_agent_memory_reflection_prompt,
)

if TYPE_CHECKING:
    from inqtrix.prompt_language import AnswerLanguage
    from inqtrix.providers.gateway import ModelGateway


async def run_memory_reflection(
    gateway: "ModelGateway",
    *,
    question: str,
    memo_markdown: str,
    answer_language: "AnswerLanguage",
) -> StructuredOutcome:
    """Extract safe, user-reviewable long-term memory candidates, under the
    run's answer-language decision."""
    return await gateway.complete_structured(
        gateway.tier_route("agent_memory_reflection"),
        prompt=build_agent_memory_reflection_prompt(
            question=question,
            memo_markdown=memo_markdown,
            answer_language=answer_language,
        ),
        schema=MemoryReflection,
        system=agent_memory_system_prompt(),
    )
