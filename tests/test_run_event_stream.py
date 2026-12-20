"""The live part of a run's event stream: frames from the process tail, each through the visibility gate.

The route reads a running run's frames from the tail of its store, never from a thread per viewer. Every
frame passes the gate first, so a revocation ends a flowing stream within a quarter of a second, at the
first frame after it, and a quiet one at its next keepalive. A viewer that stops reading ends at its own
send limit without holding up anyone else.

The answer frames of a run pass the same gate. A stream that connects while the run writes its answer gets
the attempt from its first frame on, after its replay and the live marker; a live gap goes out and the stream
goes on.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx

import inqtrix.research.web_research as web_research_module
from inqtrix.harness.contracts.events import STREAM_LIVE_EVENT
from inqtrix.providers.base import ProviderContext
from inqtrix.runs import event_tail
from inqtrix.server import event_stream
from inqtrix.server.app import create_app
from inqtrix.server.routers import runs as runs_router
from inqtrix.settings import Settings, StorageSettings
from tests import test_bundled_event_stream as bundled
from tests.contract._app import StubLLM, StubSearch, minimal_agent_result, parse_sse_frames
from tests.runs.test_event_tail_hub import _delta
from tests.test_runs_sharing import OWNER, RECIPIENT, make_sharing_client, user_headers

ANSWER = "inqtrix.answer.delta"
GAP = "inqtrix.stream.gap"
COMPLETED = "inqtrix.run.completed"


def _watch_frames(monkeypatch) -> tuple[threading.Event, threading.Event, list[str]]:
    """Watch the frames the stream writes: the live marker went out, a live frame followed it, all types.

    The route writes the replay and the marker, the shared live loop the live frames.
    """
    marker, flowing = threading.Event(), threading.Event()
    written: list[str] = []
    original = runs_router.format_sse_event

    def watched(event: dict[str, Any]) -> str:
        kind = str(event.get("type"))
        if marker.is_set():
            flowing.set()
        if kind == STREAM_LIVE_EVENT:
            marker.set()
        written.append(kind)
        return original(event)

    monkeypatch.setattr(runs_router, "format_sse_event", watched)
    monkeypatch.setattr(event_stream, "format_sse_event", watched)
    return marker, flowing, written


def _stream_in_background(client: Any, run_id: str) -> threading.Thread:
    reader = threading.Thread(
        target=lambda: client.get(f"/v1/runs/{run_id}/events", headers=user_headers(OWNER)),
        daemon=True,
    )
    reader.start()
    return reader


def _submit(client: Any) -> str:
    response = client.post("/v1/runs", json={"question": "Läuft es?"}, headers=user_headers(OWNER))
    assert response.status_code == 202
    return response.json()["run_id"]


def test_a_revocation_ends_a_flowing_stream_within_a_second(monkeypatch) -> None:
    stop = threading.Event()
    client = make_sharing_client(monkeypatch)

    def flowing_run(question: str, **kwargs: Any) -> dict[str, Any]:
        index = 0
        while not stop.wait(0.05):
            kwargs["run_event_sink"]("inqtrix.progress.message", {"message": f"Zeile {index}"})
            index += 1
        return minimal_agent_result()

    monkeypatch.setattr(web_research_module, "run_web_graph", flowing_run)
    _marker, flowing, _written = _watch_frames(monkeypatch)
    with client:
        reader = _stream_in_background(client, _submit(client))
        try:
            assert flowing.wait(timeout=10.0), "the stream never delivered a live frame"
            client.auth_provider.revoke_live = True  # type: ignore[attr-defined]
            revoked = time.monotonic()
            reader.join(timeout=5.0)
            ended = time.monotonic()

            assert not reader.is_alive(), "the flowing stream went on after the revocation"
            assert ended - revoked < 1.0
        finally:
            stop.set()
            client.auth_provider.revoke_live = False  # type: ignore[attr-defined]
            reader.join(timeout=10.0)


def test_a_revocation_ends_a_quiet_stream_at_its_keepalive(monkeypatch) -> None:
    release = threading.Event()
    client = make_sharing_client(monkeypatch)

    def quiet_run(question: str, **kwargs: Any) -> dict[str, Any]:
        assert release.wait(timeout=30.0)
        return minimal_agent_result()

    monkeypatch.setattr(web_research_module, "run_web_graph", quiet_run)
    monkeypatch.setattr(event_stream, "KEEPALIVE_SECONDS", 0.2)
    marker, _flowing, written = _watch_frames(monkeypatch)
    with client:
        reader = _stream_in_background(client, _submit(client))
        try:
            assert marker.wait(timeout=10.0), "the stream never went live"
            client.auth_provider.revoke_live = True  # type: ignore[attr-defined]
            revoked = time.monotonic()
            reader.join(timeout=5.0)
            ended = time.monotonic()

            assert not reader.is_alive(), "the quiet stream went on past its keepalive after the revocation"
            assert ended - revoked < 0.2 + 1.0
            assert "inqtrix.run.completed" not in written, "the run ended the stream, not the revocation"
        finally:
            release.set()
            client.auth_provider.revoke_live = False  # type: ignore[attr-defined]
            reader.join(timeout=10.0)


async def _until(holds: Callable[[], Any], what: str) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 10.0
    while not holds():
        assert loop.time() < deadline, f"never happened: {what}"
        await asyncio.sleep(0.01)


def test_fifty_viewers_of_a_run_take_no_thread_and_cost_reads_by_wake_not_by_viewer(monkeypatch) -> None:
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    release = threading.Event()

    def blocking_run(question: str, **kwargs: Any) -> dict[str, Any]:
        kwargs["run_event_sink"]("inqtrix.progress.message", {"message": "Vorher"})
        assert release.wait(timeout=30.0)
        return minimal_agent_result()

    monkeypatch.setattr(web_research_module, "run_web_graph", blocking_run)
    app = create_app(
        settings=Settings(storage=StorageSettings(backend="memory", database_url="")),
        providers=ProviderContext(llm=StubLLM(), search=StubSearch()),
    )
    store = app.state.container.run_store
    hub = store.tail
    reads: list[tuple[Any, ...]] = []
    read = hub._read_rows  # noqa: SLF001 - count the reads of the tail

    async def counted(*args: Any) -> list[dict[str, Any]]:
        reads.append(args)
        return await read(*args)

    hub._read_rows = counted  # noqa: SLF001

    async def scenario() -> tuple[list[httpx.Response], int, int, int, int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
            run_id = (await http.post("/v1/runs", json={"question": "Viele?"})).json()["run_id"]
            record = store._records[run_id]  # noqa: SLF001 - the run's log
            await _until(
                lambda: any(event["data"].get("message") == "Vorher" for event in record.events),
                "the run is running",
            )
            # One after the other: the request around a stream may borrow a pool thread
            # for a moment and give it back, a stream itself keeps none.
            first = asyncio.create_task(http.get(f"/v1/runs/{run_id}/events"))
            await _until(lambda: hub.viewers(run_id) == 1, "the first viewer joined")
            one_viewer = threading.active_count()
            rest = []
            for count in range(2, 51):
                rest.append(asyncio.create_task(http.get(f"/v1/runs/{run_id}/events")))
                await _until(lambda: hub.viewers(run_id) == count, f"viewer {count} joined")
            fifty_viewers = threading.active_count()
            joined_at, reads_before = record.event_seq, len(reads)
            release.set()
            responses = await asyncio.wait_for(asyncio.gather(first, *rest), 15.0)
            return responses, one_viewer, fifty_viewers, record.event_seq - joined_at, len(reads) - reads_before

    try:
        responses, one_viewer, fifty_viewers, rows_after, reads_after = asyncio.run(scenario())
    finally:
        release.set()

    assert fifty_viewers == one_viewer, "a viewer of the run took a thread"
    assert 0 < reads_after <= rows_after, "the tail read per viewer instead of per wake"
    for response in responses:
        types = [json.loads(data)["type"] for _name, data in parse_sse_frames(response.text) if data]
        assert types[-1] == "inqtrix.run.completed"
        assert types.count("inqtrix.run.completed") == 1


def test_a_viewer_that_stops_reading_ends_at_its_send_limit_and_holds_up_no_other(monkeypatch) -> None:
    monkeypatch.setattr(event_stream, "SEND_TIMEOUT_SECONDS", 0.05)
    closed: list[str] = []

    async def frames(name: str):
        try:
            for index in range(3):
                yield f"data: {index}\n\n"
        finally:
            closed.append(name)

    async def scenario() -> list[dict[str, Any]]:
        delivered: list[dict[str, Any]] = []

        async def stalled_send(message: dict[str, Any]) -> None:
            if message.get("body"):
                await asyncio.Event().wait()

        async def send(message: dict[str, Any]) -> None:
            delivered.append(message)

        async def receive() -> dict[str, Any]:
            await asyncio.Event().wait()
            return {}

        scope = {"type": "http", "asgi": {"spec_version": "2.3"}}
        stalled = event_stream.TimedStreamingResponse(frames("stalled"), media_type="text/event-stream")
        reading = event_stream.TimedStreamingResponse(frames("reading"), media_type="text/event-stream")
        await asyncio.wait_for(
            asyncio.gather(stalled(scope, receive, stalled_send), reading(scope, receive, send)), 5.0
        )
        return delivered

    delivered = asyncio.run(scenario())

    assert sorted(closed) == ["reading", "stalled"], "a stream's generator was left open"
    assert [message.get("body") for message in delivered[1:]] == [b"data: 0\n\n", b"data: 1\n\n", b"data: 2\n\n", b""]


def _run_viewer(app: Any, run_id: str, *, user: Any = OWNER) -> bundled._Viewer:
    """The run's own event stream, driven over ASGI: its body as it arrives."""
    return bundled._Viewer(app, "", user=user, path=f"/v1/runs/{run_id}/events")


