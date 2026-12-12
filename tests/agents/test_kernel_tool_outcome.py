"""A failed tool call must not read as a finished step.

Tool bodies return failures as plain text (the model reads them and names the
gap). The ONE contract that says which texts are failures is
``SOURCE_TOOL_FAILURE_PREFIXES``; the transcript's ``tool.finished`` event is
one of its readers, so a desk row shows "failed" instead of a check mark.
"""

from types import SimpleNamespace

import pytest

from inqtrix.agents.context_sources import SourceCoverageLedger
from inqtrix.agents.kernel.algorithm import _observe_update
from inqtrix.harness import tool_presentations
from inqtrix.harness.contracts.errors import SOURCE_TOOL_FAILURE_PREFIXES
from tests._catalog import declared_catalog
from tests._process_loop import run_on_configured_loop
from tests.agents._agent_helpers import event_recorder


def _deps(events: list) -> SimpleNamespace:
    return SimpleNamespace(
        emitted_tool_start_ids={},
        emitted_tool_finish_ids=set(),
        tool_call_ordinals={},
        source_coverage=SourceCoverageLedger(),
        tool_calls_used=0,
        todo_in_progress_index=None,
        work_profile=None,
        aemit=event_recorder(events),
    )


def _finished(content: object, *, status: str = "success") -> dict:
    events: list = []
    deps = _deps(events)
    call = SimpleNamespace(type="ai", id="message", tool_calls=[
        {"id": "call_a", "name": "search_knowledge", "args": {"query": "Frist"}},
    ])
    reply = SimpleNamespace(
        type="tool", tool_call_id="call_a", name="search_knowledge",
        status=status, content=content,
    )
    run_on_configured_loop(_observe_update(deps, {"model": {"messages": [call]}}, lambda: {}, tool_presentations(declared_catalog())))
    run_on_configured_loop(_observe_update(deps, {"tools": {"messages": [reply]}}, lambda: {}, tool_presentations(declared_catalog())))
    finished = [data for kind, data in events if kind == "inqtrix.agent.tool.finished"]
    assert len(finished) == 1
    return finished[0]


@pytest.mark.parametrize("prefix", SOURCE_TOOL_FAILURE_PREFIXES)
def test_a_contract_failure_text_finishes_the_row_as_failed(prefix: str) -> None:
    """The regression: a visible failure text settled its row as success."""
    assert _finished(f"{prefix} the store did not respond.")["status"] == "error"


def test_a_failure_in_a_text_block_list_finishes_as_failed() -> None:
    """Content may arrive as a block list; the contract reads its text."""
    content = [{"type": "text", "text": "Tool error (knowledge.denied): no access."}]
    assert _finished(content)["status"] == "error"


def test_a_successful_result_that_mentions_a_prefix_later_stays_successful() -> None:
    """Only the START of the text is the contract; a quote inside is data."""
    content = 'Found 2 passages. One says "Tool error" in its title.'
    assert _finished(content)["status"] == "success"


def test_an_error_status_tool_message_stays_failed() -> None:
    """The existing reader rule: a rejected call is a failure as before."""
    assert _finished("Rejected by middleware", status="error")["status"] == "error"


def test_the_knowledge_outage_texts_start_with_a_contract_prefix() -> None:
    """The outage text began with "Knowledge store unavailable" and matched no prefix: the tool
    span recorded "completed" and the checkpoint recount counted the failed search as a use.
    Every outage the search names, of the store and of the embedding service, keeps the prefix."""
    from inqtrix.agents.kernel.projections.knowledge import KNOWLEDGE_OUTAGE_TEXTS

    assert set(KNOWLEDGE_OUTAGE_TEXTS) == {"knowledge.store_unavailable", "knowledge.embedding_unavailable"}
    assert all(text.startswith(SOURCE_TOOL_FAILURE_PREFIXES) for text in KNOWLEDGE_OUTAGE_TEXTS.values())


def test_the_usage_recount_skips_a_failure_delivered_as_a_block_list() -> None:
    """The checkpoint recount reads the same contract: a failure whose content
    arrives as text blocks must not count as a successful source-tool use."""
    from langchain_core.messages import ToolMessage

    from inqtrix.agents.kernel.algorithm import _checkpointed_tool_use_counts

    messages = [
        ToolMessage(
            content=[{
                "type": "text",
                "text": "Tool unavailable: the knowledge store did not respond.",
            }],
            name="search_project_knowledge",
            tool_call_id="c1",
        ),
        ToolMessage(
            content="Treffer aus dem Bestand [K1]",
            name="search_project_knowledge",
            tool_call_id="c2",
        ),
    ]
    snapshot = SimpleNamespace(values={"messages": messages})
    assert _checkpointed_tool_use_counts(snapshot) == {"web": 0, "knowledge": 1}
