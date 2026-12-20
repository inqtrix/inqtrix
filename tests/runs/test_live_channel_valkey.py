"""Wakes and progress across processes over the Valkey of the job queue: one stream, one reader per listening process.

A wake one process publishes reaches the tail of a run in another process. An entry of the stream holds the
tenant, the run, the sequence and the wake's kind, nothing else, and a rolled-back commit publishes nothing.
While the reader cannot read, the tails that follow the channel poll at the unheard rate at once, and at the
fallback rate again once it reads; an outage costs one warning, however often the reader retries or commits
publish meanwhile. Closing the channel leaves no reader behind.

The progress of a run is a hash on the same Valkey. A bundle of frames is one round trip: it writes the hash of
the run and of each ancestor, gives each 900 seconds to live from that write, and appends one wake of kind
``progress`` per run. The reader hands each wake out with its kind, an entry without one as a wake of stored
events. A viewer in the API gets what a worker wrote, live and at a reconnect: the newest frame of each open
scope, none of an ended one. A child's model turn keeps a field of its own in its parent's hash; an incognito
run's hash holds titles and references only where Valkey keeps nothing on disk, as it answered where the run's
segment started; the end of a run removes its hash; and progress written during an
outage raises nothing and shares the outage's one warning. A Valkey that refuses writes, at its memory limit or
read-only after a failover, is an outage as well, for the start and the end of a segment too; and a read of a
run's progress that Valkey never answers ends at the time limit of a write.

The answer of a run is a stream on the same Valkey. A bundle is one round trip: an entry per frame, 900 seconds
to live from that write and one wake of kind ``answer`` for the run. The bundle that begins a new attempt empties
the stream yet keeps its last id, so the new attempt comes after a reader's cursor whatever the clock says. An
answer written during an outage raises nothing and costs the outage's one warning. Whether Valkey keeps nothing
on disk is asked where each incognito segment starts, never once for good: one that writes, refuses the question
or does not answer in time counts as one that writes, and a line in the log tells each change of the answer.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import fakeredis
import pytest
from prometheus_client import CollectorRegistry
from pydantic import BaseModel
from sqlalchemy.orm import Session
from valkey.exceptions import OutOfMemoryError, ReadOnlyError, ResponseError

from inqtrix.harness.contracts.events import ANSWER_DELTA_EVENT, PROGRESS_EVENT
from inqtrix.harness.contracts.progress import ProgressPayload, ProgressRef, ProgressUnit
from inqtrix.harness.progress import ProgressPublisher
from inqtrix.observability import metrics_defs
from inqtrix.runs import event_tail, live_channel, live_channel_valkey
from inqtrix.runs.event_tail import TailHub, TailKey, TailSubscription
from inqtrix.runs.live_channel import Wake, answer_sender, progress_sender, wake_after_commit
from inqtrix.runs.live_channel_valkey import WAKE_STREAM, ValkeyLiveChannel
from tests.harness.progress_probe import Clock
from tests.runs.progress_segment import end_segment, memory_store, open_segment
from tests.runs.test_event_tail_hub import _delta

KEY = TailKey("default", "run_wake")
CHANNEL_LOGGER = "inqtrix.runs.live_channel_valkey"


class _Log:
    """A run's stored rows, read the way a store reads them for its tail."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def append(self) -> int:
        sequence = len(self.rows) + 1
        self.rows.append(
            {
                "type": "inqtrix.progress.message",
                "run_id": KEY.run_id,
                "sequence": sequence,
                "created_at": 0.0,
                "data": {"message": f"Zeile {sequence}"},
            }
        )
        return sequence

    async def read(self, tenant_id: str, run_id: str, after: int, limit: int) -> list[dict[str, Any]]:
        return [row for row in self.rows if row["sequence"] > after][:limit]


def _client(server: fakeredis.FakeServer) -> Any:
    return fakeredis.FakeAsyncValkey(server=server, decode_responses=True)


def _channel(server: fakeredis.FakeServer) -> ValkeyLiveChannel:
    """One process's channel to the Valkey that all processes share."""
    return ValkeyLiveChannel(client=_client(server))


def _viewer(hub: TailHub, log: _Log) -> TailSubscription:
    """A viewer that joined the run's tail and has seen every row so far."""
    viewer = hub.join(KEY, head=len(log.rows))
    return TailSubscription(KEY.run_id, after=len(log.rows), replay=[], terminal=False, viewer=viewer)


def _hash(run_id: str) -> str:
    """The key of a run's progress on Valkey, under the tenant its viewers watch it under."""
    return f"inqtrix:progress:{KEY.tenant_id}:{run_id}"


def _sender(channel: ValkeyLiveChannel, run_id: str, ancestors: tuple[str, ...] = ()) -> Any:
    """How a segment of *run_id* sends its progress over *channel*: each bundle into the run and its ancestors."""
    return progress_sender(
        channel, tenant_id=KEY.tenant_id, run_id=run_id, ancestor_run_ids=ancestors, segment_id="seg_1", attempt=1
    )


class _Config:
    """A stand-in for Valkey's ``CONFIG GET``, which fakeredis does not know.

    It answers ``(appendonly, save)``, raises an error, or with ``None`` never answers. :attr:`answer` may change
    between questions, as a Valkey that came back from a restart with other settings does; every question asked
    stays in :attr:`asked`.
    """

    def __init__(self, answer: tuple[str, str] | Exception | None) -> None:
        self.answer = answer
        self.asked: list[str] = []

    async def __call__(self, pattern: str) -> dict[str, str]:
        self.asked.append(pattern)
        if self.answer is None:
            await asyncio.Event().wait()  # the answer never comes
        if isinstance(self.answer, Exception):
            raise self.answer
        appendonly, save = self.answer
        return {"appendonly": {"appendonly": appendonly}, "save": {"save": save}}[pattern]