def _went_live(viewer: bundled._Viewer) -> bool:
    return any(data.get("type") == STREAM_LIVE_EVENT for _name, data in viewer.frames())


def test_a_reconnect_mid_sentence_gets_the_message_from_its_start(monkeypatch) -> None:
    """A stream that connects while the run writes its answer gets, after its replay and the live marker, the attempt
    from its first frame on, then the frames that follow, each once."""
    finish = threading.Event()
    app, container, _auth = bundled._bundle(monkeypatch, {"Satz": lambda _sink: finish.wait(30)})

    async def scenario() -> list[bundled._Viewer]:
        async with bundled._http(app) as http:
            run_id = await bundled._submit(http, "Satz")
            await bundled._until(bundled._status(http, f"/v1/runs/{run_id}", "running"), "the run runs")
            first = _run_viewer(app, run_id)
            await bundled._until(lambda: _went_live(first), "the first stream went live")
            send = bundled._answer_sender(container, run_id)
            await send([_delta(0), _delta(1)], True)
            await bundled._until(lambda: bundled._ordinals(first.frames()) == [0, 1], "the first stream got the words")
            again = _run_viewer(app, run_id)
            await bundled._until(lambda: bundled._ordinals(again.frames()) == [0, 1], "the reconnect got their start")
            await send([_delta(2, outcome="answer")], False)
            await bundled._until(lambda: bundled._ordinals(again.frames()) == [0, 1, 2], "the reconnect got the next")
            finish.set()
            for viewer in (first, again):
                await asyncio.wait_for(viewer.task, 10.0)
            return [first, again]

    try:
        viewers = asyncio.run(scenario())
    finally:
        finish.set()

    for viewer in viewers:
        types = [data["type"] for _name, data in viewer.frames()]
        assert types.index(STREAM_LIVE_EVENT) < types.index(ANSWER), "an answer frame came before the live marker"
        assert bundled._ordinals(viewer.frames()) == [0, 1, 2], "a frame came twice or not at all"
        assert types[-1] == COMPLETED


