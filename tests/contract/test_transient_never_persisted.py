"""Progress never becomes a row of a run's log.

A segment's progress leaves through its publisher, over the live channel into the progress the channel keeps of
the run: the run's log gets the segment's durable events and none of its progress, also when something offers
progress to the segment's event port. The emitter refuses a transient type outright, so progress has one path.
"""

from __future__ import annotations

import asyncio
import contextlib

import pytest

from inqtrix.harness.contracts.events import PROGRESS_EVENT, TOOL_STARTED_EVENT
from inqtrix.harness.contracts.progress import ProgressUnit
from inqtrix.harness.events import EventCatalog, EventEmitter
from inqtrix.runs import live_channel
from inqtrix.runs.live_channel import LocalLiveChannel
from tests.harness.progress_probe import loop_turns
from tests.runs.progress_segment import end_segment, memory_store, open_segment


@pytest.mark.asyncio
async def test_a_segments_progress_reaches_the_live_channel_and_never_the_runs_log(monkeypatch) -> None:
    channel = LocalLiveChannel()
    monkeypatch.setattr(live_channel, "_active", channel)
    store = memory_store()
    kept: list[dict] = []
    ended = asyncio.Event()

    async def work(handle) -> None:
        ctx = (await open_segment(store, handle)).context
        with ctx.progress.bind("invocation", "call_1", operation_id="documents.analyze") as call:
            call.update(stage="read", done=1, total=4, unit=ProgressUnit.WINDOW)
            ctx.events.emit(TOOL_STARTED_EVENT, {"invocation_id": "call_1", "tool": "analyze_document"})
            # Progress offered to the event port is refused, never written.
            with contextlib.suppress(ValueError):
                ctx.events.emit(PROGRESS_EVENT, {"scope": "invocation", "scope_id": "call_1", "seq": 9})
            await ctx.events.flush()
            await loop_turns()
            kept.append(await channel.read_progress("default", handle.run_id))
        await end_segment(handle)
        ended.set()

    run = store.submit(mode="research", workflow_contract=1, question="q", stack_name="default", work=work)
    try:
        await asyncio.wait_for(ended.wait(), 5.0)
        log = (await store.asubscribe(run["run_id"], stream=False)).replay
    finally:
        await store.aclose()

    types = [row["type"] for row in log]
    assert TOOL_STARTED_EVENT in types
    assert PROGRESS_EVENT not in types, "a progress frame became a row of the run's log"
    (frame,) = kept[0].values()
    assert (frame["type"], frame["data"]["scope_id"], frame["data"]["done"]) == (PROGRESS_EVENT, "call_1", 1)
    assert "sequence" not in frame
    assert await channel.read_progress("default", run["run_id"]) == {}, "the ended run kept its progress"


def test_the_emitter_refuses_a_transient_type() -> None:
    async def never_flushed(events):
        raise AssertionError("a refused event is never written")

    emitter = EventEmitter(never_flushed, EventCatalog.build([]), segment_id="seg_1", attempt=1)

    with pytest.raises(ValueError):
        emitter.emit(PROGRESS_EVENT, {"scope": "run", "scope_id": "model_turn", "seq": 1})


def test_an_answer_frame_is_transient_and_never_enters_the_runs_log() -> None:
    """The answer as the model writes it leaves over the live channel alone: the catalog names its type transient,
    and the emitter refuses it as such."""
    from inqtrix.harness.contracts.events import ANSWER_DELTA_EVENT, AnswerDeltaPayload, Durability, MessageRef

    async def never_flushed(events):
        raise AssertionError("a refused event is never written")

    catalog = EventCatalog.build([])
    emitter = EventEmitter(never_flushed, catalog, segment_id="seg_1", attempt=1)
    frame = AnswerDeltaPayload(
        message=MessageRef(message_id="msg_000000000001_1_3", attempt=1),
        ordinal=0, offset=0, delta="Die ", after_sequence=4, received_at=1.0,
    )

    assert catalog.spec(ANSWER_DELTA_EVENT).durability is Durability.TRANSIENT
    with pytest.raises(ValueError, match="transient"):
        emitter.emit(ANSWER_DELTA_EVENT, frame.model_dump(mode="json"))