def _answering(
    server: fakeredis.FakeServer, answer: tuple[str, str] | Exception | None
) -> tuple[ValkeyLiveChannel, _Config]:
    """A process's channel to *server*, whose ``CONFIG GET`` the stand-in answers with *answer*."""
    client = _client(server)
    config = client.config_get = _Config(answer)
    return ValkeyLiveChannel(client=client), config


async def _until(holds: Callable[[], bool], what: str) -> None:
    """Yield to the loop until *holds* is true, for five seconds at most."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5.0
    while not holds():
        assert loop.time() < deadline, f"never happened: {what}"
        await asyncio.sleep(0.01)


async def _live_frames(stream: TailSubscription) -> list[dict[str, Any]]:
    """Every frame *stream* delivers until none comes for half a second."""
    frames = []
    while (frame := await stream.next_frame(0.5)) is not None:
        frames.append(frame)
    return frames


@pytest.fixture
def quick_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    """A blocking read that returns soon, as a fake Valkey notices an outage only at the next command, and short retries."""
    monkeypatch.setattr(live_channel_valkey, "READ_BLOCK_MS", 50)
    monkeypatch.setattr(live_channel_valkey, "RETRY_SECONDS", 0.02)


@pytest.mark.asyncio
async def test_a_wake_one_process_publishes_reaches_the_tail_of_another(quick_reader, monkeypatch) -> None:
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    server = fakeredis.FakeServer()
    api, worker = _channel(server), _channel(server)
    log = _Log()
    hub = TailHub(log.read, job_kind="Test run")
    hub.follow(api, progress=api)
    api.start()
    try:
        await _until(lambda: api.reading, "the API's reader reads")
        viewer = _viewer(hub, log)
        sequence = log.append()  # committed in the worker

        await worker.publish([Wake(KEY.tenant_id, KEY.run_id, sequence)])
        frame = await viewer.next_frame(5.0)

        assert frame is not None and frame["sequence"] == sequence, "the worker's wake never reached the API's tail"
    finally:
        await hub.aclose()
        await api.aclose()
        await worker.aclose()


@pytest.mark.asyncio
async def test_a_stream_entry_holds_the_tenant_the_run_the_sequence_and_the_kind_and_nothing_else() -> None:
    server = fakeredis.FakeServer()

    await _channel(server).publish([Wake("tenant-a", "run_entry", 7)])

    entries = await _client(server).xrange(WAKE_STREAM)
    assert [fields for _entry_id, fields in entries] == [
        {"tenant_id": "tenant-a", "run_id": "run_entry", "sequence": "7", "kind": "durable"}
    ]


@pytest.mark.asyncio
async def test_a_rolled_back_commit_publishes_nothing_and_a_committed_one_its_wake(monkeypatch) -> None:
    server = fakeredis.FakeServer()
    monkeypatch.setattr(live_channel, "_active", _channel(server))
    client = _client(server)
    rolled_back, committed = SimpleNamespace(sync_session=Session()), SimpleNamespace(sync_session=Session())
    wake_after_commit(rolled_back, Wake("default", "run_rolled_back", 3))
    wake_after_commit(committed, Wake("default", "run_committed", 4))

    rolled_back.sync_session.rollback()
    committed.sync_session.commit()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5.0
    while await client.xlen(WAKE_STREAM) < 1:
        assert loop.time() < deadline, "the committed wake never reached the stream"
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)  # room for a wake the rollback should not have sent

    entries = await client.xrange(WAKE_STREAM)
    assert [fields["run_id"] for _entry_id, fields in entries] == ["run_committed"]


@pytest.mark.asyncio
async def test_while_the_reader_cannot_read_the_tails_poll_every_0_3_s_and_one_warning_tells_it(quick_reader, caplog) -> None:
    server = fakeredis.FakeServer()
    client = _client(server)
    attempts = 0
    probe_newest = client.xrevrange

    async def counted(*args: Any, **kwargs: Any) -> Any:
        nonlocal attempts
        attempts += 1
        return await probe_newest(*args, **kwargs)

    client.xrevrange = counted  # every attempt of the reader to read (again) asks for the newest entry
    api, worker = ValkeyLiveChannel(client=client), _channel(server)
    log = _Log()
    hub = TailHub(log.read, job_kind="Test run")
    hub.follow(api, progress=api)
    api.start()
    try:
        with caplog.at_level(logging.INFO, logger=CHANNEL_LOGGER):
            await _until(lambda: api.reading, "the reader reads")
            assert hub.poll_seconds == 2.0
            viewer = _viewer(hub, log)

            server.connected = False
            await _until(lambda: not api.reading, "the reader noticed the outage")
            assert hub.poll_seconds == 0.3
            log.append()  # committed in a worker whose wake reached nobody
            frame = await viewer.next_frame(1.0)
            assert frame is not None and frame["sequence"] == 1, "the tail did not poll every 0.3 s at once"
            tried = attempts
            await _until(lambda: attempts >= tried + 5, "the reader tried again and again")

            server.connected = True
            await _until(lambda: api.reading, "the reader reads again")
            assert hub.poll_seconds == 2.0
            sequence = log.append()
            assert await viewer.next_frame(0.5) is None, "the tail still polls every 0.3 s"
            await worker.publish([Wake(KEY.tenant_id, KEY.run_id, sequence)])
            frame = await viewer.next_frame(5.0)
            assert frame is not None and frame["sequence"] == sequence, "the wakes did not come over the channel again"
    finally:
        await hub.aclose()
        await api.aclose()
        await worker.aclose()

    assert [record.levelno for record in caplog.records if record.name == CHANNEL_LOGGER] == [
        logging.WARNING,
        logging.INFO,
    ]


@pytest.mark.asyncio
async def test_many_commits_during_an_outage_cost_one_warning_and_publishing_says_when_it_works_again(
    monkeypatch, caplog
) -> None:
    server = fakeredis.FakeServer()
    server.connected = False
    channel = _channel(server)
    monkeypatch.setattr(live_channel, "_active", channel)
    ended = 0
    publish = channel.publish

    async def counted(wakes: Any) -> None:
        nonlocal ended
        try:
            await publish(wakes)
        finally:
            ended += 1

    channel.publish = counted

    def commit(run_id: str) -> None:
        session = SimpleNamespace(sync_session=Session())
        wake_after_commit(session, Wake("default", run_id, 1))
        session.sync_session.commit()

    with caplog.at_level(logging.INFO, logger="inqtrix.runs"):
        for number in range(20):
            commit(f"run_{number}")
        await _until(lambda: ended == 20, "every publish during the outage ended")
        server.connected = True
        commit("run_back")
        await _until(lambda: ended == 21, "the publish after the outage ended")

    assert [(record.name, record.levelno) for record in caplog.records if record.name.startswith("inqtrix.runs")] == [
        (CHANNEL_LOGGER, logging.WARNING),
        (CHANNEL_LOGGER, logging.INFO),
    ]
    entries = await _client(server).xrange(WAKE_STREAM)
    assert [fields["run_id"] for _entry_id, fields in entries] == ["run_back"]


@pytest.mark.asyncio
async def test_closing_the_channel_stops_its_reader(quick_reader) -> None:
    channel = _channel(fakeredis.FakeServer())
    channel.listen(lambda wake: None)
    channel.start()
    await _until(lambda: channel.reading, "the reader reads")

    await channel.aclose()

    assert not channel.reading
    assert not [task for task in asyncio.all_tasks() if task.get_name() == "inqtrix-live-wakes"], (
        "a reader outlived the channel's close"
    )


@pytest.mark.asyncio
async def test_the_reader_hands_out_each_wake_with_its_kind_and_an_entry_without_one_as_stored_events(
    quick_reader,
) -> None:
    server = fakeredis.FakeServer()
    api = _channel(server)
    heard: list[Wake] = []
    api.listen(heard.append)
    api.start()
    try:
        await _until(lambda: api.reading, "the reader reads")
        client = _client(server)
        await client.xadd(WAKE_STREAM, {"tenant_id": "default", "run_id": "run_a", "sequence": "0", "kind": "progress"})
        await client.xadd(WAKE_STREAM, {"tenant_id": "default", "run_id": "run_c", "sequence": "0", "kind": "answer"})
        # An entry as a process of an earlier version appends it: without a kind.
        await client.xadd(WAKE_STREAM, {"tenant_id": "default", "run_id": "run_b", "sequence": "5"})
        await _until(lambda: len(heard) == 3, "the reader handed out all three wakes")
    finally:
        await api.aclose()

    assert heard == [
        Wake("default", "run_a", 0, "progress"),
        Wake("default", "run_c", 0, "answer"),
        Wake("default", "run_b", 5, "durable"),
    ]


@pytest.mark.asyncio
async def test_a_childs_frame_reaches_the_hash_and_the_wake_of_the_child_and_of_its_parent(quick_reader) -> None:
    server = fakeredis.FakeServer()
    worker, api = _channel(server), _channel(server)
    heard: list[Wake] = []
    api.listen(heard.append)
    api.start()
    try:
        await _until(lambda: api.reading, "the API's reader reads")
        await _sender(worker, "run_child", ("run_parent",))(
            [ProgressPayload(scope="invocation", scope_id="call_1", seq=1, done=1)]
        )
        await _until(lambda: len(heard) >= 2, "the wakes of the child and of its parent reached the API")
        progress = {run_id: await api.read_progress(KEY.tenant_id, run_id) for run_id in ("run_child", "run_parent")}
        entries = await _client(server).xrange(WAKE_STREAM)
    finally:
        await api.aclose()
        await worker.aclose()

    assert sorted(heard) == [
        Wake(KEY.tenant_id, "run_child", 0, "progress"),
        Wake(KEY.tenant_id, "run_parent", 0, "progress"),
    ]
    assert sorted((fields for _entry_id, fields in entries), key=lambda fields: fields["run_id"]) == [
        {"tenant_id": KEY.tenant_id, "run_id": "run_child", "sequence": "0", "kind": "progress"},
        {"tenant_id": KEY.tenant_id, "run_id": "run_parent", "sequence": "0", "kind": "progress"},
    ], "a progress wake carries more than the run it names"
    for run_id, state in progress.items():
        assert list(state) == ["run_child|invocation|call_1"], f"the hash of {run_id} lacks the child's frame"
        frame = state["run_child|invocation|call_1"]
        assert (frame["run_id"], frame["parent_run_id"], frame["data"]["done"]) == ("run_child", "run_parent", 1)


@pytest.mark.asyncio
async def test_a_bundle_is_one_round_trip_with_one_wake_per_run_never_one_per_frame() -> None:
    """Three scopes changing eight times a second cost two round trips in a second, each with one wake per run."""
    server = fakeredis.FakeServer()
    client = _client(server)
    round_trips = single_commands = 0
    open_pipeline, execute = client.pipeline, client.execute_command

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        nonlocal round_trips
        round_trips += 1
        return open_pipeline(*args, **kwargs)

    async def command(*args: Any, **kwargs: Any) -> Any:
        nonlocal single_commands
        single_commands += 1
        return await execute(*args, **kwargs)

    client.pipeline, client.execute_command = pipeline, command
    clock = Clock()
    publisher = ProgressPublisher(_sender(ValkeyLiveChannel(client=client), "run_child", ("run_parent",)), clock=clock)
    with (
        publisher.bind("invocation", "call_a") as first,
        publisher.bind("invocation", "call_b") as second,
        publisher.bind("run", "model_turn") as turn,
    ):
        reporters = (first, second, turn)
        for reporter in reporters:
            reporter.update(done=0)
        await publisher.pump()  # the first frames: due at once, one bundle
        for done in range(1, 9):
            clock.now += 0.125
            for reporter in reporters:
                reporter.update(done=done)
            await publisher.pump()
    entries = await _client(server).xrange(WAKE_STREAM)

    assert (round_trips, single_commands) == (2, 0), "a bundle took more than one round trip to Valkey"
    assert Counter((fields["run_id"], fields["kind"]) for _entry_id, fields in entries) == {
        ("run_child", "progress"): 2,
        ("run_parent", "progress"): 2,
    }, "the wake went out per frame, not per bundle and run"


@pytest.mark.asyncio
async def test_the_model_turns_of_a_child_and_of_its_parent_keep_their_own_fields_in_the_parents_hash() -> None:
    server = fakeredis.FakeServer()
    channel, client = _channel(server), _client(server)
    turn = ProgressPayload(scope="run", scope_id="model_turn", seq=1)
    for run_id, ancestors in (("run_parent", ()), ("run_child", ("run_parent",))):
        await _sender(channel, run_id, ancestors)([turn])

    parent, child = await client.hgetall(_hash("run_parent")), await client.hgetall(_hash("run_child"))

    assert {field: json.loads(frame)["run_id"] for field, frame in parent.items()} == {
        "run_parent|run|model_turn": "run_parent",
        "run_child|run|model_turn": "run_child",
    }
    assert list(child) == ["run_child|run|model_turn"]


@pytest.mark.asyncio
async def test_a_reconnect_in_the_api_gets_the_newest_frame_of_each_open_scope_and_none_of_an_ended_one(
    monkeypatch,
) -> None:
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    server = fakeredis.FakeServer()
    worker, api = _channel(server), _channel(server)
    clock = Clock()
    publisher = ProgressPublisher(_sender(worker, KEY.run_id), clock=clock)
    with publisher.bind("invocation", "call_open") as still_open:
        with publisher.bind("invocation", "call_ended") as ended:
            ended.update(done=1)
            still_open.update(done=1)
            await publisher.pump()
        clock.now += 1.0
        still_open.update(done=3)
        await publisher.pump()  # the end of one scope and the newest state of the other, in one bundle

        log = _Log()
        hub = TailHub(log.read, job_kind="Test run")
        hub.follow(api, progress=api)
        try:
            frames = await _live_frames(_viewer(hub, log))  # the reconnect joins after every write
        finally:
            await hub.aclose()
            await api.aclose()
            await worker.aclose()

    assert [(frame["data"]["scope_id"], frame["data"]["done"]) for frame in frames] == [("call_open", 3)], (
        "the reconnect did not get the newest frame of each open scope, and of those alone"
    )


@pytest.mark.asyncio
async def test_a_frame_the_worker_writes_reaches_the_viewer_of_the_api_over_its_progress_wake(
    quick_reader, monkeypatch
) -> None:
    """Each process has its store's hub; only the API's, which serves viewers, follows its channel and reads wakes."""
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    server = fakeredis.FakeServer()
    worker, api = _channel(server), _channel(server)
    log = _Log()
    worker_hub, api_hub = TailHub(log.read, job_kind="Test run"), TailHub(log.read, job_kind="Test run")
    api_hub.follow(api, progress=api)
    reads = 0
    read_progress = api.read_progress

    async def counted(*args: Any) -> Any:
        nonlocal reads
        try:
            return await read_progress(*args)
        finally:
            reads += 1

    api.read_progress = counted
    worker.start()
    api.start()
    try:
        await _until(lambda: api.reading, "the API's reader reads")
        viewer = _viewer(api_hub, log)
        await _until(lambda: reads == 1, "the viewer's join read the run's progress, still empty")
        publisher = ProgressPublisher(_sender(worker, KEY.run_id), clock=Clock())
        with publisher.bind("invocation", "call_1", operation_id="documents.analyze") as call:
            call.update(stage="read", done=2, total=5, unit=ProgressUnit.WINDOW)
            await publisher.pump()
            frame = await viewer.next_frame(5.0)
    finally:
        for hub in (worker_hub, api_hub):
            await hub.aclose()
        await api.aclose()
        await worker.aclose()

    assert frame is not None and frame["type"] == PROGRESS_EVENT, "the worker's frame never reached the API's viewer"
    assert (frame["run_id"], frame["data"]["scope_id"], frame["data"]["stage"], frame["data"]["done"]) == (
        KEY.run_id,
        "call_1",
        "read",
        2,
    )
    assert reads == 2, "the frame did not come through the read its progress wake started"
    assert not worker.reading, "the worker read wakes, though it serves no viewer"


async def _held(client: Any, key: str) -> dict[str, str]:
    """The fields of the hash *key* once it holds one, for five seconds at most."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5.0
    while not (held := await client.hgetall(key)):
        assert loop.time() < deadline, f"nothing reached {key}"
        await asyncio.sleep(0.01)
    return held


