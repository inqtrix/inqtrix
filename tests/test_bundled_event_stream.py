"""One event stream per browser: the user's invalidations, runs and indexing jobs in one response.

``GET /v1/events/stream`` names every subscription with the cursor it resumes after. Each one is served as
its own stream is, each frame names its subscription in ``stream``, and one frame gate serves the whole
response. A run or job the user may not see gets ``inqtrix.stream.unavailable`` and nothing else; the end of
a run ends its subscription alone; a gap of stored events ends the response, a live gap nothing; and no
stream takes a thread. A run's answer frames pass the same gate, and a subscription that joins while the run
writes its answer gets the attempt from its first frame on.
"""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from collections.abc import Callable
from typing import Any

import httpx

import inqtrix.research.web_research as web_research_module
from inqtrix.runs import event_tail
from inqtrix.runs.live_channel import answer_sender
from inqtrix.server import event_stream
from inqtrix.server.routers import runs as runs_router
from tests.contract._app import minimal_agent_result, parse_sse_frames
from tests.runs.test_event_tail_hub import _delta
from tests.test_indexing_routes import make_indexing_client
from tests.test_runs_sharing import OWNER, RECIPIENT, USER_ID_HEADER, user_headers

UNAVAILABLE = "inqtrix.stream.unavailable"
LIVE = "inqtrix.stream.live"
COMPLETED = "inqtrix.run.completed"
ANSWER = "inqtrix.answer.delta"
GAP = "inqtrix.stream.gap"

Sink = Callable[[str, dict[str, Any]], None]


def _bundle(monkeypatch, bodies: dict[str, Callable[[Sink], None]] | None = None) -> tuple[Any, Any, Any]:
    """An app with the run, indexing and bundled event routes; a run's question picks the body it runs."""
    from inqtrix.server.routers import events as events_router  # the route under test

    def run(question: str, **kwargs: Any) -> dict[str, Any]:
        body = (bodies or {}).get(question)
        if body is not None:
            body(kwargs["run_event_sink"])
        return minimal_agent_result()

    monkeypatch.setattr(web_research_module, "run_web_graph", run)
    client = make_indexing_client()
    container = client.app.state.container
    client.app.include_router(runs_router.build_router(container))
    client.app.include_router(events_router.build_router(container))
    return client.app, container, client.auth_provider


def _http(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver", headers=user_headers(OWNER)
    )


async def _until(holds: Callable[[], Any], what: str, *, seconds: float = 10.0) -> None:
    """Wait until *holds* (a check, or a coroutine function) holds, for *seconds* at most."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while True:
        held = holds()
        if asyncio.iscoroutine(held):
            held = await held
        if held:
            return
        assert loop.time() < deadline, f"never happened: {what}"
        await asyncio.sleep(0.01)


async def _submit(http: httpx.AsyncClient, question: str, *, user: uuid.UUID = OWNER) -> str:
    response = await http.post("/v1/runs", json={"question": question}, headers=user_headers(user))
    assert response.status_code == 202, response.text
    return response.json()["run_id"]


def _status(http: httpx.AsyncClient, path: str, status: str, *, user: uuid.UUID = OWNER) -> Callable[[], Any]:
    async def reached() -> bool:
        return (await http.get(path, headers=user_headers(user))).json().get("status") == status

    return reached


async def _collection(http: httpx.AsyncClient) -> str:
    response = await http.post("/v1/knowledge/collections", json={"name": "Bündel"})
    assert response.status_code in (200, 201), response.text
    return response.json()["id"]


def _job(container: Any, collection_id: str, work: Callable[[Any], None]) -> str:
    return container.indexing_service.job_store.submit(
        collection_id=collection_id,
        collection_name="Bündel",
        embedding_model="stub-embed-8",
        created_by_user_id=OWNER,
        created_by_tenant_id="default",
        work=work,
    )["job_id"]


def _two_documents(handle: Any) -> None:
    handle.begin(2)
    handle.progress(completed_documents=1)
    handle.progress(completed_documents=2)
    handle.complete()


def _frames(text: str) -> list[tuple[str | None, dict[str, Any]]]:
    """The frames of an SSE body as (event name, data), keepalives left out."""
    return [(name, json.loads(data)) for name, data in parse_sse_frames(text) if data]


def _of(frames: list[tuple[str | None, dict[str, Any]]], stream: str) -> list[dict[str, Any]]:
    return [data for _name, data in frames if data.get("stream") == stream]


class _Viewer:
    """One bundled stream, or with *path* a run's own, driven over ASGI: its body as it arrives, and a way to hang up."""

    def __init__(self, app: Any, query: str, *, user: uuid.UUID = OWNER, path: str = "/v1/events/stream") -> None:
        self.text = ""
        self._asked = False
        self._gone = asyncio.Event()
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": query.encode(),
            "root_path": "",
            "headers": [(b"host", b"testserver"), (USER_ID_HEADER.lower().encode(), str(user).encode())],
            "client": ("testclient", 50000),
            "server": ("testserver", 80),
        }
        self.task = asyncio.create_task(app(scope, self._receive, self._send))

    async def _receive(self) -> dict[str, Any]:
        if not self._asked:
            self._asked = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await self._gone.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: dict[str, Any]) -> None:
        if message["type"] == "http.response.body":
            self.text += message.get("body", b"").decode()

    def frames(self) -> list[tuple[str | None, dict[str, Any]]]:
        return _frames(self.text)

    def live(self, stream: str) -> bool:
        """Whether *stream*'s live marker arrived."""
        return any(frame.get("type") == LIVE for frame in _of(self.frames(), stream))

    async def hang_up(self) -> None:
        self._gone.set()
        await asyncio.wait_for(self.task, 10.0)


