"""A stop of a run reaches its segment's body on the process loop at once.

The run's cancel signal makes the frame cancel the body's task; the frame then does the
segment's closing work itself. A cancel the frame did not make leaves its task unchanged,
and a body that waits on the transition lane learns of the stop only through the signal.
"""

from __future__ import annotations

import asyncio
import importlib
import threading
import time
from types import SimpleNamespace

import pytest

from inqtrix import aio
from inqtrix.harness.contracts.events import TOOL_FINISHED_EVENT
from inqtrix.harness.registry import UnknownOperation
from inqtrix.providers.attempts import RetryLog, await_reporting_retries
from tests._process_loop import run_on_configured_loop
from tests._segment_frame import ModelCallBody, TimelineBody, TimelineHandle, TimelineQuota, execute

STOPPED = ["open_calls", "quota:10", "outcome:cancelled", "cancel:client_requested_cancel"]


@pytest.mark.asyncio
async def test_a_stop_during_a_model_call_ends_the_segment_at_once_with_its_closing_work() -> None:
    """One closing work after the stop, the usage booked once, a second stop cuts nothing."""
    timeline: list[str] = []
    handle = TimelineHandle(timeline)

    async def close_thread() -> None:
        timeline.append("close_thread")
        await asyncio.to_thread(handle.cancel_event.set)
        await asyncio.sleep(0.05)
        timeline.append("closed")

    body = ModelCallBody(timeline, close_thread=close_thread)
    frame = asyncio.ensure_future(execute(handle, body, quota=TimelineQuota(timeline)))
    await body.started.wait()
    await asyncio.to_thread(handle.cancel_event.set)
    await asyncio.wait_for(frame, 2)

    assert body.call_cancelled
    assert timeline == [*STOPPED, "close_thread", "closed"]


@pytest.mark.asyncio
async def test_a_cancel_the_frame_did_not_make_books_the_spend_and_ends_nothing_else() -> None:
    """A body cancelled from elsewhere (its lane shut down) ends nothing, yet its spend counts; the error goes on."""
    timeline: list[str] = []

    with pytest.raises(asyncio.CancelledError):
        await execute(
            TimelineHandle(timeline), TimelineBody(timeline, raises=asyncio.CancelledError()),
            quota=TimelineQuota(timeline),
        )

    assert timeline == ["quota:10"]


def test_a_body_on_the_transition_lane_is_stopped_only_through_its_signal() -> None:
    """The lane's thread sees the stop and finishes; the body stops when it leaves the lane."""
    timeline: list[str] = []

    async def scenario() -> None:
        handle = TimelineHandle(timeline)
        on_lane = threading.Event()

        def lane_work() -> None:
            on_lane.set()
            seen = handle.cancel_event.wait(5)
            time.sleep(0.2)
            timeline.append(f"lane saw the stop: {seen}")

        body = ModelCallBody(timeline, lane_work=lane_work)
        frame = asyncio.ensure_future(execute(handle, body, quota=TimelineQuota(timeline)))
        await aio.run_blocking(on_lane.wait, 5)
        handle.cancel_event.set()
        await asyncio.wait_for(frame, 3)
        assert body.call_cancelled

    run_on_configured_loop(scenario())

    assert timeline == ["lane saw the stop: True", *STOPPED, "close_thread"]


@pytest.mark.parametrize("library", ["httpx", "httpx2"])
@pytest.mark.asyncio
async def test_a_stop_reaches_the_transport_of_a_running_provider_call(library: str) -> None:
    """The request in flight sees ``CancelledError`` within a second of the stop."""
    http = importlib.import_module(library)
    timeline: list[str] = []
    handle = TimelineHandle(timeline)
    reached = asyncio.Event()
    cancelled_at: list[float] = []

    async def handler(_request: object) -> object:
        reached.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled_at.append(time.monotonic())
            raise
        return http.Response(200)

    async def provider_call() -> None:
        async with http.AsyncClient(transport=http.MockTransport(handler)) as client:
            await client.post("https://model.invalid/v1/responses")

    async def report(_notice: object) -> None:
        return None

    body = ModelCallBody(timeline, call=lambda: await_reporting_retries(provider_call(), RetryLog(None), report))
    frame = asyncio.ensure_future(execute(handle, body, quota=TimelineQuota(timeline)))
    await reached.wait()
    stopped = time.monotonic()
    await asyncio.to_thread(handle.cancel_event.set)
    await asyncio.wait_for(frame, 2)

    assert cancelled_at and cancelled_at[0] - stopped < 1.0
    assert timeline == [*STOPPED, "close_thread"]


@pytest.mark.asyncio
async def test_open_calls_end_as_outcome_unknown_where_they_may_have_taken_effect() -> None:
    """A started call without an end gets one; a call that is not idempotent may have taken effect."""
    from inqtrix.agents.kernel.algorithm import close_open_calls

    events: list[tuple[str, dict[str, object]]] = []

    class Catalog:
        def operation_for_tool(self, name: str) -> object:
            if name == "write_todos":
                raise UnknownOperation(name)
            return SimpleNamespace(idempotent=name != "write_canvas")

    async def aemit(event_type: str, payload: dict[str, object]) -> None:
        events.append((event_type, payload))

    deps = SimpleNamespace(
        emitted_tool_start_ids={"c1": "web_instant", "c2": "write_canvas", "c3": "write_todos", "c4": "web_instant"},
        emitted_tool_finish_ids={"c1"},
        plugin_registry=Catalog(),
        aemit=aemit,
        review_line_open=False,
    )

    await close_open_calls(deps)
    await close_open_calls(deps)

    assert [(event_type, payload["tool"], payload["tool_call_id"], payload["status"]) for event_type, payload in events] == [
        (TOOL_FINISHED_EVENT, "write_canvas", "c2", "outcome_unknown"),
        (TOOL_FINISHED_EVENT, "write_todos", "c3", "cancelled"),
        (TOOL_FINISHED_EVENT, "web_instant", "c4", "cancelled"),
    ]


@pytest.mark.asyncio
async def test_a_stop_ends_the_review_line_it_left_open_once() -> None:
    """The review's line said it was in progress; the stop ends it, naming the stop, once.

    After a reload the reader replays the stored events only: a line nobody
    ended would stay in progress at a run that has ended.
    """
    from inqtrix.agents.kernel.algorithm import _review_line, close_open_calls

    events: list[dict[str, object]] = []

    async def aemit(event_type: str, payload: dict[str, object]) -> None:
        events.append(payload)

    def deps_for(language: str) -> SimpleNamespace:
        return SimpleNamespace(
            emitted_tool_start_ids={}, emitted_tool_finish_ids=set(), plugin_registry=None,
            aemit=aemit, answer_language=SimpleNamespace(code=language),
            guard_reader_text=lambda text: text, review_line_open=False,
        )

    stopped = deps_for("de")
    await _review_line(stopped, "Prüfung läuft.", final=False)
    await close_open_calls(stopped)
    await close_open_calls(stopped)
    finished = deps_for("en")
    await _review_line(finished, "Review in progress.", final=False)
    await _review_line(finished, "No findings.", final=True)
    await close_open_calls(finished)

    assert [(event["narration_id"], event["text"], event["final"]) for event in events] == [
        ("kernel_deep_review", "Verifikations-Durchlauf: Prüfung läuft.", False),
        ("kernel_deep_review", "Verifikations-Durchlauf: Prüfung abgebrochen.", True),
        ("kernel_deep_review", "Verification pass: Review in progress.", False),
        ("kernel_deep_review", "Verification pass: No findings.", True),
    ]
