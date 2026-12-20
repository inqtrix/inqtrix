"""A commit wakes the viewers of every run it wrote: after it landed, the parent of a projection too, with nothing of the rows.

``append_events`` registers one hook per transaction; the hook hands the live channel of the process a wake
per run the transaction wrote, the highest sequence and nothing else, once the commit landed. The one place
the indexing store writes a job's events registers the same hook. A tail woken before the commit would read
nothing. Waking is best effort: a channel that fails or hangs costs a warning, never the write.

The progress a channel keeps of a run holds each scope under its origin run: the model turn of a child in its
parent's progress never takes the place of the parent's own.

The answer stream a channel keeps of a run behaves alike in both twins, the channel of one process and the one
over Valkey. It holds the newest attempt of the run's newest message, in order: a new attempt, a new message
and the first bundle of a worker that took the run over each take the place of all before them. A reader that
keeps the id of the last entry it read gets what came after it, a new attempt from its first frame. A child's
answer stays in its own stream and wakes its own run alone, while its progress reaches its parent; and the end
of the run lets the stream run out 60 seconds later, so a viewer that followed the run still reads the frames that
came just before the end.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any, NamedTuple

import fakeredis
import pytest
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy.sql.dml import Update
from sqlalchemy.sql.selectable import Select

from inqtrix.harness.contracts.events import PendingEvent
from inqtrix.harness.contracts.progress import ProgressPayload
from inqtrix.runs import live_channel
from inqtrix.runs.event_sink import LockedRunPath, append_events
from inqtrix.runs.indexing_postgres import PostgresIndexingJobStore
from inqtrix.runs.live_channel import LocalLiveChannel, Wake, answer_sender, progress_sender
from inqtrix.runs.live_channel_valkey import WAKE_STREAM, ValkeyLiveChannel

CHILD = SimpleNamespace(
    event_seq=7,
    tenant_id="default",
    kind="agent_child",
    parent_run_id="run_parent",
    request_payload={"body": {"parent_task_id": "task-1"}},
    attempt=1,
    snapshot={},
)
PARENT = SimpleNamespace(
    event_seq=12,
    tenant_id="default",
    kind="agent",
    parent_run_id=None,
    request_payload={},
    attempt=1,
    snapshot={},
)
SECRET = "Vertrauliche Zeile"


class _Answer:
    def __init__(self, row: Any = None, scalar: Any = None) -> None:
        self._row, self._scalar = row, scalar

    def one(self) -> Any:
        return self._row

    def scalar_one(self) -> Any:
        return self._row

    def scalar_one_or_none(self) -> Any:
        return self._scalar


class _Session:
    """What ``append_events`` reads of an open transaction: its statements, answered in order, and the
    session whose commit runs the hooks."""

    def __init__(self, *allocations: SimpleNamespace) -> None:
        self.sync_session = Session()
        self._allocations = list(allocations)

    async def execute(self, statement: Any) -> _Answer:
        if isinstance(statement, Update) and statement._returning:  # noqa: SLF001 - the sequence allocation
            return _Answer(row=self._allocations.pop(0))
        if isinstance(statement, Select):
            return _Answer(scalar="running")
        return _Answer()


class _Channel:
    def __init__(self, failure: BaseException | None = None, *, hangs: bool = False) -> None:
        self.wakes: list[Wake] = []
        self.called = asyncio.Event()
        self._failure = failure
        self._hangs = hangs

    def listen(self, listener: Any) -> None:
        raise AssertionError("a test channel has no listeners")

    async def publish(self, wakes: Any) -> None:
        self.wakes.extend(wakes)
        self.called.set()
        if self._failure is not None:
            raise self._failure
        if self._hangs:
            await asyncio.Event().wait()


@pytest.fixture
def channel(monkeypatch: pytest.MonkeyPatch) -> _Channel:
    recorded = _Channel()
    monkeypatch.setattr(live_channel, "_active", recorded)
    return recorded


async def _child_event_written(session: _Session) -> dict[str, int]:
    return await append_events(
        session,
        LockedRunPath.of_written_run("run_child"),
        [PendingEvent("inqtrix.progress.message", {"message": SECRET})],
        status="running",
        project=True,
    )


async def _turns() -> None:
    """Let every task that is ready run, more than once."""
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_a_commit_wakes_the_written_run_and_the_parent_of_its_projection_after_it_landed(channel) -> None:
    session = _Session(CHILD, PARENT)

    written = await _child_event_written(session)
    await _turns()
    assert channel.wakes == [], "a wake left before the commit: the tail would read no row"

    session.sync_session.commit()
    await asyncio.wait_for(channel.called.wait(), 2.0)

    assert written == {"run_child": 7, "run_parent": 12}
    assert sorted(channel.wakes) == [Wake("default", "run_child", 7), Wake("default", "run_parent", 12)]


@pytest.mark.asyncio
async def test_a_rolled_back_transaction_wakes_nobody(channel) -> None:
    session = _Session(CHILD, PARENT)

    await _child_event_written(session)
    session.sync_session.rollback()
    await _turns()

    assert channel.wakes == []


@pytest.mark.asyncio
async def test_a_job_event_wakes_its_viewers_once_its_commit_landed_and_a_rollback_wakes_nobody(channel) -> None:
    committed, rolled_back = _Session(5), _Session(9)
    for session in (committed, rolled_back):
        # The one place the indexing store writes a job's events, whichever of its transitions writes them.
        await PostgresIndexingJobStore._append_events_db(
            None, session, "ix_job", "default", "inqtrix.index.progress", {"message": SECRET}
        )
    await _turns()
    assert channel.wakes == [], "a wake left before the commit: the tail would read no row"

    rolled_back.sync_session.rollback()
    committed.sync_session.commit()
    await asyncio.wait_for(channel.called.wait(), 2.0)
    await _turns()

    assert channel.wakes == [Wake("default", "ix_job", 5)]


@pytest.mark.asyncio
async def test_a_wake_carries_the_run_and_its_sequence_and_nothing_of_the_rows(channel) -> None:
    session = _Session(CHILD, PARENT)

    await _child_event_written(session)
    session.sync_session.commit()
    await asyncio.wait_for(channel.called.wait(), 2.0)

    assert Wake._fields == ("tenant_id", "run_id", "sequence", "kind")
    assert all(type(wake) is Wake and wake.kind == "durable" for wake in channel.wakes)
    assert SECRET not in repr(channel.wakes)


@pytest.mark.asyncio
async def test_a_failing_channel_leaves_the_write_intact_and_warns(monkeypatch, caplog) -> None:
    failing = _Channel(RuntimeError("live channel unavailable"))
    monkeypatch.setattr(live_channel, "_active", failing)
    session = _Session(CHILD, PARENT)

    with caplog.at_level(logging.WARNING, logger="inqtrix.runs.live_channel"):
        written = await _child_event_written(session)
        session.sync_session.commit()
        await asyncio.wait_for(failing.called.wait(), 2.0)
        await _turns()

    assert written == {"run_child": 7, "run_parent": 12}
    assert [record.levelno for record in caplog.records if record.name == "inqtrix.runs.live_channel"] == [
        logging.WARNING
    ]


@pytest.mark.asyncio
async def test_a_hanging_channel_is_given_up_at_its_own_time_limit(monkeypatch, caplog) -> None:
    hanging = _Channel(hangs=True)
    monkeypatch.setattr(live_channel, "_active", hanging)
    monkeypatch.setattr(live_channel, "WAKE_TIMEOUT_SECONDS", 0.05)
    session = _Session(CHILD, PARENT)

    with caplog.at_level(logging.WARNING, logger="inqtrix.runs.live_channel"):
        await _child_event_written(session)
        session.sync_session.commit()
        await asyncio.wait_for(hanging.called.wait(), 2.0)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 2.0
        while not caplog.records:
            assert loop.time() < deadline, "the hanging channel was never given up"
            await asyncio.sleep(0.01)

    assert caplog.records[0].levelno == logging.WARNING


@pytest.mark.asyncio
async def test_the_model_turn_of_a_child_and_of_its_parent_stay_apart_in_the_parents_progress() -> None:
    channel = LocalLiveChannel()
    turn = ProgressPayload(scope="run", scope_id="model_turn", seq=1)
    for run_id, ancestors in (("run_parent", ()), ("run_child", ("run_parent",))):
        send = progress_sender(
            channel, tenant_id="default", run_id=run_id, ancestor_run_ids=ancestors, segment_id="seg_1", attempt=1
        )
        await send([turn])

    parent = await channel.read_progress("default", "run_parent")

    assert {field: frame["run_id"] for field, frame in parent.items()} == {
        "run_parent|run|model_turn": "run_parent",
        "run_child|run|model_turn": "run_child",
    }
    assert list(await channel.read_progress("default", "run_child")) == ["run_child|run|model_turn"]


TENANT = "default"


class _Delta(BaseModel):
    """What an answer writer hands its sender for one frame: a stand-in for the payload of an answer delta."""

    message_id: str
    attempt: int
    ordinal: int
    delta: str


def _deltas(message_id: str, attempt: int, *texts: str, first: int = 0) -> list[_Delta]:
    """One bundle of the attempt *attempt* of *message_id*: a frame per text, numbered from *first*."""
    return [
        _Delta(message_id=message_id, attempt=attempt, ordinal=first + number, delta=text)
        for number, text in enumerate(texts)
    ]


class _Twin(NamedTuple):
    """One twin of the live channel, and the wakes it published so far."""

    channel: Any
    wakes: Callable[[], Awaitable[list[Wake]]]


@pytest.fixture(params=["local", "valkey"])
def twin(request: pytest.FixtureRequest) -> _Twin:
    """The channel of one process, or the channel over a Valkey that all processes share."""
    if request.param == "local":
        local = LocalLiveChannel()
        heard: list[Wake] = []
        local.listen(heard.append)

        async def heard_wakes() -> list[Wake]:
            return list(heard)

        return _Twin(local, heard_wakes)
    client = fakeredis.FakeAsyncValkey(server=fakeredis.FakeServer(), decode_responses=True)

    async def appended_wakes() -> list[Wake]:
        return [
            Wake(fields["tenant_id"], fields["run_id"], int(fields["sequence"]), fields["kind"])
            for _entry_id, fields in await client.xrange(WAKE_STREAM)
        ]

    return _Twin(ValkeyLiveChannel(client=client), appended_wakes)


def _sender(channel: Any, run_id: str, *, segment_id: str = "seg_1", attempt: int = 1) -> Any:
    """How a segment of *run_id* sends its answer over *channel*."""
    return answer_sender(channel, tenant_id=TENANT, run_id=run_id, segment_id=segment_id, attempt=attempt)


async def _frames(channel: Any, run_id: str, after: str | None = None) -> list[tuple[str, int, int, str]]:
    """What the answer stream of *run_id* holds after the entry *after*: message, attempt, ordinal and text per frame."""
    return [
        (frame["data"]["message_id"], frame["data"]["attempt"], frame["data"]["ordinal"], frame["data"]["delta"])
        for _entry_id, frame in await channel.read_answer(TENANT, run_id, after)
    ]


@pytest.mark.asyncio
async def test_a_new_message_replaces_the_runs_answer_stream(twin) -> None:
    """A new attempt of a message, a new message, and the first bundle of the worker that took the run over each
    take the place of all the stream held: it keeps the newest attempt of the newest message alone."""
    channel = twin.channel
    send = _sender(channel, "run_answer")
    await send(_deltas("msg_1", 1, "Die ", "Antwort"), begins=True)
    await send(_deltas("msg_1", 1, " steht", first=2), begins=False)
    assert await _frames(channel, "run_answer") == [
        ("msg_1", 1, 0, "Die "),
        ("msg_1", 1, 1, "Antwort"),
        ("msg_1", 1, 2, " steht"),
    ]

    await send(_deltas("msg_1", 2, "Neu"), begins=True)  # the turn ran again after its stream broke
    assert await _frames(channel, "run_answer") == [("msg_1", 2, 0, "Neu")]

    await send(_deltas("msg_2", 1, "Zweite ", "Nachricht"), begins=True)  # the next turn
    assert await _frames(channel, "run_answer") == [("msg_2", 1, 0, "Zweite "), ("msg_2", 1, 1, "Nachricht")]

    # The worker died within the message; the one that took the run over sends from its own segment and claim.
    await _sender(channel, "run_answer", segment_id="seg_2", attempt=2)(_deltas("msg_3", 1, "Weiter"), begins=True)
    assert [frame for _entry_id, frame in await channel.read_answer(TENANT, "run_answer")] == [
        {
            "type": "inqtrix.answer.delta",
            "run_id": "run_answer",
            "segment_id": "seg_2",
            "attempt": 2,
            "data": {"message_id": "msg_3", "attempt": 1, "ordinal": 0, "delta": "Weiter"},
        }
    ]


@pytest.mark.asyncio
async def test_reading_after_a_cursor_returns_the_newer_frames_in_order(twin) -> None:
    """A reader keeps the id of the last entry it read and gets what came after it, in order; once a new attempt
    took the stream over, the same cursor gets the new attempt from its first frame."""
    channel = twin.channel
    send = _sender(channel, "run_cursor")
    await send(_deltas("msg_1", 1, "a", "b", "c"), begins=True)
    read = await channel.read_answer(TENANT, "run_cursor")
    await send(_deltas("msg_1", 1, "d", "e", first=3), begins=False)

    assert [text for *_, text in await _frames(channel, "run_cursor", read[-1][0])] == ["d", "e"]
    assert [text for *_, text in await _frames(channel, "run_cursor", read[0][0])] == ["b", "c", "d", "e"]
    newest = (await channel.read_answer(TENANT, "run_cursor"))[-1][0]
    assert await channel.read_answer(TENANT, "run_cursor", newest) == []

    await send(_deltas("msg_1", 2, "x", "y"), begins=True)
    assert await _frames(channel, "run_cursor", newest) == [("msg_1", 2, 0, "x"), ("msg_1", 2, 1, "y")]


@pytest.mark.asyncio
async def test_answer_frames_never_reach_ancestors(twin) -> None:
    """A child writes its answer while its parent writes its own: each stream holds the frames of its run alone,
    and each bundle wakes the run that wrote it; the child's progress, by contrast, reaches the parent."""
    channel = twin.channel
    await progress_sender(
        channel, tenant_id=TENANT, run_id="run_child", ancestor_run_ids=("run_parent",), segment_id="seg_1", attempt=1
    )([ProgressPayload(scope="run", scope_id="model_turn", seq=1)])
    await _sender(channel, "run_parent")(_deltas("msg_parent", 1, "Eltern"), begins=True)
    await _sender(channel, "run_child")(_deltas("msg_child", 1, "Kind"), begins=True)

    assert await _frames(channel, "run_parent") == [("msg_parent", 1, 0, "Eltern")]
    assert await _frames(channel, "run_child") == [("msg_child", 1, 0, "Kind")]
    assert [wake for wake in await twin.wakes() if wake.kind == "answer"] == [
        Wake(TENANT, "run_parent", 0, "answer"),
        Wake(TENANT, "run_child", 0, "answer"),
    ]
    assert list(await channel.read_progress(TENANT, "run_parent")) == ["run_child|run|model_turn"]


