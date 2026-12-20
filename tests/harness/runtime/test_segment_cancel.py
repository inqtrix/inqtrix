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
from contextlib import aclosing
from types import SimpleNamespace

from inqtrix.harness.contracts.budget import BudgetMeter
import pytest

from inqtrix import aio
from inqtrix.harness.contracts.events import TOOL_FINISHED_EVENT
from inqtrix.harness.contracts.model import ModelRequest, ModelRoute
from inqtrix.harness.contracts.segments import SegmentCounters
from inqtrix.harness.registry import UnknownOperation
from inqtrix.providers.attempts import bind_attempt_observer
from inqtrix.providers.gateway import ModelGateway
from inqtrix.settings import AgentPlatformSettings
from tests._process_loop import run_on_configured_loop
from tests._segments import kernel_phases, stream_context
from tests._segment_frame import ModelCallBody, TimelineBody, TimelineHandle, TimelineQuota, execute
from tests.providers._stream_contract import AttemptRecorder, Request, ScriptedStreamProvider, text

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

    body = ModelCallBody(timeline, call=provider_call)
    frame = asyncio.ensure_future(execute(handle, body, quota=TimelineQuota(timeline)))
    await reached.wait()
    stopped = time.monotonic()
    await asyncio.to_thread(handle.cancel_event.set)
    await asyncio.wait_for(frame, 2)

    assert cancelled_at and cancelled_at[0] - stopped < 1.0
    assert timeline == [*STOPPED, "close_thread"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("standalone_provider_calls")
async def test_a_stop_mid_stream_closes_the_providers_stream_as_unknown() -> None:
    """A stop while the model's answer streams ends the segment as stopped: the provider's stream is
    closed at once, its attempt's receipt is unknown, and nothing sends it again."""
    timeline: list[str] = []
    handle = TimelineHandle(timeline)
    request = Request(deltas=(text("Die Zölle "),), silent=True)
    provider = ScriptedStreamProvider(request)
    route = ModelRoute(purpose="agent_kernel", model="gpt-6.1-terra", timeout_seconds=30)
    gateway = ModelGateway(provider, models=None, platform=AgentPlatformSettings(), timeout_seconds=30)
    seen = AttemptRecorder()
    first_delta = asyncio.Event()

    async def stream_the_turn() -> None:
        with bind_attempt_observer(seen):
            turn = ModelRequest(route=route, messages=({"role": "user", "content": "Wie stehen die Zölle?"},))
            async with aclosing(gateway.stream(turn)) as deltas:
                async for _delta in deltas:
                    first_delta.set()

    body = ModelCallBody(timeline, call=stream_the_turn)
    frame = asyncio.ensure_future(execute(handle, body, quota=TimelineQuota(timeline)))
    # Bounded: a stream that never delivers would leave the test waiting for ever.
    await asyncio.wait_for(first_delta.wait(), 2)
    await asyncio.to_thread(handle.cancel_event.set)
    await asyncio.wait_for(frame, 2)

    assert body.call_cancelled
    assert (request.closed, seen.statuses, provider.requests) == (True, ["unknown"], [])
    assert timeline == [*STOPPED, "close_thread"]


@pytest.mark.asyncio
async def test_an_end_whose_writing_fails_leaves_its_call_to_the_next_closing() -> None:
    """A call ends once its end is written, as in the stream: a write that fails leaves the call open."""
    from inqtrix.harness.runtime.segment import close_open_calls

    async def unreachable(event_type: str, payload: dict[str, object]) -> None:
        raise ConnectionError("The event store is unreachable.")

    counters = SegmentCounters(emitted_tool_start_ids={"call_a": "web_instant"})

    with pytest.raises(ConnectionError):
        await close_open_calls(counters, unreachable, None, None)

    assert "call_a" not in counters.emitted_tool_finish_ids


@pytest.mark.asyncio
async def test_open_calls_end_as_outcome_unknown_where_they_may_have_taken_effect() -> None:
    """A started call without an end gets one; a call that is not idempotent may have taken effect."""
    from inqtrix.harness.runtime.segment import close_open_calls

    events: list[tuple[str, dict[str, object]]] = []

    class Catalog:
        def operation_for_tool(self, name: str) -> object:
            if name == "write_todos":
                raise UnknownOperation(name)
            return SimpleNamespace(operation_id=f"probe.{name}", idempotent=name != "write_canvas")

    async def aemit(event_type: str, payload: dict[str, object]) -> None:
        events.append((event_type, payload))

    counters = SegmentCounters(
        emitted_tool_start_ids={"c1": "web_instant", "c2": "write_canvas", "c3": "write_todos", "c4": "web_instant"},
        emitted_tool_finish_ids={"c1"},
    )

    await close_open_calls(counters, aemit, Catalog(), None)
    await close_open_calls(counters, aemit, Catalog(), None)

    assert [
        (event_type, payload["tool"], payload.get("operation_id"), payload["invocation_id"], payload["outcome"])
        for event_type, payload in events
    ] == [
        (TOOL_FINISHED_EVENT, "write_canvas", "probe.write_canvas", "c2", "outcome_unknown"),
        (TOOL_FINISHED_EVENT, "write_todos", None, "c3", "cancelled"),
        (TOOL_FINISHED_EVENT, "web_instant", "probe.web_instant", "c4", "cancelled"),
    ]


@pytest.mark.asyncio
async def test_a_call_the_stop_ended_keeps_its_last_position_and_counts_no_facts() -> None:
    """A call the stop ended has no result: its end counts no facts and names no warning, and keeps where its
    last frame stood. What its frames counted on the way stays with them."""
    from inqtrix.harness.contracts.progress import FactKey, FinalProgress, ProgressUnit, ToolFinishedPayload
    from inqtrix.harness.runtime.segment import close_open_calls
    from tests.harness.progress_probe import probe_publisher

    publisher, _clock, sent = probe_publisher()
    with publisher.bind("invocation", "call_open", operation_id="documents.analyze") as call:
        call.update(stage="read", done=2, total=5, unit=ProgressUnit.WINDOW, facts={FactKey.SOURCES: 3})
        call.warn("window_skipped")
    await publisher.pump()
    events: list[tuple[str, dict[str, object]]] = []

    async def aemit(event_type: str, payload: dict[str, object]) -> None:
        events.append((event_type, payload))

    counters = SegmentCounters(
        emitted_tool_start_ids={"call_open": "analyze_document"}, tool_call_ordinals={"call_open": 3}
    )

    await close_open_calls(counters, aemit, None, publisher)

    [(event_type, payload)] = events
    finished = ToolFinishedPayload.model_validate(payload)
    last = sent.frames[-1]
    assert (event_type, last.final) == (TOOL_FINISHED_EVENT, True)
    assert (finished.invocation_id, finished.tool, finished.call_ordinal, finished.outcome) == (
        "call_open", "analyze_document", 3, "cancelled",
    )
    assert finished.final_progress == FinalProgress(stage=last.stage, done=last.done, total=last.total, unit=last.unit)
    assert (dict(finished.result_facts), finished.warnings) == ({}, ())


@pytest.mark.asyncio
async def test_a_stop_while_a_calls_end_is_written_leaves_the_call_for_the_stop_to_end() -> None:
    """A call has ended once its end is written: a stop in the writing leaves it open, and the stop ends it."""
    from inqtrix.harness.runtime.segment import close_open_calls
    from inqtrix.harness.runtime.stream import observe_update

    events: list[tuple[str, dict[str, object]]] = []

    async def aemit(event_type: str, payload: dict[str, object]) -> None:
        if event_type == TOOL_FINISHED_EVENT and payload["outcome"] == "ok":
            raise asyncio.CancelledError
        events.append((event_type, payload))

    segment = stream_context(aemit, counters=SegmentCounters(emitted_tool_start_ids={"call_a": "web_instant"}))
    reply = SimpleNamespace(type="tool", tool_call_id="call_a", name="web_instant", status="success", content="Result.")

    with pytest.raises(asyncio.CancelledError):
        await observe_update(segment, {"tools": {"messages": [reply]}}, lambda: {}, {}, result_calls=frozenset())
    await close_open_calls(segment.counters, aemit, None, None)

    assert [(payload["invocation_id"], payload["outcome"]) for _, payload in events] == [("call_a", "cancelled")]


@pytest.mark.asyncio
async def test_a_call_whose_start_was_never_written_gets_no_end() -> None:
    """A stop while a call's start is written leaves no started call: the stop ends no row a reader never saw."""
    from inqtrix.harness.runtime.segment import close_open_calls
    from inqtrix.harness.runtime.stream import observe_update
    from inqtrix.harness.contracts.events import TOOL_STARTED_EVENT

    events: list[tuple[str, dict[str, object]]] = []

    async def aemit(event_type: str, payload: dict[str, object]) -> None:
        if event_type == TOOL_STARTED_EVENT:
            raise asyncio.CancelledError
        events.append((event_type, payload))

    segment = stream_context(aemit)
    call = SimpleNamespace(type="ai", id="message", tool_calls=[{"id": "call_a", "name": "web_instant", "args": {}}])

    with pytest.raises(asyncio.CancelledError):
        await observe_update(segment, {"model": {"messages": [call]}}, lambda: {}, {}, result_calls=frozenset())
    await close_open_calls(segment.counters, aemit, None, None)

    assert events == []


@pytest.mark.asyncio
async def test_a_stop_after_the_completed_record_sends_its_own() -> None:
    """The body sent ``completed`` and a stop then ended the run: the stop's record follows, readers take the last.

    Another exit of the same segment sends no second record.
    """
    from inqtrix.agents.kernel.algorithm import _send_kernel_outcome, _send_stopped_outcome
    from inqtrix.agents.kernel.deps import KernelDeps
    from inqtrix.harness.contracts.events import OUTCOME_EVENT
    from tests.agents._agent_helpers import record_events

    events: list[tuple[str, dict[str, object]]] = []
    deps = record_events(KernelDeps(
        run_id="run_outcome", control=None, platform=None, llm=None, model=None, reasoning_effort=None, timeout=1,
    ), events)

    await _send_kernel_outcome(deps, final="completed")
    await _send_kernel_outcome(deps, final="failed")
    await _send_stopped_outcome(deps, "cancelled")

    assert [payload["final"] for kind, payload in events if kind == OUTCOME_EVENT] == ["completed", "cancelled"]


@pytest.mark.asyncio
async def test_a_stop_ends_through_the_runtime_the_calls_its_segment_left_open() -> None:
    """The kernel's closing hands the calls its stopped segment left open to the runtime, which
    ends each of them once."""
    from inqtrix.agents.kernel.algorithm import _close_open_calls
    from inqtrix.agents.kernel.deps import KernelDeps
    from inqtrix.harness.runtime.segment import KernelSegmentRunner

    ended: list[tuple[str, object, object]] = []

    async def aemit(event_type: str, payload: dict[str, object]) -> None:
        ended.append((event_type, payload.get("invocation_id"), payload.get("outcome")))

    deps = KernelDeps(
        run_id="run_open", control=None, platform=None, llm=None, model=None, reasoning_effort=None,
        timeout=1, aevent_sink=aemit, execution=SimpleNamespace(progress=None),
    )
    deps.counters.emitted_tool_start_ids["call_open"] = "web_instant"
    runtime = KernelSegmentRunner(graphs=None, checkpointer=None, control=None, run_store=None, probe=None)  # type: ignore[arg-type]

    await _close_open_calls(deps, runtime)
    await _close_open_calls(deps, runtime)

    assert ended == [(TOOL_FINISHED_EVENT, "call_open", "cancelled")]


@pytest.mark.asyncio
async def test_a_stop_ends_the_review_line_it_left_open_once() -> None:
    """The review's line said it was in progress; the stop ends it, naming the stop, once.

    After a reload the reader replays the stored events only: a line nobody
    ended would stay in progress at a run that has ended.
    """
    from inqtrix.agents.kernel.algorithm import KERNEL_PHASES, _close_open_calls
    from inqtrix.agents.kernel.deps import KernelDeps
    from inqtrix.harness.contracts.narration import RelatedKey
    from inqtrix.harness.runtime.segment import KernelSegmentRunner

    events: list[dict[str, object]] = []
    # The runtime ends the calls; this segment started none.
    runtime = KernelSegmentRunner(graphs=None, checkpointer=None, control=None, run_store=None, probe=None)  # type: ignore[arg-type]

    async def aemit(event_type: str, payload: dict[str, object]) -> None:
        events.append(payload)

    def deps_for(language: str) -> KernelDeps:
        deps = KernelDeps(
            run_id="run_review", control=None, platform=None, llm=None, model=None, reasoning_effort=None,
            timeout=1, aevent_sink=aemit, phase_ids=frozenset(phase.phase_id for phase in KERNEL_PHASES),
            execution=SimpleNamespace(progress=None),
        )
        deps.answer_language = SimpleNamespace(code=language)
        return deps

    stopped = deps_for("de")
    await stopped.review_line("change", "kernel_review_running", final=False)
    await _close_open_calls(stopped, runtime)
    await _close_open_calls(stopped, runtime)
    finished = deps_for("en")
    await finished.review_line("change", "kernel_review_running", final=False)
    await finished.review_line(
        "finding", "kernel_review_finished", final=True,
        related=(RelatedKey(kind="entity", key="run_review:outcome"),),
    )
    await _close_open_calls(finished, runtime)

    # Every line of the pass belongs to its phase; the closing one names the outcome record.
    review = {"kind": "phase", "key": "review"}
    assert [
        (event["narration_id"], event["kind"], event["template_key"], event["language"], event["related"], event["final"])
        for event in events
    ] == [
        ("kernel_deep_review", "change", "kernel_review_running", "de", [review], False),
        ("kernel_deep_review", "change", "kernel_review_stopped", "de", [review], True),
        ("kernel_deep_review", "change", "kernel_review_running", "en", [review], False),
        (
            "kernel_deep_review", "finding", "kernel_review_finished", "en",
            [review, {"kind": "entity", "key": "run_review:outcome"}], True,
        ),
    ]
    assert {event["phase_id"] for event in events} == {"review"}


class _StoppedGraph:
    """A graph whose stream ends the way *end* says: by raising it, or with the updates it holds."""

    def __init__(self, end: BaseException | list[dict]) -> None:
        self._end = end

    def astream(self, graph_input, **kwargs):
        async def updates():
            if isinstance(self._end, BaseException):
                raise self._end
            for update in self._end:
                yield ("updates", update)

        return updates()


@pytest.mark.parametrize(
    ("end", "expected"),
    [
        ("recursion", {"kind": "failed"}),
        ("tool_budget", {"kind": "limit", "limit_kind": "tool_calls", "attempted": 31, "batch_size": 3}),
        ("schema", {"kind": "schema_invalid"}),
        ("tokens", {"kind": "limit", "limit_kind": "budget"}),
        ("other", {"kind": "failed"}),
        ("parked", {"kind": "parked"}),
        ("completed", {"kind": "completed"}),
    ],
)
@pytest.mark.asyncio
async def test_the_stream_says_how_a_segment_ended(end: str, expected: dict) -> None:
    """Every way a segment's stream ends maps to its outcome, the counts of an overflowing turn
    included; the outcome reads the thread through the reader it was handed."""
    from langchain.agents.structured_output import StructuredOutputValidationError
    from langgraph.errors import GraphRecursionError

    from inqtrix.harness.runtime.middleware.tool_budget import KernelToolBudgetExceeded
    from inqtrix.harness.runtime.segment import run_stream
    from inqtrix.harness.contracts.errors import BudgetExhausted

    ends = {
        "recursion": GraphRecursionError("step limit"),
        "tool_budget": KernelToolBudgetExceeded(attempted=31, limit=30, batch_size=3),
        "schema": StructuredOutputValidationError("Result", RuntimeError("no result"), SimpleNamespace()),
        "tokens": BudgetExhausted(BudgetMeter.INPUT_TOKENS, 100, 101),
        "other": RuntimeError("the graph broke"),
        "parked": [{"__interrupt__": [SimpleNamespace(id="interrupt_1", value={"kind": "children"})]}],
        "completed": [{"model": {"messages": []}}],
    }

    async def observe(update):
        return list(update.get("__interrupt__", []))

    async def thread():
        return "the thread's view"

    outcome = await run_stream(
        _StoppedGraph(ends[end]), None, config={}, context=None, observe=observe, durability="sync", thread=thread,
    )

    assert {name: getattr(outcome, name) for name in expected} == expected
    assert [(parked.interrupt_id, parked.kind) for parked in outcome.interrupts] == (
        [("interrupt_1", "children")] if end == "parked" else []
    )
    assert await outcome.thread() == "the thread's view"
    if end in {"recursion", "tool_budget", "schema", "tokens", "other"}:
        assert outcome.error is ends[end]


@pytest.mark.asyncio
async def test_resuming_does_not_subtract_the_checkpoint_from_the_remaining_budget() -> None:
    """An old checkpoint can be far beyond the remaining invocation's technical bound."""
    import contextlib

    from inqtrix.harness.runtime.segment import run_segment
    from inqtrix.harness.contracts.segments import SegmentCounters, SegmentRequest

    happened: list[str] = []

    class Graph:
        async def aget_state(self, config):
            return SimpleNamespace(values={"messages": []}, metadata={"step": 400}, next=("model",), tasks=(), config={})

        def astream(self, *args, **kwargs):
            happened.append(f"stream with {kwargs['config']['recursion_limit']}")
            return _StoppedGraph([]).astream(*args, **kwargs)

    class Graphs:
        def graph(self, variant, checkpointer):
            return Graph()

    async def restore(view):
        happened.append(f"restore at step {view.step}")

    async def first_input():
        happened.append("first input")
        return []

    async def resume_value(parked):
        happened.append("resume")

    async def before_stream():
        happened.append("before stream")

    outcome = await run_segment(
        SegmentRequest(
            run_id="run",
            variant=None,  # type: ignore[arg-type]
            config={"configurable": {"thread_id": "run"}},
            context=SimpleNamespace(counters=SegmentCounters(), phases=kernel_phases(), inbox=None, limits=SimpleNamespace(max_concurrency=4)),  # type: ignore[arg-type]
            remaining_calls=1,
            result_calls=frozenset(),
            execution_snapshot=dict,
            presentations={},
            restore=restore,
            first_input=first_input,
            resume_value=resume_value,
            before_stream=before_stream,
        ),
        graphs=Graphs(),
        checkpointer=None,
        control=None,  # type: ignore[arg-type]
        run_store=None,
        probe=lambda: contextlib.nullcontext([]),
    )

    assert (outcome.kind, outcome.limit_kind, outcome.error) == ("completed", None, None)
    assert happened == ["restore at step 401", "before stream", "stream with 18"]
    assert (await outcome.thread()).step == 401


@pytest.mark.asyncio
async def test_a_stop_of_the_run_leaves_the_stream_as_itself() -> None:
    """A stop is no outcome: it leaves as the exception it is, so the frame ends the run."""
    from inqtrix.harness.runtime.segment import run_stream
    from inqtrix.harness.contracts.errors import AgentCancelled

    async def observe(update):
        return []

    async def thread():
        return None

    with pytest.raises(AgentCancelled):
        await run_stream(
            _StoppedGraph(AgentCancelled("stopped")), None, config={}, context=None, observe=observe,
            durability="sync", thread=thread,
        )


@pytest.mark.asyncio
async def test_a_fenced_writer_cannot_return_the_successors_thread_for_archiving():
    from inqtrix.harness.contracts.ports import RunAttemptFenced
    from inqtrix.harness.runtime.segment import run_stream

    error = RunAttemptFenced(expected_attempt=1, current_attempt=2, status="running")
    with pytest.raises(RunAttemptFenced) as raised:
        await run_stream(
            _StoppedGraph(error), None, config={}, context=None, observe=None,
            durability="sync", thread=None,
        )
    assert raised.value is error
