""" Static default constants for agent behavior, and the values of the wire contract.

The defaults are the single definition point for the settings defaults that
carry the same name in lower case. ``settings.py`` reads them rather
than spelling the literal again -- three of them had silently drifted
to a stale value while the real default lived only in the ``Field()``
call, and the documentation dutifully copied the dead constant.
``tests/test_config.py`` pins the pairing of the integer constants.

The wire-contract values at the end appear on several correlated wire
surfaces; one definition here keeps those surfaces from drifting apart.
They have no settings twin.
"""

from __future__ import annotations

DEFAULT_LANE_WEIGHTS = (4, 2, 1)

# Optional conversation labels must never occupy the answer executor.
SESSION_TITLE_CONCURRENCY = 2

MAX_ROUNDS = 2
CONFIDENCE_STOP = 7
FIRST_ROUND_QUERIES = 6
ANSWER_PROMPT_CITATIONS_MAX = 60

# Token capacity defaults
DEFAULT_LLM_MAX_OUTPUT_TOKENS = 64_000
REQUIRED_CONTEXT_WINDOW_TOKENS = 128_000
CONTEXT_WINDOW_SAFETY_TOKENS = 2_048

# Timeouts (seconds)
REASONING_TIMEOUT = 600
EDITOR_ASSISTANT_TIMEOUT = 600
SEARCH_TIMEOUT = 600
CLAIM_EXTRACT_TIMEOUT = 600
QUERY_EMBEDDING_TIMEOUT = 20.0
"""Deadline of one query embedding: a search waits on it, so it gets one short attempt and one retry
instead of the client's reasoning timeout."""
MAX_TOTAL_SECONDS = 3_600
REQUEST_WAIT_MARGIN_SECONDS = 30
"""Grace between an inner AI deadline and its outer client wait."""

MAX_QUESTION_LENGTH = 60_000

# Search cache defaults
SEARCH_CACHE_MAXSIZE = 256
SEARCH_CACHE_TTL = 3600

# Risk scoring
HIGH_RISK_SCORE_THRESHOLD = 4


CLARIFICATION_OPTION_LABEL_CHARS = 60
"""Length a clarification answer option should keep so its chip stays
short. A request, not a limit: the option schema asks for it, and a longer
option is stored and shown in full with a warning in the log, because the
stored option wording is the user's answer."""


RUN_INCOGNITO_RETENTION_SECONDS = 900
"""How long an incognito knowledge ask stays in the run store after it
ended. The browser that asked has fetched its answer by then; the run, its
events and its result are deleted at the first cleanup after this window."""


# Values of the wire contract, shared across serving layers

MODEL_NAME = "research-agent"
"""Public model identifier on the OpenAI-compatible surface.

Appears in three correlated places clients match on: the ``model``
field of non-streaming chat completions, the ``model`` field of every
streaming chunk, and the ``id`` of the single ``/v1/models`` entry.
"""

AGENT_MODE_IDS = ("agent_kernel",)
"""Registry ids a submission may name to start an AGENT run (``kind="agent"``).

Gates the agent-only request surface (autonomy, document_id,
response_form, session run-guard) in the runs router; a new agent-grade
algorithm joins here so every correlated surface widens together."""

AGENT_RUN_MODE_IDS = ("agent_kernel", "workspace_agent")
"""Every mode whose runs are or were agent runs, retired modes included.

Decides which runs take their checkpoint thread with them when they are
deleted, and is the twin of the desk's list of agent runs. A mode joins
when it starts agent runs and never leaves: its runs outlive its
retirement."""

AGENT_TOOL_DIRECTIVES = ("web_research", "rag_query")
"""Composer ``/``-function tokens: hard tool hints the
runs router whitelists (unknown directive = 400) and the kernel prompt
honors. Both the wire admission and the prompt injection read
THIS tuple."""

AGENT_SOURCE_IDS = ("web", "knowledge")
"""Source controls published by the Agent Desk capability manifest."""

AGENT_SOURCE_ACCESS = ("available", "disabled")
"""Allowed values of each source-control entry on the run wire."""