def _answer_sender(container: Any, run_id: str) -> Any:
    """How a segment of *run_id* sends its answer over the app's live channel, under the tenant its viewers watch."""
    record = container.run_store._records[run_id]  # noqa: SLF001 - the tenant of the run's tail
    return answer_sender(
        container.live_channel,
        tenant_id=record.created_by_tenant_id or "default",
        run_id=run_id,
        segment_id="seg_1",
        attempt=1,
    )


def _ordinals(
    frames: list[tuple[str | None, dict[str, Any]]], stream: str | None = None, *, message: str = "msg_1"
) -> list[int]:
    """The ordinals of the answer frames of *message*, the one a test writes, among *frames*, of *stream* where it
    names one, in order. A research run that completes sends its finished answer as a message of its own, whose
    frames do not count here."""
    return [
        data["data"]["ordinal"]
        for _name, data in frames
        if data.get("type") == ANSWER
        and data["data"]["message"]["message_id"] == message
        and (stream is None or data.get("stream") == stream)
    ]


async def _write_answer(send: Any, stop: asyncio.Event, written: list[int]) -> None:
    """Write the run's answer, one frame every 50 ms, until *stop*; *written* counts the frames sent."""
    ordinal = 0
    while not stop.is_set():
        await send([_delta(ordinal)], ordinal == 0)
        written.append(ordinal)
        ordinal += 1
        await asyncio.sleep(0.05)


async def _share(http: httpx.AsyncClient, run_id: str) -> str:
    """Share *run_id* with the recipient, who accepts; the share's id."""
    granted = await http.post(
        "/v1/shares",
        json={"resource_type": "run", "resource_id": run_id, "invitees": [{"user_id": str(RECIPIENT), "permission": "view"}]},
    )
    assert granted.status_code == 201, granted.text
    share_id = granted.json()["data"][0]["id"]
    accepted = await http.post(f"/v1/shares/{share_id}/accept", headers=user_headers(RECIPIENT))
    assert accepted.status_code == 200, accepted.text
    return share_id


