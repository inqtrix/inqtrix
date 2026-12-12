"""The bounded summary of a child's report.

:func:`task_result_summary` bounds the report a batch child hands its parent.
"""

from __future__ import annotations

import re

from inqtrix.harness.contracts.ports import TASK_RESULT_SUMMARY_MAX_WORDS
from inqtrix.markdown_text import normalize_agent_markdown

TASK_SUMMARY_CUT_MARK = "[…]"
"""The last word of a summary cut at the word bound
(:data:`~inqtrix.harness.contracts.ports.TASK_RESULT_SUMMARY_MAX_WORDS`); the
full text stays in the child's stored result."""


def task_result_summary(value: str) -> str:
    """Normalize one child result to the summary word bound, keeping its lines.

    A longer summary keeps its first words with their line breaks, so headings,
    lists and tables stay readable, and ends in :data:`TASK_SUMMARY_CUT_MARK`,
    so the bound still holds and the cut is visible. Idempotent at the bound:
    a cut summary passes unchanged, and one a later step lengthened is cut
    again to one mark.
    """
    text = normalize_agent_markdown(str(value)).strip()
    words = list(re.finditer(r"\S+", text))
    if len(words) > TASK_RESULT_SUMMARY_MAX_WORDS:
        text = f"{text[: words[TASK_RESULT_SUMMARY_MAX_WORDS - 2].end()]} {TASK_SUMMARY_CUT_MARK}"
    return text