async def _hash_of_one_segment(store: Any, server: fakeredis.FakeServer, *, incognito: bool) -> dict[str, str]:
    """The progress hash of one run, read while its segment's call that read a titled document still runs.

    The segment opens as the kernel's does, on the process's channel, with the route its claim read.
    """
    reported, release = asyncio.Event(), asyncio.Event()

    async def work(handle) -> None:
        ctx = (await open_segment(store, handle)).context
        with ctx.progress.bind("invocation", "call_1", operation_id="documents.analyze") as call:
            call.update(
                stage="read",
                done=1,
                total=3,
                unit=ProgressUnit.WINDOW,
                latest=[ProgressRef(kind="document", ref_id="doc_supply", title="Supply contract")],
            )
            reported.set()
            await release.wait()
        await end_segment(handle)

    run = store.submit(
        mode="research",
        workflow_contract=1,
        question="ask",
        stack_name="default",
        work=work,
        kind="agent",
        request_payload={"body": {"incognito": incognito}},
    )
    try:
        await asyncio.wait_for(reported.wait(), 5.0)
        held = await _held(_client(server), _hash(run["run_id"]))
    finally:
        release.set()
    frames = [json.loads(frame) for frame in held.values()]
    assert [(frame["data"]["stage"], frame["data"]["done"]) for frame in frames] == [("read", 1)]
    return held