def test_two_runs_and_a_job_share_one_stream_each_frame_named_and_each_from_its_cursor(monkeypatch) -> None:
    def three_lines(sink: Sink) -> None:
        for index in range(3):
            sink("inqtrix.progress.message", {"message": f"Zeile {index}"})

    app, container, _auth = _bundle(monkeypatch, {"Erster": three_lines, "Zweiter": three_lines})

    async def scenario() -> tuple[dict[str, str], httpx.Response, list[str]]:
        async with _http(app) as http:
            first, second = await _submit(http, "Erster"), await _submit(http, "Zweiter")
            job_id = _job(container, await _collection(http), _two_documents)
            for run_id in (first, second):
                await _until(_status(http, f"/v1/runs/{run_id}", "completed"), f"{run_id} ended")
            await _until(_status(http, f"/v1/knowledge/indexing-jobs/{job_id}", "completed"), "the job ended")
            alone = {
                f"run:{first}": (await http.get(f"/v1/runs/{first}/events?after=2")).text,
                f"run:{second}": (await http.get(f"/v1/runs/{second}/events?after=0")).text,
                f"job:{job_id}": (
                    await http.get(f"/v1/knowledge/indexing-jobs/{job_id}/events", headers={"Last-Event-ID": "1"})
                ).text,
            }
            bundled = await asyncio.wait_for(
                http.get(f"/v1/events/stream?runs={first}:2,{second}:0&jobs={job_id}:1"), 10.0
            )
            return alone, bundled, [first, second, job_id]

    alone, bundled, (first, _second, job_id) = asyncio.run(scenario())

    assert bundled.status_code == 200, bundled.text
    frames = _frames(bundled.text)
    assert {data["stream"] for _name, data in frames} == set(alone), "a frame without its subscription's name"
    for stream, text in alone.items():
        own = [(name, data) for name, data in frames if data["stream"] == stream]
        expected = _frames(text)
        assert expected, f"{stream} delivers nothing on its own stream"
        assert [(name, {k: v for k, v in data.items() if k != "stream"}) for name, data in own] == expected
    assert _of(frames, f"run:{first}")[0]["prev_sequence"] == 2
    assert _of(frames, f"run:{first}")[0]["sequence"] == 3
    assert _of(frames, f"job:{job_id}")[0]["sequence"] == 2


def test_a_run_and_a_job_of_another_user_get_the_unavailable_frame_and_nothing_else(monkeypatch) -> None:
    app, container, _auth = _bundle(monkeypatch)

    async def scenario() -> tuple[httpx.Response, str, str, str]:
        async with _http(app) as http:
            foreign = await _submit(http, "Fremd")
            own = await _submit(http, "Eigen", user=RECIPIENT)
            job_id = _job(container, await _collection(http), _two_documents)
            await _until(_status(http, f"/v1/runs/{foreign}", "completed"), "the other user's run ended")
            await _until(_status(http, f"/v1/runs/{own}", "completed", user=RECIPIENT), "the own run ended")
            await _until(_status(http, f"/v1/knowledge/indexing-jobs/{job_id}", "completed"), "the job ended")
            response = await asyncio.wait_for(
                http.get(f"/v1/events/stream?runs={foreign}:0,{own}:0&jobs={job_id}:0", headers=user_headers(RECIPIENT)),
                10.0,
            )
            return response, foreign, own, job_id

    response, foreign, own, job_id = asyncio.run(scenario())

    assert response.status_code == 200, response.text
    frames = _frames(response.text)
    assert _of(frames, f"run:{foreign}") == [{"type": UNAVAILABLE, "stream": f"run:{foreign}"}]
    assert _of(frames, f"job:{job_id}") == [{"type": UNAVAILABLE, "stream": f"job:{job_id}"}]
    assert response.text.count(foreign) == 1, "a frame of another user's run went out"
    assert response.text.count(job_id) == 1, "a frame of another user's job went out"
    assert _of(frames, f"run:{own}")[-1]["type"] == COMPLETED


