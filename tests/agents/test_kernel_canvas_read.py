"""``read_canvas`` generated from ``canvas.read``: what the operation reads and what the kernel keeps doing around it.

The operation reads a document of the session whole over the segment's artifact port, or the
run's own archive over its archive port. The kernel checks before the read that a role run may
re-read the document it names, and after it hands a document's evidence to the run and keeps the
receipt of an archive read's source check.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from inqtrix.agents.context_sources import SOURCE_COVERAGE, SOURCE_RECEIPT
from inqtrix.agents.control_memory import MemoryAgentControlStore
from inqtrix.agents.kernel.deps import KernelDeps, set_kernel_deps
from inqtrix.agents.work_profiles import resolve_work_profile
from inqtrix.harness.contracts.sources import ArchiveWindow
from inqtrix.settings import AgentPlatformSettings
from tests._catalog import bound_kernel_tools, kernel_segment
from tests.agents._agent_helpers import VisibleRuns

pytest.importorskip("langchain")


def _deps(*, session_id: str = "sess_read") -> KernelDeps:
    deps = KernelDeps(
        run_id="run_reader", session_id=session_id, control=MemoryAgentControlStore(),
        platform=AgentPlatformSettings(), llm=None, model=None, reasoning_effort=None, timeout=1,
    )
    deps.run_service = SimpleNamespace(run_store=VisibleRuns("run_writer"))
    return deps


def _store_memo(deps: KernelDeps) -> None:
    asyncio.run(deps.control.upsert_artifact(
        run_id="run_writer", kind="memo", session_id="sess_read", title="Memo", status="ready",
        content_markdown="Die Frist endet am 9. Dezember [W1].", payload={}, updated_by="agent",
        artifact_id="art_memo", refs=[{"label": "W1", "url": "https://example.org/frist", "title": "Frist"}],
    ))


def _read(deps: KernelDeps, arguments: dict[str, Any], call_id: str = "call_read") -> Any:
    set_kernel_deps(kernel_segment(deps))
    try:
        tool = next(tool for tool in bound_kernel_tools() if tool.name == "read_canvas")
        return tool.invoke({"type": "tool_call", "name": "read_canvas", "id": call_id, "args": arguments})
    finally:
        set_kernel_deps(None)


def test_a_document_read_hands_its_evidence_to_the_run_without_gathering_it() -> None:
    """The document's labels stay citable, but its sources are not what this run found."""
    deps = _deps()
    _store_memo(deps)

    message = _read(deps, {"artifact_id": "art_memo"})

    assert message.status == "success"
    assert "Die Frist endet am 9. Dezember [W1]." in message.content
    (reference,) = deps.evidence_refs.values()
    assert reference["url"] == "https://example.org/frist"
    assert reference["reference_id"] not in deps.gathered_reference_ids
    assert [record["kind"] for record in message.artifact[SOURCE_COVERAGE]] == ["canvas"]
    assert SOURCE_RECEIPT in message.artifact


def test_reading_a_canvas_fails_with_the_texts_the_model_always_read() -> None:
    """An unknown document, range arguments on a document and a run without session keep their
    words, and now carry the failure status every generated tool gives a failure."""
    deps = _deps()

    missing = _read(deps, {"artifact_id": "art_missing"})
    ranged = _read(deps, {"artifact_id": "art_missing", "offset": 5}, "call_ranged")
    sessionless = _read(_deps(session_id=""), {"artifact_id": "art_memo"}, "call_sessionless")

    assert (missing.status, missing.content) == ("error", "Canvas document not found: art_missing.")
    assert (ranged.status, ranged.content) == (
        "error", "Tool error (canvas.read): range and catalogue parameters apply only to run archives.",
    )
    assert (sessionless.status, sessionless.content) == ("error", "Reading a canvas needs a session_id.")


def test_a_role_run_reads_its_own_archive_but_no_document_outside_its_handover() -> None:
    """A role re-reads only what its parent released; the run's own archive is its own offloaded output."""
    deps = _deps()
    _store_memo(deps)
    deps.work_profile = resolve_work_profile("review")
    asyncio.run(deps.control.put_context_archive(run_id=deps.run_id, title="Werkzeugergebnis", text="Archivtext"))

    foreign = _read(deps, {"artifact_id": "art_memo"})
    catalogue = _read(deps, {"artifact_id": deps.context_archive_prefix}, "call_catalogue")

    assert foreign.content.startswith("Tool blocked: This source is not part of your handover.")
    assert foreign.status == "error"
    assert not deps.evidence_refs
    assert catalogue.status == "success"
    assert catalogue.content.startswith("Run archive catalogue (oldest first).")
    assert "Werkzeugergebnis" in catalogue.content


class _CheckedSources:
    """A source service that reads one archive window and gives the receipt of its source check."""

    async def read_archive(self, artifact_id, context, *, offset, content_hash, max_chars):
        window = ArchiveWindow(
            source_id=artifact_id, title="Quelle", content_hash="hash_1", text="Archivtext", offset=0, end=10,
            total_chars=10, next_offset=None, fidelity="verbatim_captured_text",
        )
        return window, {"owner_origin_run_ids": ["run_origin"]}


def test_an_archive_read_keeps_the_receipt_of_its_source_check() -> None:
    """The run keeps what authorized the read, so a resumed segment checks the same sources again."""
    deps = _deps()
    deps.source_service = _CheckedSources()

    message = _read(deps, {"artifact_id": f"{deps.context_archive_prefix}_part"})

    assert message.status == "success"
    assert '"text":"Archivtext"' in message.content.replace(" ", "")
    assert deps.source_receipt().get("owner_origin_run_ids") == ["run_origin"]
    assert message.artifact[SOURCE_RECEIPT].get("owner_origin_run_ids") == ["run_origin"]