def _told(held: dict[str, str]) -> list[str]:
    """What a progress hash tells of the titled document: its title and its id, where it holds them."""
    stored = repr(held)
    return [secret for secret in ("Supply contract", "doc_supply") if secret in stored]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("incognito", "broker", "told"),
    [
        (False, ("yes", "3600 1"), True),
        (True, ("no", ""), True),
        (True, ("yes", ""), False),
        (True, ResponseError("unknown command 'CONFIG'"), False),
    ],
    ids=["normal", "incognito-nothing-on-disk", "incognito-append-only-file", "incognito-refused"],
)
async def test_an_incognito_runs_hash_holds_titles_and_references_only_where_valkey_keeps_nothing_on_disk(
    monkeypatch, incognito, broker, told
) -> None:
    """An incognito segment asks Valkey where it starts and sends titles and references only to one that keeps nothing
    on disk; one that writes, or refuses the question, gets numbers, stages and codes alone. A normal segment asks
    nothing and sends them all."""
    server = fakeredis.FakeServer()
    channel, config = _answering(server, broker)
    monkeypatch.setattr(live_channel, "_active", channel)
    store = memory_store()
    try:
        held = await _hash_of_one_segment(store, server, incognito=incognito)
    finally:
        await store.aclose()

    assert _told(held) == (["Supply contract", "doc_supply"] if told else [])
    assert bool(config.asked) is incognito, "an incognito segment asked nothing, or a normal one asked"


