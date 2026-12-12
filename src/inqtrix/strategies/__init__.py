"""Pluggable strategy ABCs and their default implementations.

Each strategy encapsulates a single algorithmic concern that nodes can
depend on through the ``StrategyContext`` dataclass.  Default
implementations reproduce the exact behaviour of the original monolithic
``_original_agent.py`` so existing node call-sites remain compatible.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from inqtrix.constants import CLAIM_EXTRACT_TIMEOUT
from inqtrix.strategies._source_tiering import DefaultSourceTiering, SourceTieringStrategy
from inqtrix.strategies._claim_extraction import (
    ClaimExtractionStrategy,
    LLMClaimExtractor,
    ProviderCitationRef,
)
from inqtrix.strategies._claim_consolidation import ClaimConsolidationStrategy, DefaultClaimConsolidator
from inqtrix.strategies._risk_scoring import KeywordRiskScorer, RiskScoringStrategy
from inqtrix.strategies._stop_criteria import MultiSignalStopCriteria, StopCriteriaStrategy

if TYPE_CHECKING:
    from inqtrix.providers.base import LLMProvider
    from inqtrix.settings import AgentSettings


def resolve_claim_extract_model(llm: "LLMProvider | None") -> str:
    """Resolve the claim-extraction model name from the LLM provider.

    The default claim extractor must use the model name the LLM provider
    was constructed with (constructor-first): the provider's
    ``models.effective_claim_extract_model``, else its
    ``models.reasoning_model``.

    Args:
        llm: The LLM provider that the strategy will dispatch through.

    Returns:
        The resolved model name; empty when the provider (or ``None``)
        carries no ``models`` with a name, and the extractor then uses the
        provider's own default.
    """
    provider_models = getattr(llm, "models", None)
    if provider_models is None:
        return ""
    return (
        getattr(provider_models, "effective_claim_extract_model", "")
        or getattr(provider_models, "reasoning_model", "")
    )


@dataclass
class StrategyContext:
    """Bundle of all pluggable strategies available to runtime nodes.

    The graph injects a single :class:`StrategyContext` into every node so
    orchestration code can stay agnostic to the concrete implementation of
    source tiering, claim extraction, consolidation, risk scoring, and
    stopping heuristics.

    Attributes:
        source_tiering: URL-to-quality classification and aggregate source
            scoring.
        claim_extraction: Structured claim extraction from raw search text.
        claim_consolidation: Signature grouping, status derivation, and
            answer-facing claim selection.
        risk_scoring: Deterministic risk and aspect heuristics used across
            classify, plan, and search.
        stop_criteria: Multi-signal sufficiency and stop heuristics for the
            evaluate node.
    """

    source_tiering: SourceTieringStrategy
    claim_extraction: ClaimExtractionStrategy
    claim_consolidation: ClaimConsolidationStrategy
    risk_scoring: RiskScoringStrategy
    stop_criteria: StopCriteriaStrategy


def create_default_strategies(
    settings: "AgentSettings",
    *,
    llm: "LLMProvider | None" = None,
    claim_extract_model: str = "",
    claim_extract_timeout: int = CLAIM_EXTRACT_TIMEOUT,
) -> StrategyContext:
    """Create the default strategy bundle used by :class:`ResearchAgent`.

    Args:
        settings: Agent-level thresholds and loop settings used by the stop
            criteria strategy.
        llm: Optional LLM provider used by the default claim extractor.
            Passing ``None`` keeps claim extraction available but inert.
        claim_extract_model: Model identifier used for claim extraction calls.
        claim_extract_timeout: Per-call timeout in seconds for claim extraction.

    Returns:
        A fully wired :class:`StrategyContext` with the default strategy
        implementations.

    Notes:
        A single :class:`DefaultSourceTiering` instance is shared between
        ``source_tiering`` and ``claim_consolidation`` so both layers classify
        source quality with the same domain rules.
    """
    tiering = DefaultSourceTiering()
    return StrategyContext(
        source_tiering=tiering,
        claim_extraction=LLMClaimExtractor(
            llm=llm,
            claim_extract_model=claim_extract_model,
            claim_extract_timeout=claim_extract_timeout,
        ),
        claim_consolidation=DefaultClaimConsolidator(source_tiering=tiering),
        risk_scoring=KeywordRiskScorer(),
        stop_criteria=MultiSignalStopCriteria(settings=settings),
    )


__all__ = [
    # ABCs
    "SourceTieringStrategy",
    "ClaimExtractionStrategy",
    "ProviderCitationRef",
    "ClaimConsolidationStrategy",
    "RiskScoringStrategy",
    "StopCriteriaStrategy",
    # Defaults
    "DefaultSourceTiering",
    "LLMClaimExtractor",
    "DefaultClaimConsolidator",
    "KeywordRiskScorer",
    "MultiSignalStopCriteria",
    # Container
    "StrategyContext",
    "create_default_strategies",
    "resolve_claim_extract_model",
]