def test_a_run_whose_share_ends_mid_stream_becomes_unavailable_and_the_others_go_on(monkeypatch) -> None:
    stop, finish_own = threading.Event(), threading.Event()

    def flowing(sink: Sink) -> None:
        index = 0
        while not stop.wait(0.05):
            sink("inqtrix.progress.message", {"message": f"Zeile {index}"})
            index += 1

    def quiet(_sink: Sink) -> None:
        assert finish_own.wait(timeout=30)

    app, _container, _auth = _bundle(monkeypatch, {"Geteilt": flowing, "Eigen": quiet})

    async def scenario() -> tuple[_Viewer, str, str]:
        async with _http(app) as http:
            shared = await _submit(http, "Geteilt")
            own = await _submit(http, "Eigen", user=RECIPIENT)
            granted = await http.post(
                "/v1/shares",
                json={
                    "resource_type": "run",
                    "resource_id": shared,
                    "invitees": [{"user_id": str(RECIPIENT), "permission": "view"}],
                },
            )
            assert granted.status_code == 201, granted.text
            share_id = granted.json()["data"][0]["id"]
            accepted = await http.post(f"/v1/shares/{share_id}/accept", headers=user_headers(RECIPIENT))
            assert accepted.status_code == 200, accepted.text
            await _until(_status(http, f"/v1/runs/{own}", "running", user=RECIPIENT), "the own run runs")
            viewer = _Viewer(app, f"runs={shared}:0,{own}:0", user=RECIPIENT)
            await _until(lambda: viewer.live(f"run:{shared}") and viewer.live(f"run:{own}"), "both runs went live")
            assert (await http.delete(f"/v1/shares/{share_id}")).status_code == 204
            await _until(
                lambda: _of(viewer.frames(), f"run:{shared}")[-1]["type"] == UNAVAILABLE,
                "the run whose share ended became unavailable",
            )
            finish_own.set()
            await asyncio.wait_for(viewer.task, 10.0)
            return viewer, shared, own

    try:
        viewer, shared, own = asyncio.run(scenario())
    finally:
        stop.set()
        finish_own.set()

    shared_frames = _of(viewer.frames(), f"run:{shared}")
    assert shared_frames[-1] == {"type": UNAVAILABLE, "stream": f"run:{shared}"}
    assert [frame.get("type") for frame in shared_frames].count(UNAVAILABLE) == 1
    assert _of(viewer.frames(), f"run:{own}")[-1]["type"] == COMPLETED, "the other subscription did not go on"


def test_a_revocation_ends_the_whole_flowing_stream_within_a_second(monkeypatch) -> None:
    stop = threading.Event()

    def flowing(sink: Sink) -> None:
        index = 0
        while not stop.wait(0.05):
            sink("inqtrix.progress.message", {"message": f"Zeile {index}"})
            index += 1

    app, _container, auth = _bundle(monkeypatch, {"Fließend": flowing})

    async def scenario() -> float:
        async with _http(app) as http:
            run_id = await _submit(http, "Fließend")
            viewer = _Viewer(app, f"runs={run_id}:0&user_after=")

            def flows() -> bool:
                frames = _of(viewer.frames(), f"run:{run_id}")
                marks = [index for index, frame in enumerate(frames) if frame.get("type") == LIVE]
                return bool(marks) and len(frames) > marks[0] + 1

            await _until(flows, "live frames flow")
            loop = asyncio.get_running_loop()
            auth.revoke_live = True
            revoked = loop.time()
            await asyncio.wait_for(viewer.task, 5.0)
            return loop.time() - revoked

    try:
        took = asyncio.run(scenario())
    finally:
        stop.set()
        auth.revoke_live = False

    assert took < 1.0, f"the flowing stream went on {took:.2f} s after the revocation"


def test_a_revocation_ends_the_whole_quiet_stream_at_its_keepalive(monkeypatch) -> None:
    release = threading.Event()

    def quiet(_sink: Sink) -> None:
        assert release.wait(timeout=30)

    app, _container, auth = _bundle(monkeypatch, {"Ruhig": quiet})
    monkeypatch.setattr(event_stream, "KEEPALIVE_SECONDS", 0.2)

    async def scenario() -> tuple[float, str]:
        async with _http(app) as http:
            run_id = await _submit(http, "Ruhig")
            viewer = _Viewer(app, f"runs={run_id}:0&user_after=")
            await _until(lambda: viewer.live(f"run:{run_id}"), "the stream went live")
            loop = asyncio.get_running_loop()
            auth.revoke_live = True
            revoked = loop.time()
            await asyncio.wait_for(viewer.task, 5.0)
            return loop.time() - revoked, viewer.text

    try:
        took, text = asyncio.run(scenario())
    finally:
        release.set()
        auth.revoke_live = False

    assert took < 0.2 + 1.0, f"the quiet stream went on {took:.2f} s after the revocation"
    assert COMPLETED not in text, "the run ended the stream, not the revocation"


