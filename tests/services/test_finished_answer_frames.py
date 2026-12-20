"""A run without model turns sends its finished answer as the frames of one message, and its log keeps none of its text.

A research, knowledge or direct run publishes its answer between ``inqtrix.answer.started`` and
``inqtrix.answer.ready``: the text goes as transient frames of the run's live answer stream, in bundles, the frames
follow the stored start, and the last one says that the turn ended with the answer. The run's log keeps the bracket
and no row of the text. So over a channel of the process and over Valkey alike; an incognito run's frames leave only
over a channel that keeps nothing on disk; without a channel the answer is published all the same.

The end of the run lets its answer stream run out 60 seconds later. A viewer that followed the run gets the frames
where they belong, also where its tail reads them only after the run ended; a stream that connects after the end
gets the stored rows and no frame, since the stream of a finished run ends with its replay.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import fakeredis
import pytest

from inqtrix.harness.contracts.events import ANSWER_DELTA_EVENT, ANSWER_READY_EVENT, ANSWER_STARTED_EVENT
from inqtrix.harness.contracts.results import RunResult
from inqtrix.runs import live_channel, live_channel_valkey
from inqtrix.runs.live_channel import LocalLiveChannel
from inqtrix.runs.live_channel_valkey import ValkeyLiveChannel
from inqtrix.services.execution_context import segment_binding
from inqtrix.services.run_service import execute_run_request
from tests._workflows import workflow_of
from tests.runs.progress_segment import memory_store

MARKER = "MARKE41"
ANSWER = "\n\n".join(
    f"Absatz {index}: Die Prüfung der Verträge ergab {MARKER} für Größe und Maß [W{index}]." for index in range(1, 21)
)
"""A finished answer of several bundles, with multi-byte characters, citation labels and a word no other row holds."""
BUNDLE_BYTES = 512
QUESTION = "Was ergab die Prüfung?"
TENANT = "default"
"""The tenant the memory store keys a run's viewers under, and so its answer stream."""


class _LocalChannel(LocalLiveChannel):
    """The channel of one process, on a clock the test sets: it keeps each bundle it took and counts the frames its
    reads returned; it may answer as one that keeps a copy on disk."""

    def __init__(self, *, on_disk: bool = False) -> None:
        self.now = 1_000.0
        super().__init__(clock=lambda: self.now)
        self.on_disk = on_disk
        self.bundles: list[tuple[str, str, list[dict[str, Any]], bool]] = []
        self.frames_read = 0

    async def keeps_nothing_on_disk(self) -> bool:
        return not self.on_disk

    async def append_answer(self, tenant_id, run_id, frames, *, begins):
        self.bundles.append((tenant_id, run_id, [dict(frame) for frame in frames], begins))
        await super().append_answer(tenant_id, run_id, frames, begins=begins)

    async def read_answer(self, tenant_id, run_id, after=None):
        read = await super().read_answer(tenant_id, run_id, after)
        self.frames_read += len(read)
        return read

    async def assert_runs_out(self, run_id: str) -> None:
        """The ended run's stream still holds its frames, and the first access 60 seconds after the end drops it."""
        assert await super().read_answer(TENANT, run_id), "the end of the run removed its answer stream at once"
        self.now += 60.1
        assert await super().read_answer(TENANT, run_id) == [], "the answer stream outlived its run by more than 60 s"