def _first_after(frames: list[dict[str, Any]], sequence: int) -> int:
    """Where the first stored event after *sequence* stands among *frames*."""
    return next(index for index, frame in enumerate(frames) if frame.get("sequence", 0) > sequence)


def test_an_answer_frame_waits_for_its_durable_events(monkeypatch) -> None:
    """On the run's own stream an answer frame that follows a stored event the stream has not delivered yet waits for
    it, and goes out right after it."""
    go, finish = threading.Event(), threading.Event()

    def storing(sink: Callable[[str, dict[str, Any]], None]) -> None:
        assert go.wait(timeout=30)
        sink("inqtrix.progress.message", {"message": "Werkzeug fertig"})
        assert finish.wait(timeout=30)

    app, container, _auth = bundled._bundle(monkeypatch, {"Halt": storing})

    async def scenario() -> tuple[bundled._Viewer, list[int], int]:
        async with bundled._http(app) as http:
            run_id = await bundled._submit(http, "Halt")
            await bundled._until(bundled._status(http, f"/v1/runs/{run_id}", "running"), "the run runs")
            viewer = _run_viewer(app, run_id)
            await bundled._until(lambda: _went_live(viewer), "the stream went live")
            await bundled._until(
                lambda: any(row.get("type") == "inqtrix.budget.updated" for _, row in viewer.frames()),
                "the segment's initial budget is stored and delivered",
            )
            stored = container.run_store._records[run_id].event_seq  # noqa: SLF001 - the run's newest stored event
            await bundled._answer_sender(container, run_id)([_delta(0, after=stored + 1)], True)
            await asyncio.sleep(0.3)
            early = bundled._ordinals(viewer.frames())
            go.set()
            await bundled._until(lambda: bundled._ordinals(viewer.frames()) == [0], "the frame went out after its event")
            finish.set()
            await asyncio.wait_for(viewer.task, 10.0)
            return viewer, early, stored

    try:
        viewer, early, stored = asyncio.run(scenario())
    finally:
        go.set()
        finish.set()

    frames = [data for _name, data in viewer.frames()]
    assert early == [], "the frame went out before the stored event it follows"
    assert frames[_first_after(frames, stored)]["data"]["message"] == "Werkzeug fertig"
    assert _first_after(frames, stored) < [frame["type"] for frame in frames].index(ANSWER)