def test_a_gap_frame_of_one_subscription_ends_the_whole_stream(monkeypatch) -> None:
    go, finish = threading.Event(), threading.Event()

    def bursting(sink: Sink) -> None:
        assert go.wait(timeout=30)
        sink("inqtrix.progress.message", {"message": "zu viel"})
        assert finish.wait(timeout=30)

    def quiet(_sink: Sink) -> None:
        assert finish.wait(timeout=30)

    app, container, _auth = _bundle(monkeypatch, {"Voll": bursting, "Ruhig": quiet})
    # The first live row overflows its viewer's queue: that viewer gets the gap frame.
    monkeypatch.setattr(event_tail, "QUEUE_FRAME_LIMIT", 0)
    hub = container.run_store.tail

    async def scenario() -> tuple[_Viewer, str, str, tuple[int, int]]:
        async with _http(app) as http:
            full, calm = await _submit(http, "Voll"), await _submit(http, "Ruhig")
            for run_id in (full, calm):
                await _until(_status(http, f"/v1/runs/{run_id}", "running"), f"{run_id} runs")
            viewer = _Viewer(app, f"runs={full}:0,{calm}:0&user_after=")
            await _until(lambda: viewer.live(f"run:{full}") and viewer.live(f"run:{calm}"), "both runs went live")
            go.set()
            await asyncio.wait_for(viewer.task, 10.0)
            return viewer, full, calm, (hub.viewers(full), hub.viewers(calm))

    try:
        viewer, full, calm, left = asyncio.run(scenario())
    finally:
        go.set()
        finish.set()

    frames = [data for _name, data in viewer.frames()]
    replayed = [frame["sequence"] for frame in frames if frame.get("stream") == f"run:{full}" and "sequence" in frame]
    assert frames[-1] == {
        "type": "inqtrix.stream.gap",
        "run_id": full,
        "scope": "durable",
        "after": replayed[-1],
        "stream": f"run:{full}",
    }
    assert COMPLETED not in viewer.text
    assert left == (0, 0), "the ended stream kept its place at a tail"


def test_the_end_of_one_run_ends_only_its_subscription(monkeypatch) -> None:
    finish_first, go_second = threading.Event(), threading.Event()

    def first(_sink: Sink) -> None:
        assert finish_first.wait(timeout=30)

    def second(sink: Sink) -> None:
        assert go_second.wait(timeout=30)
        sink("inqtrix.progress.message", {"message": "nach dem Ersten"})

    app, container, _auth = _bundle(monkeypatch, {"Erster": first, "Zweiter": second})
    hub = container.run_store.tail

    async def scenario() -> tuple[_Viewer, str, str]:
        async with _http(app) as http:
            one, two = await _submit(http, "Erster"), await _submit(http, "Zweiter")
            for run_id in (one, two):
                await _until(_status(http, f"/v1/runs/{run_id}", "running"), f"{run_id} runs")
            viewer = _Viewer(app, f"runs={one}:0,{two}:0")
            await _until(lambda: viewer.live(f"run:{one}") and viewer.live(f"run:{two}"), "both runs went live")
            finish_first.set()
            await _until(lambda: hub.viewers(one) == 0, "the stream left the tail of the run that ended")
            go_second.set()
            await asyncio.wait_for(viewer.task, 10.0)
            return viewer, one, two

    try:
        viewer, one, two = asyncio.run(scenario())
    finally:
        finish_first.set()
        go_second.set()

    frames = [data for _name, data in viewer.frames()]
    end_of_one = frames.index(next(f for f in _of(viewer.frames(), f"run:{one}") if f["type"] == COMPLETED))
    later = [
        index
        for index, frame in enumerate(frames)
        if frame["stream"] == f"run:{two}" and frame.get("data", {}).get("message") == "nach dem Ersten"
    ]
    assert later, "the end of one run ended the whole stream"
    assert end_of_one < later[0]
    assert frames[-1]["stream"] == f"run:{two}" and frames[-1]["type"] == COMPLETED


def test_sixty_four_subscriptions_are_served_and_sixty_five_are_refused(monkeypatch) -> None:
    app, _container, _auth = _bundle(monkeypatch)
    unknown = [f"run_unbekannt{index}:0" for index in range(65)]

    async def scenario() -> None:
        async with _http(app) as http:

            async def get(query: str) -> httpx.Response:
                # A stream with the user's invalidations open never ends by itself: bounded.
                return await asyncio.wait_for(http.get(f"/v1/events/stream?{query}"), 10.0)

            for query in ("runs=" + ",".join(unknown[:64]), "runs=" + ",".join(unknown[:63]) + "&jobs=ix_unbekannt:0"):
                served = await get(query)
                assert served.status_code == 200, served.text
                assert [data["type"] for _name, data in _frames(served.text)] == [UNAVAILABLE] * 64
            assert (await get("runs=" + ",".join(unknown))).status_code == 400
            assert (await get("runs=" + ",".join(unknown[:64]) + "&user_after=")).status_code == 400, (
                "the user's invalidations count as a subscription"
            )

    asyncio.run(scenario())


