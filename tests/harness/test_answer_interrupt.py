"""A stop mid-sentence keeps the text written so far as the run's interrupted answer, once.

The segment's answer writer holds the guarded text of the message it was writing; the run's frame takes it
after the open calls and before the spend is booked, and the publisher keeps it as an ``interrupted``
revision of the run's answer with its artifact signal, although the stop is requested. A complete answer
wins: where a draft or the published answer stands, nothing is written. A stop before the first word writes
nothing; a second stop during the closing work takes nothing away; a write that fails leaves a warning and
the run's end.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

import pytest

from inqtrix.agents.control_memory import MemoryAgentControlStore
from inqtrix.harness.contracts.events import ARTIFACT_CREATED_EVENT, ARTIFACT_UPDATED_EVENT, MessageRef
from inqtrix.harness.contracts.segments import SegmentBinding
from inqtrix.runs.shared import answer_artifact_id
from inqtrix.services.agent_answer_publisher import AgentAnswerPublisher
from inqtrix.services.run_service import execute_run_request
from tests._segment_frame import TimelineBody, TimelineHandle, TimelineQuota
from tests._workflows import workflow_of

ARTIFACT_SIGNALS = (ARTIFACT_CREATED_EVENT, ARTIFACT_UPDATED_EVENT)
STOPPED_END = ["quota:10", "outcome:cancelled", "cancel:client_requested_cancel"]


class _Outlet:
    """A live channel that takes every bundle."""

    async def send(self, frames: Sequence[Any], begins: bool) -> None:
        return None

    async def durable_sequence(self) -> int:
        return 0


class _Handle(TimelineHandle):
    """A run handle that writes its events into the timeline, as a segment's events reach the run's log; with
    *at_end* it reads the run's state where the run's terminal event is written."""

    publication_fence_attempt = None

    def __init__(self, timeline: list[str], *, at_end: Any = None) -> None:
        super().__init__(timeline)
        self.events: list[tuple[str, dict[str, Any]]] = []
        self._at_end = at_end
        self.read_at_end: Any = None

    async def aemit(self, event_type: str, payload: Any = None) -> None:
        self.events.append((event_type, dict(payload or {})))
        self.timeline.append(event_type)

    async def cancel(self, reason: str = "cancelled") -> None:
        if self._at_end is not None:
            self.read_at_end = await self._at_end(self)
        await super().cancel(reason)


class _WritingBody(TimelineBody):
    """A body whose model turn wrote *parts* of its answer through the segment's answer writer, then waits in the
    turn until the run is stopped; the writer leaves its text for the segment's end, as the kernel's does."""

    def __init__(self, timeline: list[str], parts: Sequence[str]) -> None:
        super().__init__(timeline)
        self.parts = list(parts)
        self.started = asyncio.Event()

    async def run(self, _request: Any, *, runtime: Any, context: Any) -> Any:
        from inqtrix.harness.answer_stream import AnswerStreamWriter

        del runtime
        await self.leave_closing(context)
        writer = AnswerStreamWriter(_Outlet(), hold_back=lambda text: 0, guard=lambda text: text)
        context.segment.closing.stopped_answer = writer.abort
        if self.parts:
            await writer.begin(MessageRef(message_id="msg_0000_closing_1_2", attempt=1))
            for part in self.parts:
                writer.stream_answer_text(part)
        self.started.set()
        await asyncio.Event().wait()


def _binding() -> SegmentBinding:
    async def authority() -> None:
        return None

    return SegmentBinding(
        segment_id="seg_closing", attempt=1, fence_attempt=None,
        authority=authority, note_loaded_skills=lambda _revisions: None,
    )


async def _stopped(
    store: Any, parts: Sequence[str], *, while_closing: Any = None, at_end: Any = None
) -> tuple[_Handle, list[str]]:
    """The timeline of a run whose turn wrote *parts* and was then stopped; *while_closing* runs with the run's
    handle inside the stopped answer's write, before it writes, and *at_end* where the run's terminal event is
    written."""
    timeline: list[str] = []
    handle = _Handle(timeline, at_end=at_end)
    body = _WritingBody(timeline, parts)
    if while_closing is not None:
        store = _SlowStore(store, lambda: while_closing(handle))
    frame = asyncio.ensure_future(
        execute_run_request(
            handle,
            workflow=workflow_of(body, "agent_kernel"),
            run_request=SimpleNamespace(mode="agent_kernel", question="Wie hoch sind die Zölle?", ui_language="de"),
            resolved=SimpleNamespace(
                providers=SimpleNamespace(), strategies=SimpleNamespace(), agent_settings=SimpleNamespace()
            ),
            runtime=SimpleNamespace(settings=SimpleNamespace(quota=SimpleNamespace(max_tokens_per_run=0))),
            principal=None,
            quota_service=TimelineQuota(timeline),
            segment=_binding(),
            answer_publisher=AgentAnswerPublisher(store),
        )
    )
    await asyncio.wait_for(body.started.wait(), 2)
    await asyncio.to_thread(handle.cancel_event.set)
    await asyncio.wait_for(frame, 3)
    return handle, timeline


class _SlowStore:
    """A control store whose write of the stopped answer first awaits *during*."""

    def __init__(self, store: Any, during: Any) -> None:
        self._store = store
        self._during = during

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)

    async def keep_interrupted_answer(self, **kwargs: Any) -> Any:
        await self._during()
        return await self._store.keep_interrupted_answer(**kwargs)


async def _revisions(store: MemoryAgentControlStore, run_id: str) -> list[tuple[int, str, str]]:
    artifact_id = answer_artifact_id(run_id)
    try:
        _artifact, rows = await store.get_artifact(run_id, artifact_id)
    except Exception:  # noqa: BLE001 - no answer artifact at all
        return []
    texts = []
    for row in sorted(rows, key=lambda row: row.revision):
        body, _rows = await store.get_artifact(run_id, artifact_id, revision=row.revision)
        texts.append((row.revision, row.status, body.content_markdown))
    return texts


@pytest.mark.asyncio
async def test_a_stop_mid_sentence_keeps_the_text_as_the_runs_interrupted_answer() -> None:
    store = MemoryAgentControlStore()

    handle, timeline = await _stopped(store, ["Die Zölle ", "steigen um"])

    assert await _revisions(store, handle.run_id) == [(1, "interrupted", "Die Zölle steigen um")]
    signals = [payload for kind, payload in handle.events if kind in ARTIFACT_SIGNALS]
    assert [(signal["artifact_id"], signal["revision"]) for signal in signals] == [(answer_artifact_id(handle.run_id), 1)]
    assert timeline[:2] == ["open_calls", ARTIFACT_CREATED_EVENT]
    assert timeline[2:5] == STOPPED_END


@pytest.mark.asyncio
async def test_a_reader_at_the_runs_end_finds_the_text_a_stop_cut_off() -> None:
    """A reader that reads the run's answer when the run's terminal event arrives, as a client does, finds the text
    the stop cut off: the stop's write released the answer, whose current revision is ``interrupted``, and its signal
    says so. No later step of the run releases it and signals that, since the run's log ends with its terminal
    event."""
    store = MemoryAgentControlStore()

    async def read_answer(handle: _Handle) -> tuple[str, str, str]:
        artifact, rows = await store.get_artifact(handle.run_id, answer_artifact_id(handle.run_id))
        current = next(row for row in rows if row.revision == artifact.revision)
        return artifact.status, current.status, artifact.content_markdown

    handle, _timeline = await _stopped(store, ["Die Zölle ", "steigen um"], at_end=read_answer)

    signals = [payload["status"] for kind, payload in handle.events if kind in ARTIFACT_SIGNALS]
    assert handle.read_at_end == ("ready", "interrupted", "Die Zölle steigen um")
    assert signals == ["ready"]


@pytest.mark.asyncio
@pytest.mark.parametrize("complete", ["draft", "ready"])
async def test_a_complete_answer_wins_over_the_text_a_stop_cut_off(complete: str) -> None:
    store = MemoryAgentControlStore()
    run_id = _Handle([]).run_id
    common = dict(
        run_id=run_id, kind="answer", session_id=None, title="Antwort", payload={}, refs=[], updated_by="agent",
        artifact_id=answer_artifact_id(run_id),
    )
    if complete == "draft":
        await store.upsert_artifact(
            **common, status="writing", content_markdown="Der Entwurf.", expected_revision=0, revision_status="draft"
        )
    else:
        await store.upsert_artifact(**common, status="writing", content_markdown="", expected_revision=0)
        await store.upsert_artifact(**common, status="ready", content_markdown="Die Antwort.", expected_revision=1)
    before = await _revisions(store, run_id)

    handle, timeline = await _stopped(store, ["Die Zölle ", "steigen um"])

    assert await _revisions(store, run_id) == before
    assert not [kind for kind, _payload in handle.events if kind in ARTIFACT_SIGNALS]
    assert timeline[:4] == ["open_calls", *STOPPED_END]


@pytest.mark.asyncio
async def test_a_stop_before_the_first_word_writes_no_revision() -> None:
    store = MemoryAgentControlStore()

    handle, timeline = await _stopped(store, [])

    assert await _revisions(store, handle.run_id) == []
    assert timeline[:4] == ["open_calls", *STOPPED_END]


@pytest.mark.asyncio
async def test_a_second_stop_during_the_closing_work_takes_nothing_away() -> None:
    """The text leaves the stopped body for the frame, which writes it: a second stop, or a second cancel of the
    body, finds nothing left to cut."""
    store = MemoryAgentControlStore()
    seconds: list[str] = []

    async def second_stop(handle: _Handle) -> None:
        handle.cancel_event.set()
        for task in asyncio.all_tasks():
            if task.get_name().startswith("inqtrix-run-body-") and not task.done():
                seconds.append(task.get_name())
                task.cancel()
        await asyncio.sleep(0.05)

    handle, timeline = await _stopped(store, ["Die Zölle ", "steigen um"], while_closing=second_stop)

    assert seconds == [], "the stopped answer was written while the stopped body still ran"
    assert await _revisions(store, handle.run_id) == [(1, "interrupted", "Die Zölle steigen um")]
    assert timeline[2:5] == STOPPED_END


@pytest.mark.asyncio
async def test_a_failed_write_of_the_stopped_answer_warns_and_still_ends_the_run(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def fail(handle: _Handle) -> None:
        raise ConnectionError("the control store is gone")

    with caplog.at_level(logging.WARNING, logger="inqtrix.services.run_service"):
        handle, timeline = await _stopped(MemoryAgentControlStore(), ["Die Zölle "], while_closing=fail)

    assert timeline[:4] == ["open_calls", *STOPPED_END]
    assert any("stopped_answer" in record.getMessage() for record in caplog.records)