@pytest.mark.asyncio
async def test_each_incognito_segment_asks_valkey_where_it_starts(monkeypatch) -> None:
    """Valkey is asked where each incognito segment starts, never once for the channel's life: one that came back from a
    restart with an append-only file counts as one that writes from the next segment on, in a process that saw no
    outage, and one that came back without it as one that keeps nothing again."""
    server = fakeredis.FakeServer()
    channel, config = _answering(server, ("no", ""))
    monkeypatch.setattr(live_channel, "_active", channel)
    store = memory_store()
    told = []
    try:
        for broker in (("no", ""), ("yes", ""), ("no", "")):
            config.answer = broker
            told.append(_told(await _hash_of_one_segment(store, server, incognito=True)))
    finally:
        await store.aclose()

    assert told == [["Supply contract", "doc_supply"], [], ["Supply contract", "doc_supply"]]
    assert config.asked == ["appendonly", "save"] * 3


@pytest.mark.asyncio
async def test_each_write_gives_a_runs_hash_900_seconds_to_live_and_the_end_of_the_run_removes_it() -> None:
    server = fakeredis.FakeServer()
    channel, client = _channel(server), _client(server)
    send = _sender(channel, "run_ttl")

    await send([ProgressPayload(scope="invocation", scope_id="call_1", seq=1, done=1)])
    first = await client.ttl(_hash("run_ttl"))
    await client.expire(_hash("run_ttl"), 10)  # most of its lifetime has passed
    await send([ProgressPayload(scope="invocation", scope_id="call_1", seq=2, done=2)])
    renewed = await client.ttl(_hash("run_ttl"))
    await channel.clear_progress(KEY.tenant_id, "run_ttl")

    assert 890 < first <= 900, f"a write left the hash {first} s to live, not 900"
    assert 890 < renewed <= 900, f"a later write left the hash {renewed} s to live, not 900"
    assert await client.exists(_hash("run_ttl")) == 0, "the end of the run left its hash behind"
    assert await channel.read_progress(KEY.tenant_id, "run_ttl") == {}


@pytest.mark.asyncio
async def test_progress_written_during_an_outage_raises_nothing_and_shares_the_outages_one_warning(caplog) -> None:
    server = fakeredis.FakeServer()
    server.connected = False
    channel = _channel(server)
    send = _sender(channel, "run_outage")
    frame = ProgressPayload(scope="invocation", scope_id="call_1", seq=1, done=1)

    with caplog.at_level(logging.INFO, logger=CHANNEL_LOGGER):
        for _ in range(3):
            await send([frame])
            await channel.publish([Wake(KEY.tenant_id, "run_outage", 1)])
        await channel.clear_progress(KEY.tenant_id, "run_outage")
        server.connected = True
        await send([frame])

    assert [record.levelno for record in caplog.records if record.name == CHANNEL_LOGGER] == [
        logging.WARNING,
        logging.INFO,
    ]
    assert list(await channel.read_progress(KEY.tenant_id, "run_outage")) == ["run_outage|invocation|call_1"]