def test_the_users_invalidations_come_in_the_same_stream(monkeypatch) -> None:
    release = threading.Event()

    def quiet(_sink: Sink) -> None:
        assert release.wait(timeout=30)

    app, container, _auth = _bundle(monkeypatch, {"Ruhig": quiet})
    invalidations = container.user_event_store

    async def scenario() -> tuple[_Viewer, str, int, int]:
        async with _http(app) as http:
            run_id = await _submit(http, "Ruhig")
            cursor = await invalidations.current_cursor(tenant_id="default")
            viewer = _Viewer(app, f"runs={run_id}:0&user_after={cursor}")
            await _until(lambda: viewer.live(f"run:{run_id}"), "the run went live")
            appended = invalidations.append_nowait(
                tenant_id="default",
                target_user_id=OWNER,
                scope="skills",
                resource_type="skill_template",
                resource_id="skill_buendel",
            )
            await _until(lambda: "skill_buendel" in viewer.text, "the invalidation arrived")
            await viewer.hang_up()
            return viewer, run_id, cursor, appended.id

    try:
        viewer, run_id, cursor, appended = asyncio.run(scenario())
    finally:
        release.set()

    frames = viewer.frames()
    user = [(name, data) for name, data in frames if data.get("stream") == "user"]
    assert user[0] == ("ready", {"user_id": str(OWNER), "cursor": str(cursor), "stream": "user"})
    assert (
        "invalidate",
        {"scope": "skills", "resource_type": "skill_template", "resource_id": "skill_buendel", "stream": "user"},
    ) in user
    assert f"id: {appended}\n" in viewer.text
    assert viewer.live(f"run:{run_id}"), "the run's frames did not come in the same stream"


def test_twenty_bundled_streams_take_no_thread(monkeypatch) -> None:
    monkeypatch.setattr(event_tail, "FALLBACK_POLL_SECONDS", 3600.0)
    release, started = threading.Event(), threading.Event()

    def quiet(_sink: Sink) -> None:
        assert release.wait(timeout=30)

    def held(handle: Any) -> None:
        handle.begin(1)
        started.set()
        assert release.wait(timeout=30)
        handle.complete()

    app, container, _auth = _bundle(monkeypatch, {"Viele": quiet})
    runs_hub = container.run_store.tail
    jobs_hub = container.indexing_service.job_store.tail
    invalidations = container.user_event_store

    async def scenario() -> tuple[int, int, tuple[int, int]]:
        async with _http(app) as http:
            run_id = await _submit(http, "Viele")
            job_id = _job(container, await _collection(http), held)
            await _until(started.is_set, "the job runs")
            await _until(_status(http, f"/v1/runs/{run_id}", "running"), "the run runs")
            cursor = await invalidations.current_cursor(tenant_id="default")
            query = f"runs={run_id}:0&jobs={job_id}:0&user_after={cursor}"
            # One after the other: the request around a stream may borrow a pool thread for a moment
            # and give it back, a stream itself keeps none.
            viewers = [_Viewer(app, query)]
            await _until(lambda: viewers[0].live(f"run:{run_id}"), "the first stream is live")
            one = threading.active_count()
            for count in range(2, 21):
                viewers.append(_Viewer(app, query))
                await _until(lambda: viewers[-1].live(f"run:{run_id}"), f"stream {count} is live")
            assert runs_hub.viewers(run_id) == 20 and jobs_hub.viewers(job_id) == 20
            twenty = threading.active_count()
            invalidations.append_nowait(tenant_id="default", target_user_id=OWNER, scope="skills")
            await _until(
                lambda: all('"scope":"skills"' in viewer.text for viewer in viewers),
                "every stream got the invalidation from its wake",
            )
            for viewer in viewers:
                await viewer.hang_up()
            return one, twenty, (runs_hub.viewers(run_id), jobs_hub.viewers(job_id))

    try:
        one, twenty, left = asyncio.run(scenario())
    finally:
        release.set()

    assert twenty == one, "a bundled stream took a thread"
    assert left == (0, 0), "a stream that ended kept its place at a tail"


