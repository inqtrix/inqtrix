"""``read_research_report`` generated from ``research.report.read``: the attachment, the read and the hand-over.

The operation reads a finished report over the segment's reports port. The kernel checks before
the read that the user attached the report, and after it hands the report's evidence to the run
under the run's own labels, without counting it as what the run found.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from inqtrix.agents.control_memory import MemoryAgentControlStore
from inqtrix.agents.kernel.deps import KernelDeps
from inqtrix.exceptions import RunNotFound
from inqtrix.settings import AgentPlatformSettings
from tests._catalog import bound_kernel_tools, kernel_segment
from tests._process_loop import run_on_configured_loop

pytest.importorskip("langchain")


class _Reports:
    """A run store that holds one research run per id, read with the actor's visibility."""

    def __init__(self, **runs: tuple[dict[str, Any], dict[str, Any]]) -> None:
        self._runs = runs

    async def aget(self, run_id: str, *, visible_to: Any = None) -> dict[str, Any]:
        if run_id not in self._runs:
            raise RunNotFound(run_id)
        return self._runs[run_id][0]

    async def aresult(self, run_id: str, *, visible_to: Any = None) -> dict[str, Any]:
        if run_id not in self._runs:
            raise RunNotFound(run_id)
        return self._runs[run_id][1]


def _deps(store: Any, *attached: str) -> KernelDeps:
    deps = KernelDeps(
        run_id="run_reader", session_id="sess_reader", control=MemoryAgentControlStore(),
        platform=AgentPlatformSettings(), llm=None, model=None, reasoning_effort=None, timeout=1,
    )
    deps.run_service = SimpleNamespace(run_store=store)
    deps.attached_report_ids = list(attached)
    return deps


def _read(deps: KernelDeps, report_id: str, call_id: str = "call_report") -> Any:
    kernel_segment(deps)
    tool = next(tool for tool in bound_kernel_tools(deps) if tool.name == "read_research_report")
    return tool.invoke({
        "type": "tool_call", "name": "read_research_report", "id": call_id, "args": {"report_id": report_id},
    })


_FINISHED = (
    {"status": "completed", "question": "Wie hoch ist der Regelsatz?"},
    {"answer": "Der Regelsatz beträgt 20 % [W1].", "references": [
        {"label": "W1", "url": "https://example.org/satz", "title": "Satz"},
    ]},
)


def test_an_attached_report_hands_its_evidence_to_the_run_under_the_run_s_labels() -> None:
    """The report's evidence becomes citable in the run, but it is not what the run found."""
    deps = _deps(_Reports(run_report=_FINISHED), "run_report")
    run_on_configured_loop(deps.register_references([{"url": "https://example.org/anderes", "title": "Anderes"}]))

    message = _read(deps, " run_report ")

    assert message.status == "success"
    cited = next(ref for ref in deps.evidence_refs.values() if ref["url"].endswith("/satz"))
    assert cited["label"] == "W2"
    assert "Der Regelsatz beträgt 20 % [W2]." in message.content
    assert "Displayed source 1: W2" in message.content
    assert "Displayed source 1: W1" not in message.content
    assert cited["reference_id"] not in deps.gathered_reference_ids
    assert message.content.startswith("Research report run_report\n")


def test_a_report_the_user_did_not_attach_is_refused_and_fails_the_call() -> None:
    """The attachment is the consent; a visible run that was not attached stays unread.

    The refusal keeps its words and ends the call as an error, like every refusal of a preparation.
    """
    deps = _deps(_Reports(run_report=_FINISHED), "run_other")

    message = _read(deps, "run_report")

    assert message.status == "error"
    assert message.content == "The report run_report is not attached to this assignment. Attached are: run_other."
    assert not deps.evidence_refs


def test_an_unfinished_an_empty_and_an_unreadable_report_fail_with_their_old_texts() -> None:
    deps = _deps(
        _Reports(
            run_open=({"status": "running"}, {}),
            run_empty=({"status": "completed"}, {"answer": "  "}),
        ),
        "run_open", "run_empty", "run_gone",
    )

    unfinished = _read(deps, "run_open", "call_open")
    empty = _read(deps, "run_empty", "call_empty")
    gone = _read(deps, "run_gone", "call_gone")

    assert (unfinished.status, unfinished.content) == (
        "error", "Report run_open is not finished yet (status: running) and has no text.",
    )
    assert (empty.status, empty.content) == ("error", "Report run_empty contains no text.")
    assert (gone.status, gone.content) == ("error", "Report run_gone is not readable: RunNotFound.")