class _ValkeyChannel(ValkeyLiveChannel):
    """The channel over a fake Valkey: it keeps each bundle it took and counts the frames its reads returned;
    ``CONFIG GET`` answers as a Valkey that keeps nothing on disk, or as one that writes an append-only file and
    snapshots."""

    def __init__(self, *, on_disk: bool = False) -> None:
        self.fake = fakeredis.FakeAsyncValkey(server=fakeredis.FakeServer(), decode_responses=True)

        async def config_get(pattern: str) -> dict[str, str]:
            settings = {"appendonly": "yes", "save": "3600 1"} if on_disk else {"appendonly": "no", "save": ""}
            return {pattern: settings[pattern]}

        self.fake.config_get = config_get
        super().__init__(client=self.fake)
        self.bundles: list[tuple[str, str, list[dict[str, Any]], bool]] = []
        self.frames_read = 0

    async def append_answer(self, tenant_id, run_id, frames, *, begins):
        self.bundles.append((tenant_id, run_id, [dict(frame) for frame in frames], begins))
        await super().append_answer(tenant_id, run_id, frames, begins=begins)

    async def read_answer(self, tenant_id, run_id, after=None):
        read = await super().read_answer(tenant_id, run_id, after)
        self.frames_read += len(read)
        return read

    async def assert_runs_out(self, run_id: str) -> None:
        """The ended run's stream still holds its frames, with at most 60 seconds left to live."""
        assert await super().read_answer(TENANT, run_id), "the end of the run removed its answer stream at once"
        left = await self.fake.ttl(f"inqtrix:answer:{TENANT}:{run_id}")
        assert 50 < left <= 60, f"the end of the run left its answer stream {left} s to live, not 60"


CHANNELS = {"local": _LocalChannel, "valkey": _ValkeyChannel}


class _Knowledge:
    """A knowledge engine that has its answer at once."""

    def run(self, request: Any, *, runtime: Any, context: Any) -> RunResult:
        del request, runtime, context
        return RunResult(answer=ANSWER, raw={"answer": ANSWER, "usage": {}, "result_state": {}})


class _Authority:
    """The authority probe of a run nobody revokes."""

    async def acheck(self) -> None:
        return None

    def note_loaded_skills(self, revisions: Any) -> None:
        del revisions


def _submit(store: Any, *, incognito: bool = False, first: Callable[[], Awaitable[Any]] | None = None) -> tuple[str, asyncio.Event]:
    """Submit a knowledge run to the memory store, executed by the run service as a dispatch executes it, once *first*
    returned: its id, and the event its end sets."""
    done = asyncio.Event()

    async def work(handle: Any) -> None:
        try:
            if first is not None:
                await first()
            await execute_run_request(
                handle,
                workflow=workflow_of(_Knowledge(), "knowledge"),
                run_request=SimpleNamespace(mode="knowledge", question=QUESTION),
                resolved=SimpleNamespace(
                    providers=SimpleNamespace(), strategies=SimpleNamespace(), agent_settings=SimpleNamespace()
                ),
                runtime=SimpleNamespace(settings=SimpleNamespace(quota=SimpleNamespace(max_tokens_per_run=0))),
                principal=None,
                segment=segment_binding(handle, _Authority()),  # type: ignore[arg-type]
            )
        finally:
            done.set()

    run = store.submit(
        mode="knowledge",
        workflow_contract=1,
        question=QUESTION,
        stack_name="default",
        work=work,
        request_payload={"question": QUESTION, "body": {"mode": "knowledge", **({"incognito": True} if incognito else {})}},
    )
    return run["run_id"], done


async def _knowledge_run(*, incognito: bool = False) -> tuple[str, list[dict[str, Any]]]:
    """A knowledge run of the memory store, to its end: its id and its log."""
    store = memory_store()
    run_id, done = _submit(store, incognito=incognito)
    try:
        await asyncio.wait_for(done.wait(), 5.0)
        log = (await store.asubscribe(run_id, stream=False)).replay
    finally:
        await store.aclose()
    return run_id, log