def test_a_reconnect_mid_sentence_gets_the_message_from_its_start(monkeypatch) -> None:
    """A subscription that connects while the run writes its answer gets, after its replay and the run's live marker,
    the attempt from its first frame on, then the frames that follow, each once."""
    finish = threading.Event()
    app, container, _auth = _bundle(monkeypatch, {"Satz": lambda _sink: finish.wait(30)})

    async def scenario() -> tuple[list[_Viewer], str]:
        async with _http(app) as http:
            run_id = await _submit(http, "Satz")
            await _until(_status(http, f"/v1/runs/{run_id}", "running"), "the run runs")
            stream = f"run:{run_id}"
            first = _Viewer(app, f"runs={run_id}:0")
            await _until(lambda: first.live(stream), "the first stream went live")
            send = _answer_sender(container, run_id)
            await send([_delta(0), _delta(1)], True)
            await _until(lambda: _ordinals(first.frames(), stream) == [0, 1], "the first stream got the first words")
            again = _Viewer(app, f"runs={run_id}:0")
            await _until(lambda: _ordinals(again.frames(), stream) == [0, 1], "the reconnect got the message's start")
            await send([_delta(2, outcome="answer")], False)
            await _until(lambda: _ordinals(again.frames(), stream) == [0, 1, 2], "the reconnect got the next words")
            finish.set()
            for viewer in (first, again):
                await asyncio.wait_for(viewer.task, 10.0)
            return [first, again], stream

    try:
        viewers, stream = asyncio.run(scenario())
    finally:
        finish.set()

    for viewer in viewers:
        types = [data["type"] for data in _of(viewer.frames(), stream)]
        assert types.index(LIVE) < types.index(ANSWER), "an answer frame came before the run's live marker"
        assert _ordinals(viewer.frames(), stream) == [0, 1, 2], "a frame came twice or not at all"
        assert types[-1] == COMPLETED


def test_an_answer_frame_waits_for_its_durable_events(monkeypatch) -> None:
    """In the bundled stream too, an answer frame that follows a stored event its subscription has not delivered yet
    waits for it, and goes out right after it."""
    go, finish = threading.Event(), threading.Event()

    def storing(sink: Sink) -> None:
        assert go.wait(timeout=30)
        sink("inqtrix.progress.message", {"message": "Werkzeug fertig"})
        assert finish.wait(timeout=30)

    app, container, _auth = _bundle(monkeypatch, {"Halt": storing})

    async def scenario() -> tuple[_Viewer, str, list[int], int]:
        async with _http(app) as http:
            run_id = await _submit(http, "Halt")
            await _until(_status(http, f"/v1/runs/{run_id}", "running"), "the run runs")
            stream = f"run:{run_id}"
            viewer = _Viewer(app, f"runs={run_id}:0")
            await _until(lambda: viewer.live(stream), "the subscription went live")
            await _until(
                lambda: any(row.get("type") == "inqtrix.budget.updated" for row in _of(viewer.frames(), stream)),
                "the segment's initial budget is stored and delivered",
            )
            stored = container.run_store._records[run_id].event_seq  # noqa: SLF001 - the run's newest stored event
            await _answer_sender(container, run_id)([_delta(0, after=stored + 1)], True)
            await asyncio.sleep(0.3)
            early = _ordinals(viewer.frames(), stream)
            go.set()
            await _until(lambda: _ordinals(viewer.frames(), stream) == [0], "the frame went out after its event")
            finish.set()
            await asyncio.wait_for(viewer.task, 10.0)
            return viewer, stream, early, stored

    try:
        viewer, stream, early, stored = asyncio.run(scenario())
    finally:
        go.set()
        finish.set()

    frames = _of(viewer.frames(), stream)
    assert early == [], "the frame went out before the stored event it follows"
    first_after = next(index for index, frame in enumerate(frames) if frame.get("sequence", 0) > stored)
    assert frames[first_after]["data"]["message"] == "Werkzeug fertig"
    assert first_after < [frame["type"] for frame in frames].index(ANSWER)