def test_a_live_gap_ends_neither_stream(monkeypatch) -> None:
    """A live gap goes out, and the run's stream goes on with its stored events to its end."""
    finish = threading.Event()

    def finishing(sink: Callable[[str, dict[str, Any]], None]) -> None:
        assert finish.wait(timeout=30)
        sink("inqtrix.progress.message", {"message": "danach"})

    app, container, _auth = bundled._bundle(monkeypatch, {"Lücke": finishing})

    async def scenario() -> tuple[bundled._Viewer, str]:
        async with bundled._http(app) as http:
            run_id = await bundled._submit(http, "Lücke")
            await bundled._until(bundled._status(http, f"/v1/runs/{run_id}", "running"), "the run runs")
            viewer = _run_viewer(app, run_id)
            await bundled._until(lambda: _went_live(viewer), "the stream went live")
            # The run's answer stream no longer holds the attempt's first frames, as after a restart of the channel.
            await bundled._answer_sender(container, run_id)([_delta(2), _delta(3)], True)
            await bundled._until(lambda: GAP in [data["type"] for _n, data in viewer.frames()], "the live gap came")
            finish.set()
            await asyncio.wait_for(viewer.task, 10.0)
            return viewer, run_id

    try:
        viewer, run_id = asyncio.run(scenario())
    finally:
        finish.set()

    frames = [data for _name, data in viewer.frames()]
    gap = next(frame for frame in frames if frame["type"] == GAP)
    assert gap == {
        "type": GAP,
        "run_id": run_id,
        "scope": "live",
        "message": {"message_id": "msg_1", "attempt": 1},
        "requested_ordinal": 0,
        "earliest_ordinal": 2,
    }
    later = frames[frames.index(gap) + 1 :]
    assert [frame["data"].get("message") for frame in later if frame["type"] == "inqtrix.progress.message"] == ["danach"]
    assert later[-1]["type"] == COMPLETED, "the live gap ended the stream"


def test_an_answer_frame_after_revocation_is_not_delivered(monkeypatch) -> None:
    """Scenario (9) for answer frames: a share that ends while the run writes its answer ends its recipient's stream
    within a quarter of a second, at the first frame after it; the frames written later never reach it."""
    finish = threading.Event()
    app, container, _auth = bundled._bundle(monkeypatch, {"Geteilt": lambda _sink: finish.wait(30)})

    async def scenario() -> tuple[bundled._Viewer, float, int]:
        async with bundled._http(app) as http:
            run_id = await bundled._submit(http, "Geteilt")
            share_id = await bundled._share(http, run_id)
            await bundled._until(bundled._status(http, f"/v1/runs/{run_id}", "running"), "the run runs")
            viewer = _run_viewer(app, run_id, user=RECIPIENT)
            await bundled._until(lambda: _went_live(viewer), "the recipient's stream went live")
            stop, written = asyncio.Event(), []
            writer = asyncio.create_task(bundled._write_answer(bundled._answer_sender(container, run_id), stop, written))
            try:
                await bundled._until(lambda: len(bundled._ordinals(viewer.frames())) >= 3, "answer frames flow")
                loop = asyncio.get_running_loop()
                assert (await http.delete(f"/v1/shares/{share_id}")).status_code == 204
                revoked, at_revocation = loop.time(), len(written)
                await asyncio.wait_for(viewer.task, 5.0)
                took = loop.time() - revoked
            finally:
                stop.set()
                await writer
            return viewer, took, at_revocation

    try:
        viewer, took, at_revocation = asyncio.run(scenario())
    finally:
        finish.set()

    assert took < 1.0, f"the stream went on {took:.2f} s after the share ended"
    # Within the gate's window of a quarter of a second, at one frame every 50 ms, a few frames may still pass.
    assert max(bundled._ordinals(viewer.frames())) < at_revocation + 10, "answer frames went on after the share ended"