@pytest.mark.asyncio
async def test_the_end_of_the_run_lets_its_answer_stream_run_out_later(twin) -> None:
    """Right after the run's end its stream still holds the frames that came just before it, for a viewer whose tail
    reads them only now; the stream of a run still open stays. That the stream runs out 60 seconds after the end,
    each twin shows on its own; a viewer that connects after the end gets no frame of it, since the stream of a
    finished run ends with its replay (``tests/services/test_finished_answer_frames.py``)."""
    channel = twin.channel
    await _sender(channel, "run_ended")(_deltas("msg_1", 1, "Fertig"), begins=True)
    await _sender(channel, "run_open")(_deltas("msg_1", 1, "Offen"), begins=True)

    await channel.clear_answer(TENANT, "run_ended")

    assert await _frames(channel, "run_ended") == [("msg_1", 1, 0, "Fertig")]
    assert await _frames(channel, "run_open") == [("msg_1", 1, 0, "Offen")]


class _Clock:
    """The monotonic clock of a channel, set by the test instead of waiting."""

    def __init__(self) -> None:
        self.now = 500.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.asyncio
@pytest.mark.parametrize("access", ["read", "append", "clear"])
async def test_the_channel_of_one_process_drops_an_ended_stream_at_the_first_access_60_seconds_after_the_end(access) -> None:
    """No timer and no task: the first access to an answer stream after the run's period, a read, a write or the end
    of any run, drops the ended run's stream. Until then it stays readable."""
    clock = _Clock()
    channel = LocalLiveChannel(clock=clock)
    await _sender(channel, "run_ended")(_deltas("msg_1", 1, "Fertig"), begins=True)
    await _sender(channel, "run_open")(_deltas("msg_1", 1, "Offen"), begins=True)
    await channel.clear_answer(TENANT, "run_ended")

    clock.now += 59.9
    kept = await _frames(channel, "run_ended")
    clock.now += 0.2
    if access == "read":
        await channel.read_answer(TENANT, "run_open")
    elif access == "append":
        await _sender(channel, "run_open")(_deltas("msg_1", 1, " bleibt", first=1), begins=False)
    else:
        await channel.clear_answer(TENANT, "run_other")

    assert kept == [("msg_1", 1, 0, "Fertig")], "the ended run's stream went before its 60 seconds"
    assert (TENANT, "run_ended") not in channel._answers, (  # noqa: SLF001 - what the process still holds
        f"a {access} of another run's stream left the ended run's stream in the memory of the process"
    )
    assert await channel.read_answer(TENANT, "run_ended") == []
    assert (await _frames(channel, "run_open"))[:1] == [("msg_1", 1, 0, "Offen")], "a run still open lost its stream"


@pytest.mark.asyncio
async def test_the_channel_of_one_process_keeps_nothing_on_disk() -> None:
    """Its answer streams live in the memory of its process alone."""
    assert await LocalLiveChannel().keeps_nothing_on_disk() is True
