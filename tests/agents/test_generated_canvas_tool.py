"""The canvas tool the model calls is generated from its operation and writes through the segment.

The kernel still checks a write before it starts; the operation writes the document over
the segment's artifact port, which carries the write fence of the run's claim, and reports
it on the run's event stream. A write of a superseded attempt never lands and never reads
as an ordinary tool text.
"""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("langchain")

from inqtrix.agents.kernel.deps import KernelDeps  # noqa: E402
from inqtrix.artifact_names import deliverable_artifact_id  # noqa: E402
from inqtrix.harness.contracts.events import ARTIFACT_CREATED_EVENT, EmittedEvent, EventOutcome  # noqa: E402
from inqtrix.harness.contracts.ports import RunAttemptFenced, ArtifactRecord  # noqa: E402
from inqtrix.settings import AgentPlatformSettings  # noqa: E402
from tests._catalog import catalog, kernel_tools  # noqa: E402
from tests._segments import SegmentsHost  # noqa: E402
from tests._process_loop import run_on_configured_loop, with_runtime

RUN_ID = "run_canvas_port"


class _DirectWritesRefused:
    """A control store the canvas must not write to directly: its writes go through the segment."""

    async def upsert_artifact(self, **kwargs: Any) -> Any:
        raise AssertionError("the canvas wrote past the segment's artifact port")


class _Documents:
    """An artifact port that keeps what is written, or refuses it as a superseded attempt."""

    def __init__(self, *, fenced: bool = False) -> None:
        self.fenced = fenced
        self.writes: list[dict[str, Any]] = []

    async def upsert(self, **write: Any) -> ArtifactRecord:
        if self.fenced:
            raise RunAttemptFenced(expected_attempt=1, current_attempt=2, status="running")
        self.writes.append(write)
        return ArtifactRecord(
            artifact_id=write["artifact_id"], run_id=RUN_ID, kind=write["kind"], session_id="session_canvas",
            title=write["title"], revision=1, content_markdown=write["content_markdown"],
        )

    async def get(self, artifact_id: str, *, require_revision: int | None = None) -> Any:
        raise AssertionError("a new document is not read")

    async def list_for_session(self) -> tuple[Any, ...]:
        return ()


class _Events:
    def __init__(self) -> None:
        self.emitted: list[tuple[str, dict[str, Any]]] = []

    def emit(self, event_type: str, data: Any) -> EmittedEvent:
        self.emitted.append((event_type, dict(data)))
        return EmittedEvent()

    async def flush(self) -> list[EventOutcome]:
        return []


def _canvas(documents: _Documents, events: _Events):
    registry = catalog()
    deps = KernelDeps(
        run_id=RUN_ID, session_id="session_canvas", control=_DirectWritesRefused(),
        platform=AgentPlatformSettings(), llm=None, model=None, reasoning_effort=None, timeout=1,
        plugin_registry=registry,
        execution=SegmentsHost().open(run_id=RUN_ID, session_id="session_canvas", artifacts=documents, events=events),
    )
    return deps, {tool.name: tool for tool in kernel_tools(registry)}["write_canvas"]


def _write(deps, tool):
    return run_on_configured_loop(tool.ainvoke(with_runtime({
        "type": "tool_call", "id": "call_canvas", "name": "write_canvas",
        "args": {"title": "Memo", "content_markdown": "# Entwurf"},
    }, deps.segment_context())))


def test_a_canvas_write_goes_through_the_segments_port_and_reports_its_document():
    documents, events = _Documents(), _Events()
    deps, tool = _canvas(documents, events)
    message = _write(deps, tool)

    artifact_id = deliverable_artifact_id(RUN_ID, "call_canvas")
    assert [(write["artifact_id"], write["kind"], write["expected_revision"]) for write in documents.writes] == [
        (artifact_id, "deliverable", 0),
    ]
    assert [(event_type, data["artifact_id"], data["revision"]) for event_type, data in events.emitted] == [
        (ARTIFACT_CREATED_EVENT, artifact_id, 1),
    ]
    assert (message.content, message.status) == (
        f"Canvas document 'Memo' created (artifact_id {artifact_id}, revision 1).", "success",
    )
    assert message.artifact == {"canvas_write": {"artifact_id": artifact_id, "from_revision": 0, "revision": 1}}


def test_a_superseded_attempt_writes_no_canvas_document_and_its_fence_passes_through():
    documents, events = _Documents(fenced=True), _Events()
    deps, tool = _canvas(documents, events)
    with pytest.raises(RunAttemptFenced):
        _write(deps, tool)

    assert (documents.writes, events.emitted) == ([], [])