async def _until(holds: Callable[[], bool], what: str) -> None:
    """Yield to the loop until *holds* is true, for five seconds at most."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5.0
    while not holds():
        assert loop.time() < deadline, f"never happened: {what}"
        await asyncio.sleep(0.01)


def _frames(channel: _LocalChannel | _ValkeyChannel, run_id: str) -> list[dict[str, Any]]:
    """The frames the channel took into the answer stream of *run_id*, in order, each with its envelope."""
    return [frame for _tenant, run, frames, _begins in channel.bundles if run == run_id for frame in frames]


def _no_row_holds_the_text(log: list[dict[str, Any]]) -> None:
    holding = [row["type"] for row in log if MARKER in json.dumps(row["data"], ensure_ascii=False)]
    assert holding == [], f"rows of the run's log hold the answer's text: {holding}"
    types = [row["type"] for row in log]
    assert types.index(ANSWER_READY_EVENT) == types.index(ANSWER_STARTED_EVENT) + 1, (
        f"a row stands inside the publication's bracket: {types}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(CHANNELS))
async def test_a_knowledge_run_sends_its_finished_text_as_frames_and_its_log_keeps_none_of_it(monkeypatch, kind):
    channel = CHANNELS[kind]()
    monkeypatch.setattr(live_channel, "_active", channel)

    run_id, log = await _knowledge_run()

    _no_row_holds_the_text(log)
    started = next(row for row in log if row["type"] == ANSWER_STARTED_EVENT)
    ready = next(row for row in log if row["type"] == ANSWER_READY_EVENT)
    assert ready["data"]["bytes"] == len(ANSWER.encode("utf-8"))
    frames = _frames(channel, run_id)
    data = [frame["data"] for frame in frames]
    assert "".join(item["delta"] for item in data) == ANSWER
    assert {(frame["type"], frame["run_id"], frame["segment_id"]) for frame in frames} == {
        ("inqtrix.answer.delta", run_id, f"seg_{run_id.removeprefix('run_')[-20:]}_1"),
    }
    assert {(item["message"]["message_id"], item["message"]["attempt"]) for item in data} == {
        (f"msg_{run_id[-12:]}_1_final", 1),
    }
    assert [item["ordinal"] for item in data] == list(range(len(data)))
    assert [item["offset"] for item in data] == [
        len("".join(earlier["delta"] for earlier in data[:index]).encode("utf-8")) for index in range(len(data))
    ]
    assert len(data) > 1 and all(len(item["delta"].encode("utf-8")) >= BUNDLE_BYTES for item in data[:-1])
    assert [item["turn_outcome"] for item in data] == [None] * (len(data) - 1) + ["answer"]
    assert {item["after_sequence"] for item in data} == {started["sequence"]}
    assert [begins for _tenant, run, _frames, begins in channel.bundles if run == run_id][:1] == [True]
    await channel.assert_runs_out(run_id)


@pytest.mark.asyncio
async def test_a_run_published_again_after_a_takeover_sends_a_later_attempt_of_its_message(monkeypatch):
    """A worker that took the run over runs its segment again under the next claim attempt and publishes the answer
    anew: its frames are a later attempt of the same message, so they take the place of the earlier execution's."""
    from inqtrix.harness.contracts.segments import ProgressRoute, SegmentBinding
    from tests._segment_frame import TimelineHandle

    channel = _LocalChannel()
    monkeypatch.setattr(live_channel, "_active", channel)

    class _Handle(TimelineHandle):
        """A handle that sends the finished text after the stored start of the publication, as the store's does."""

        async def emit_answer(self, answer: str, *, send_text: Any = None, **_kwargs: Any) -> None:
            await super().emit_answer(answer)
            if send_text is not None:
                await send_text(1)

    async def authority() -> None:
        return None

    for claim in (1, 2):
        await execute_run_request(
            _Handle([]),
            workflow=workflow_of(_Knowledge(), "knowledge"),
            run_request=SimpleNamespace(mode="knowledge", question=QUESTION),
            resolved=SimpleNamespace(
                providers=SimpleNamespace(), strategies=SimpleNamespace(), agent_settings=SimpleNamespace()
            ),
            runtime=SimpleNamespace(settings=SimpleNamespace(quota=SimpleNamespace(max_tokens_per_run=0))),
            principal=None,
            segment=SegmentBinding(
                segment_id="seg_closing_1", attempt=claim, fence_attempt=claim, authority=authority,
                note_loaded_skills=lambda _revisions: None, progress_route=ProgressRoute(tenant_id=TENANT),
            ),
        )

    messages = [frame["data"]["message"] for frame in _frames(channel, TimelineHandle.run_id)]
    first, last = messages[0], messages[-1]
    assert last["message_id"] == first["message_id"], "the answer published again became another message"
    assert last["attempt"] > first["attempt"], f"attempt {last['attempt']} after the takeover is no later one"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(CHANNELS))