class _Refusal:
    """A Valkey that refuses every pipeline of *client* while :attr:`on` holds: the pipeline's round trip raises
    what *refuse* makes, as a pipeline raises the first error of its commands."""

    def __init__(self, client: Any, refuse: Callable[[], Exception]) -> None:
        self.on = True
        self.refused = 0
        open_pipeline = client.pipeline

        def pipeline(*args: Any, **kwargs: Any) -> Any:
            pipe = open_pipeline(*args, **kwargs)
            execute = pipe.execute

            async def answered(*execute_args: Any, **execute_kwargs: Any) -> Any:
                if self.on:
                    self.refused += 1
                    raise refuse()
                return await execute(*execute_args, **execute_kwargs)

            pipe.execute = answered
            return pipe

        client.pipeline = pipeline


def _full() -> Exception:
    """What a Valkey at its memory limit answers a write with."""
    return OutOfMemoryError("command not allowed when used memory > 'maxmemory'.")


def _read_only() -> Exception:
    """What a replica answers a write with, as the old primary does after a failover."""
    return ReadOnlyError("You can't write against a read only replica.")


@pytest.mark.asyncio
@pytest.mark.parametrize("refuse", [_full, _read_only], ids=["full", "read-only"])
async def test_writes_a_valkey_refuses_raise_nothing_and_cost_one_warning_until_a_write_works_again(
    caplog, refuse
) -> None:
    """A Valkey at its memory limit (``OOM``), or read-only after a failover (``READONLY``), is an outage too."""
    client = _client(fakeredis.FakeServer())
    refusal = _Refusal(client, refuse)
    channel = ValkeyLiveChannel(client=client)
    send = _sender(channel, "run_refused")
    frame = ProgressPayload(scope="invocation", scope_id="call_1", seq=1, done=1)

    with caplog.at_level(logging.INFO, logger=CHANNEL_LOGGER):
        for _ in range(3):
            await send([frame])
            await channel.publish([Wake(KEY.tenant_id, "run_refused", 1)])
        refusal.on = False
        await send([frame])

    records = [record for record in caplog.records if record.name == CHANNEL_LOGGER]
    assert refusal.refused == 6, "Valkey refused another number of writes than the test sent"
    assert [record.levelno for record in records] == [logging.WARNING, logging.INFO]
    assert f"error_type={type(refuse()).__name__}" in records[0].getMessage()
    assert list(await channel.read_progress(KEY.tenant_id, "run_refused")) == ["run_refused|invocation|call_1"]


@pytest.mark.asyncio
async def test_the_end_of_a_segment_that_ended_its_run_survives_a_valkey_that_refuses_writes(monkeypatch, caplog) -> None:
    """The run service ends a segment in its ``finally``: the publisher's last bundle, then the removal of the run's
    hash and the end of its answer stream. Against a full Valkey none raises, and the outage costs its one warning,
    none per write. The segment's start, which reads what a dead segment of its run left, meets the refusal first
    and goes on."""
    client = _client(fakeredis.FakeServer())
    refusal = _Refusal(client, _full)
    monkeypatch.setattr(live_channel, "_active", ValkeyLiveChannel(client=client))
    store = memory_store()
    ended: asyncio.Future[Exception | None] = asyncio.get_running_loop().create_future()

    async def work(handle) -> None:
        ctx = (await open_segment(store, handle)).context
        with ctx.progress.bind("invocation", "call_1", operation_id="documents.analyze") as call:
            call.update(stage="read", done=1, total=3, unit=ProgressUnit.WINDOW)
        try:
            await end_segment(handle)
        except Exception as error:  # noqa: BLE001 - what the run service's finally would meet
            ended.set_result(error)
        else:
            ended.set_result(None)

    with caplog.at_level(logging.WARNING):
        store.submit(
            mode="research",
            workflow_contract=1,
            question="ask",
            stack_name="default",
            work=work,
            kind="agent",
            request_payload={"body": {"incognito": False}},
        )
        try:
            error = await asyncio.wait_for(ended, 5.0)
        finally:
            await store.aclose()

    assert error is None, f"the end of the segment raised {error!r}"
    assert refusal.refused == 4, (
        "the read at the start, the last bundle, the removal of the hash and the end of the answer stream met no refusal"
    )
    assert [(record.name, record.levelno) for record in caplog.records if record.name.startswith("inqtrix")] == [
        (CHANNEL_LOGGER, logging.WARNING)
    ], "the refused writes cost more than the outage's one warning"


@pytest.mark.asyncio
async def test_a_read_of_progress_that_valkey_never_answers_ends_at_the_time_limit_of_a_write(monkeypatch) -> None:
    monkeypatch.setattr(live_channel_valkey, "PUBLISH_TIMEOUT_SECONDS", 0.05)
    client = _client(fakeredis.FakeServer())
    asked = asyncio.Event()

    async def unanswered(*args: Any) -> Any:
        asked.set()
        await asyncio.Event().wait()  # the answer never comes

    client.hgetall = unanswered
    reading = asyncio.ensure_future(ValkeyLiveChannel(client=client).read_progress(KEY.tenant_id, "run_hung"))
    try:
        done, _pending = await asyncio.wait({reading}, timeout=0.3)
    finally:
        reading.cancel()
        await asyncio.wait({reading})

    assert asked.is_set(), "the read never asked Valkey"
    assert done, "the read waited for a Valkey that does not answer beyond the time limit of a write"
    assert isinstance(reading.exception(), TimeoutError)


class _Delta(BaseModel):
    """A stand-in for the payload of one answer frame, as an answer writer hands it to its sender."""

    message_id: str
    ordinal: int
    delta: str


def _answer_sender(channel: ValkeyLiveChannel, run_id: str) -> Any:
    """How a segment of *run_id* sends its answer over *channel*."""
    return answer_sender(channel, tenant_id=KEY.tenant_id, run_id=run_id, segment_id="seg_1", attempt=1)


