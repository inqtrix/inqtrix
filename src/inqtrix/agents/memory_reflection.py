"""Candidate-only memory reflection for completed agent runs."""

from __future__ import annotations

from typing import TYPE_CHECKING

from inqtrix.harness.contracts.model import StructuredOutcome
from inqtrix.providers.gateway import structured_call
from inqtrix.agents.phase_models import MemoryReflection
from inqtrix.agents.prompts import (
    agent_memory_system_prompt,
    build_agent_memory_reflection_prompt,
)

if TYPE_CHECKING:
    from inqtrix.prompt_language import AnswerLanguage
    from inqtrix.providers.base import LLMProvider


def run_memory_reflection(
    llm: "LLMProvider",
    *,
    question: str,
    memo_markdown: str,
    model: str | None,
    reasoning_effort: str | None,
    timeout: float,
    answer_language: "AnswerLanguage",
) -> StructuredOutcome:
    """Extract safe, user-reviewable long-term memory candidates, under the
    run's answer-language decision."""
    return structured_call(
        llm,
        prompt=build_agent_memory_reflection_prompt(
            question=question,
            memo_markdown=memo_markdown,
            answer_language=answer_language,
        ),
        model_cls=MemoryReflection,
        node="agent_memory_reflection",
        system=agent_memory_system_prompt(),
        model=model,
        reasoning_effort=reasoning_effort,
        timeout=timeout,
    )