async def test_a_viewer_that_followed_the_run_gets_its_finished_frames_between_start_and_ready(monkeypatch, kind):
    """The viewer joined while the run ran; its tail reads the finished answer's frames once their wake reached it,
    here after the run ended. The end let the stream run out later instead of removing it, so the frames reach the
    viewer where they belong: after ``inqtrix.answer.started``, which they follow, and before
    ``inqtrix.answer.ready``. A stream that connects after the end gets the stored rows and no frame, although the
    channel still keeps them: the stream of a finished run ends with its replay."""
    monkeypatch.setattr(live_channel_valkey, "READ_BLOCK_MS", 50)
    channel = CHANNELS[kind]()
    monkeypatch.setattr(live_channel, "_active", channel)
    store = memory_store()
    store.tail.follow(channel, progress=channel, answers=channel)
    if isinstance(channel, ValkeyLiveChannel):
        channel.start()
        await _until(lambda: channel.reading, "the reader of the wakes reads")
    joined = asyncio.Event()
    run_id, done = _submit(store, first=joined.wait)
    try:
        subscription = await store.asubscribe(run_id)
        joined.set()
        await asyncio.wait_for(done.wait(), 5.0)
        await _until(lambda: channel.frames_read > 0, "the viewer's tail read the finished answer's frames")
        delivered = [subscription.link(row) for row in subscription.replay]
        while (frame := await subscription.next_frame(0.5)) is not None:
            delivered.append(frame)
        subscription.close()
        reconnect = await store.asubscribe(run_id)
        late = [*reconnect.replay, *([frame] if (frame := await reconnect.next_frame(0.2)) is not None else [])]
        reconnect.close()
        kept = await channel.read_answer(TENANT, run_id)
    finally:
        await store.aclose()
        if isinstance(channel, ValkeyLiveChannel):
            await channel.aclose()

    sent = _frames(channel, run_id)
    assert [frame["type"] for frame in delivered] == [
        "inqtrix.run.queued",
        "inqtrix.run.started",
        ANSWER_STARTED_EVENT,
        *[ANSWER_DELTA_EVENT] * len(sent),
        ANSWER_READY_EVENT,
        "inqtrix.run.completed",
    ]
    assert "".join(frame["data"]["delta"] for frame in delivered if frame["type"] == ANSWER_DELTA_EVENT) == ANSWER
    assert len(kept) == len(sent), "the channel no longer keeps the ended run's frames"
    assert [row["type"] for row in late] == [frame["type"] for frame in delivered if frame["type"] != ANSWER_DELTA_EVENT], (
        "a stream that connected after the end got another thing than the stored rows"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(CHANNELS))
@pytest.mark.parametrize(("on_disk", "sent"), [(False, True), (True, False)], ids=["nothing-on-disk", "copy-on-disk"])
async def test_an_incognito_knowledge_run_sends_its_text_only_over_a_channel_that_keeps_nothing_on_disk(
    monkeypatch, kind, on_disk, sent
):
    channel = CHANNELS[kind](on_disk=on_disk)
    monkeypatch.setattr(live_channel, "_active", channel)

    run_id, log = await _knowledge_run(incognito=True)

    _no_row_holds_the_text(log)
    assert bool(_frames(channel, run_id)) is sent
    assert "".join(frame["data"]["delta"] for frame in _frames(channel, run_id)) == (ANSWER if sent else "")


@pytest.mark.asyncio
async def test_without_a_live_channel_the_answer_is_published_all_the_same(monkeypatch):
    monkeypatch.setattr(live_channel, "_active", None)

    _run_id, log = await _knowledge_run()

    _no_row_holds_the_text(log)
    ready = next(row for row in log if row["type"] == ANSWER_READY_EVENT)
    assert (ready["data"]["status"], ready["data"]["bytes"]) == ("ready", len(ANSWER.encode("utf-8")))