def _answer(run_id: str) -> str:
    """The key of a run's answer stream on Valkey, under the tenant its viewers watch it under."""
    return f"inqtrix:answer:{KEY.tenant_id}:{run_id}"


@pytest.mark.asyncio
async def test_an_answer_bundle_is_one_round_trip_with_one_wake_and_gives_the_stream_900_seconds_to_live() -> None:
    """Each bundle, the one that begins a message too, costs one round trip: an entry per frame, the stream's
    lifetime renewed, and one wake of kind ``answer`` for the run, never one per frame."""
    server = fakeredis.FakeServer()
    client, reader = _client(server), _client(server)
    round_trips = single_commands = 0
    open_pipeline, execute = client.pipeline, client.execute_command

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        nonlocal round_trips
        round_trips += 1
        return open_pipeline(*args, **kwargs)

    async def command(*args: Any, **kwargs: Any) -> Any:
        nonlocal single_commands
        single_commands += 1
        return await execute(*args, **kwargs)

    client.pipeline, client.execute_command = pipeline, command
    send = _answer_sender(ValkeyLiveChannel(client=client), "run_bundle")
    frames = [_Delta(message_id="msg_1", ordinal=number, delta=text) for number, text in enumerate("abcde")]

    await send(frames[:3], begins=True)
    first = await reader.ttl(_answer("run_bundle"))
    await reader.expire(_answer("run_bundle"), 10)  # most of its lifetime has passed
    await send(frames[3:], begins=False)
    renewed = await reader.ttl(_answer("run_bundle"))

    assert (round_trips, single_commands) == (2, 0), "a bundle took more than one round trip to Valkey"
    assert await reader.xlen(_answer("run_bundle")) == 5
    assert [fields for _entry_id, fields in await reader.xrange(WAKE_STREAM)] == [
        {"tenant_id": KEY.tenant_id, "run_id": "run_bundle", "sequence": "0", "kind": "answer"}
    ] * 2, "the wake went out per frame, not per bundle, or carries more than the run it names"
    assert 890 < first <= 900, f"a bundle left the stream {first} s to live, not 900"
    assert 890 < renewed <= 900, f"a later bundle left the stream {renewed} s to live, not 900"


@pytest.mark.asyncio
async def test_the_end_of_the_run_leaves_its_answer_stream_60_seconds_to_live() -> None:
    """The end of the run cuts the stream's lifetime of 900 seconds to 60 and removes nothing: a viewer whose tail
    reads the frames only now still gets them, and Valkey drops the stream once the 60 seconds ran out."""
    server = fakeredis.FakeServer()
    channel, reader = _channel(server), _client(server)
    await _answer_sender(channel, "run_end")([_Delta(message_id="msg_1", ordinal=0, delta="Fertig")], begins=True)
    before = await reader.ttl(_answer("run_end"))

    await channel.clear_answer(KEY.tenant_id, "run_end")

    left = await reader.ttl(_answer("run_end"))
    assert 890 < before <= 900
    assert 50 < left <= 60, f"the end of the run left its answer stream {left} s to live, not 60"
    read = await channel.read_answer(KEY.tenant_id, "run_end")
    assert [frame["data"]["delta"] for _entry_id, frame in read] == ["Fertig"]


@pytest.mark.asyncio
async def test_a_new_attempt_comes_after_a_readers_cursor_even_when_the_clock_stands_still_or_steps_back() -> None:
    """The bundle that begins a new attempt is numbered while the old attempt still stands, and only then trims it
    away: its entries come after the old ones even within the old attempt's last millisecond or after the clock
    stepped back. A stream deleted first would number them from the clock again, before the cursor of a reader."""
    client = _client(fakeredis.FakeServer())
    channel = ValkeyLiveChannel(client=client)
    # The old attempt's last entry, numbered at a time the clock has since stepped back from.
    cursor = await client.xadd(
        _answer("run_clock"), {"frame": json.dumps({"data": {"delta": "alt"}})}, id="99999999999999-0"
    )

    await _answer_sender(channel, "run_clock")([_Delta(message_id="msg_1", ordinal=0, delta="neu")], begins=True)

    read = await channel.read_answer(KEY.tenant_id, "run_clock", cursor)
    assert [frame["data"]["delta"] for _entry_id, frame in read] == ["neu"], (
        "the new attempt is numbered before the reader's cursor"
    )