def test_a_live_gap_ends_neither_stream(monkeypatch) -> None:
    """A live gap of one run ends neither its subscription nor the response nor the other subscription: the stored
    events of both runs go on to their ends."""
    finish = threading.Event()

    def finishing(sink: Sink) -> None:
        assert finish.wait(timeout=30)
        sink("inqtrix.progress.message", {"message": "danach"})

    app, container, _auth = _bundle(monkeypatch, {"Lücke": finishing, "Daneben": finishing})

    async def scenario() -> tuple[_Viewer, str, str]:
        async with _http(app) as http:
            gapped, other = await _submit(http, "Lücke"), await _submit(http, "Daneben")
            for run_id in (gapped, other):
                await _until(_status(http, f"/v1/runs/{run_id}", "running"), f"{run_id} runs")
            viewer = _Viewer(app, f"runs={gapped}:0,{other}:0")
            await _until(lambda: viewer.live(f"run:{gapped}") and viewer.live(f"run:{other}"), "both runs went live")
            # The run's answer stream no longer holds the attempt's first frames, as after a restart of the channel.
            await _answer_sender(container, gapped)([_delta(2), _delta(3)], True)
            await _until(lambda: GAP in [f["type"] for f in _of(viewer.frames(), f"run:{gapped}")], "the live gap came")
            finish.set()
            await asyncio.wait_for(viewer.task, 10.0)
            return viewer, gapped, other

    try:
        viewer, gapped, other = asyncio.run(scenario())
    finally:
        finish.set()

    frames = _of(viewer.frames(), f"run:{gapped}")
    gap = next(frame for frame in frames if frame["type"] == GAP)
    assert gap == {
        "type": GAP,
        "run_id": gapped,
        "scope": "live",
        "message": {"message_id": "msg_1", "attempt": 1},
        "requested_ordinal": 0,
        "earliest_ordinal": 2,
        "stream": f"run:{gapped}",
    }
    later = frames[frames.index(gap) + 1 :]
    assert [frame["data"].get("message") for frame in later if frame["type"] == "inqtrix.progress.message"] == ["danach"]
    assert later[-1]["type"] == COMPLETED, "the live gap ended the run's subscription"
    assert _of(viewer.frames(), f"run:{other}")[-1]["type"] == COMPLETED, "the live gap ended the other subscription"
    assert _ordinals(viewer.frames()) == [], "frames of an attempt without its start went out"


def test_an_answer_frame_after_revocation_is_not_delivered(monkeypatch) -> None:
    """Scenario (9) for answer frames: a share that ends while the run writes its answer makes the run unavailable to
    its recipient within a quarter of a second, at the first frame after it, and no answer frame of it follows."""
    finish = threading.Event()
    app, container, _auth = _bundle(monkeypatch, {"Geteilt": lambda _sink: finish.wait(30)})

    async def scenario() -> tuple[_Viewer, str, float]:
        async with _http(app) as http:
            run_id = await _submit(http, "Geteilt")
            share_id = await _share(http, run_id)
            await _until(_status(http, f"/v1/runs/{run_id}", "running"), "the run runs")
            stream = f"run:{run_id}"
            viewer = _Viewer(app, f"runs={run_id}:0", user=RECIPIENT)
            await _until(lambda: viewer.live(stream), "the recipient's stream went live")
            stop, written = asyncio.Event(), []
            writer = asyncio.create_task(_write_answer(_answer_sender(container, run_id), stop, written))
            try:
                await _until(lambda: len(_ordinals(viewer.frames(), stream)) >= 3, "answer frames reach the recipient")
                loop = asyncio.get_running_loop()
                assert (await http.delete(f"/v1/shares/{share_id}")).status_code == 204
                revoked = loop.time()
                await asyncio.wait_for(viewer.task, 5.0)
                took = loop.time() - revoked
            finally:
                stop.set()
                await writer
            return viewer, stream, took

    try:
        viewer, stream, took = asyncio.run(scenario())
    finally:
        finish.set()

    assert took < 1.0, f"answer frames went on {took:.2f} s after the share ended"
    assert _of(viewer.frames(), stream)[-1] == {"type": UNAVAILABLE, "stream": stream}, "a frame followed the end"
