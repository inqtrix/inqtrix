"""A run of the in-memory store whose segment opens as a kernel segment does, its progress on the process's channel.

The store's dispatch is the claim: it names the run's progress route on the handle. The segment opens through the
host's opener, which starts the publisher the route names over the live channel the test makes active, and ends
as the run service's frame ends it: the terminal write, the last events, the last progress.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from inqtrix.agents.control_memory import MemoryAgentControlStore
from inqtrix.harness.events import EventCatalog
from inqtrix.runs.memory_store import RunStore
from inqtrix.services.execution_context import OpenedSegment, SegmentOpener, segment_binding

REQUEST = SimpleNamespace(session_id=None, knowledge_filters={}, skill_revisions={}, document_id=None)
"""The admitted request of a segment that pins nothing."""


class _Authority:
    """The authority probe of a run nobody revokes."""

    async def acheck(self) -> None:
        return None

    def note_loaded_skills(self, revisions: Any) -> None:
        del revisions


def memory_store() -> RunStore:
    """A store with room for a parent and its children at once."""
    return RunStore(max_concurrent=4, max_queue_size=4, completed_ttl_seconds=60, event_buffer_size=200)


async def open_segment(store: RunStore, handle: Any) -> OpenedSegment:
    """The segment *handle* runs, opened as the kernel opens its own: with the publisher its claim's route names."""
    binding = segment_binding(handle, _Authority())  # type: ignore[arg-type]
    context = SimpleNamespace(
        principal=None,
        run_id=handle.run_id,
        workspace_id=None,
        stack_name="",
        cancel_token=handle.cancel_event,
        segment=binding,
    )
    opener = SegmentOpener(
        control_store=MemoryAgentControlStore(),
        run_store=store,
        permissions=None,
        event_catalog=EventCatalog.build([]),
    )
    return await opener.aopen(context, REQUEST)  # type: ignore[arg-type]


async def end_segment(handle: Any) -> None:
    """The end of the run's segment as the frame writes it: the terminal, then the last events and the last progress."""
    await handle.complete({})
    await handle.closing.events.aclose()
    await handle.closing.progress(handle.terminal_landed)
