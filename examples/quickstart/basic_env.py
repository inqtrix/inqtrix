"""Basic blocking library example using .env or process environment.

Use this example when:
- the LLM provider and the search provider come from the environment
- you want the final structured result object instead of incremental streaming

Typical setup (see .env.example, section 1):
- INQTRIX_LLM_PROVIDERS (azure, anthropic or bedrock) and that provider's
  INQTRIX_<PROVIDER>_HIGH_MODEL, _MID_MODEL and _FAST_MODEL plus its credentials
- PERPLEXITY_API_KEY and optionally SEARCH_MODEL for the default search provider

Run with:
    uv run python examples/quickstart/basic_env.py
"""

from __future__ import annotations

from inqtrix import ResearchAgent


QUESTION = "Was ist der aktuelle Stand der GKV-Reform?"


def main() -> None:
    agent = ResearchAgent()
    result = agent.research(QUESTION)

    print(result.answer)
    print()
    print(f"Confidence: {result.metrics.confidence}/10")
    print(f"Sources: {result.metrics.total_citations}")
    print(f"Rounds: {result.metrics.rounds}")


if __name__ == "__main__":
    main()