@pytest.mark.asyncio
async def test_a_failed_answer_write_warns_once_and_never_raises(caplog) -> None:
    """A Valkey out of reach costs the live text and the outage's one warning: no bundle raises, the one that
    begins a message neither, nor the end of the stream at the run's end; once a write works again, the next bundle
    lands."""
    server = fakeredis.FakeServer()
    server.connected = False
    channel = _channel(server)
    send = _answer_sender(channel, "run_lost")

    with caplog.at_level(logging.INFO, logger=CHANNEL_LOGGER):
        await send([_Delta(message_id="msg_1", ordinal=0, delta="Die ")], begins=True)
        await send([_Delta(message_id="msg_1", ordinal=1, delta="Antwort")], begins=False)
        await channel.clear_answer(KEY.tenant_id, "run_lost")
        server.connected = True
        await send([_Delta(message_id="msg_2", ordinal=0, delta="Wieder da")], begins=True)

    assert [record.levelno for record in caplog.records if record.name == CHANNEL_LOGGER] == [
        logging.WARNING,
        logging.INFO,
    ]
    read = await channel.read_answer(KEY.tenant_id, "run_lost")
    assert [frame["data"]["delta"] for _entry_id, frame in read] == ["Wieder da"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "ephemeral"),
    [
        (("no", ""), True),
        (("yes", ""), False),
        (("no", "3600 1 300 100"), False),
        (ResponseError("unknown command 'CONFIG'"), False),
        (None, False),
    ],
    ids=["nothing-on-disk", "append-only-file", "snapshots", "refused", "unanswered"],
)
async def test_a_persistent_or_unanswering_broker_is_not_ephemeral(monkeypatch, caplog, answer, ephemeral) -> None:
    """Valkey is asked at each call. Only one without an append-only file and without snapshots keeps nothing on disk;
    one that refuses ``CONFIG GET``, as a managed broker may, or does not answer in time counts as one that writes.
    The first answer costs one line, an info line where nothing reaches a disk and a warning otherwise; the same
    answer again costs none."""
    monkeypatch.setattr(live_channel_valkey, "PUBLISH_TIMEOUT_SECONDS", 0.05)
    channel, config = _answering(fakeredis.FakeServer(), answer)

    with caplog.at_level(logging.INFO, logger=CHANNEL_LOGGER):
        first = await channel.keeps_nothing_on_disk()
        asked_first = list(config.asked)
        second = await channel.keeps_nothing_on_disk()

    assert (first, second) == (ephemeral, ephemeral)
    assert asked_first and config.asked == asked_first * 2, "Valkey was not asked at each call"
    lines = [record.levelno for record in caplog.records if record.name == CHANNEL_LOGGER]
    assert lines == [logging.INFO if ephemeral else logging.WARNING]


@pytest.mark.asyncio
async def test_a_line_in_the_log_tells_each_change_of_the_answer_and_nothing_while_it_stays(caplog) -> None:
    """An info line once Valkey keeps nothing on disk, a warning once it writes and another once the question fails;
    an answer that stays costs nothing, however often a segment asks."""
    channel, config = _answering(fakeredis.FakeServer(), None)
    answers = [("no", ""), ("no", ""), ("yes", ""), ("yes", ""), ResponseError("unknown command 'CONFIG'"), ("no", "")]

    with caplog.at_level(logging.INFO, logger=CHANNEL_LOGGER):
        for answer in answers:
            config.answer = answer
            await channel.keeps_nothing_on_disk()

    assert [record.levelno for record in caplog.records if record.name == CHANNEL_LOGGER] == [
        logging.INFO,
        logging.WARNING,
        logging.WARNING,
        logging.INFO,
    ]


@pytest.mark.asyncio
async def test_an_answer_frame_the_worker_writes_reaches_the_viewer_of_the_api_over_its_answer_wake(
    quick_reader, monkeypatch
) -> None:
    """The way over two processes: the worker's segment appends a bundle to the run's answer stream, the API's tail
    reads it on the wake of kind ``answer``, and the API's viewer gets its frames in order; the worker reads no wake."""
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    server = fakeredis.FakeServer()
    worker, api = _channel(server), _channel(server)
    log = _Log()
    api_hub = TailHub(log.read, job_kind="Test run")
    api_hub.follow(api, progress=api, answers=api)
    reads = 0
    read_answer = api.read_answer

    async def counted(*args: Any) -> Any:
        nonlocal reads
        try:
            return await read_answer(*args)
        finally:
            reads += 1

    api.read_answer = counted
    worker.start()
    api.start()
    try:
        await _until(lambda: api.reading, "the API's reader reads")
        viewer = _viewer(api_hub, log)
        await _until(lambda: reads == 1, "the viewer's join read the run's answer stream, still empty")
        send = answer_sender(worker, tenant_id=KEY.tenant_id, run_id=KEY.run_id, segment_id="seg_1", attempt=1)
        await send([_delta(0), _delta(1, outcome="answer")], True)
        frames = [await viewer.next_frame(5.0), await viewer.next_frame(5.0)]
    finally:
        await api_hub.aclose()
        await api.aclose()
        await worker.aclose()

    assert [(frame["type"], frame["data"]["ordinal"]) for frame in frames if frame is not None] == [
        (ANSWER_DELTA_EVENT, 0),
        (ANSWER_DELTA_EVENT, 1),
    ], "the worker's answer never reached the API's viewer"
    assert (frames[0]["run_id"], frames[1]["data"]["turn_outcome"]) == (KEY.run_id, "answer")
    assert reads == 2, "the frames did not come through the read their answer wake started"
    assert not worker.reading, "the worker read wakes, though it serves no viewer"


@pytest.mark.asyncio
async def test_each_write_valkey_does_not_take_counts_while_the_outage_warns_once(monkeypatch, caplog) -> None:
    """Every write of wakes, progress or an answer that Valkey does not take counts in
    ``inqtrix_live_publish_failures_total``; the outage costs one warning, which names the live text it costs."""
    registry = CollectorRegistry()
    monkeypatch.setattr(metrics_defs, "_active", metrics_defs.build_call_metrics(registry))
    server = fakeredis.FakeServer()
    server.connected = False
    channel = _channel(server)

    with caplog.at_level(logging.WARNING, logger=CHANNEL_LOGGER):
        await _answer_sender(channel, "run_counted")([_Delta(message_id="msg_1", ordinal=0, delta="a")], begins=True)
        await channel.publish([Wake(KEY.tenant_id, "run_counted", 1)])
        await _sender(channel, "run_counted")([ProgressPayload(scope="invocation", scope_id="call_1", seq=1, done=1)])

    assert registry.get_sample_value("inqtrix_live_publish_failures_total") == 3
    warnings = [record for record in caplog.records if record.name == CHANNEL_LOGGER]
    assert [record.levelno for record in warnings] == [logging.WARNING]
    assert "answer" in warnings[0].getMessage(), "the warning does not say that the live answer text is lost"
