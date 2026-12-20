"""A call shows that it lives while it waits for a provider, without a word of its own.

The liveness observer at the provider attempt hook counts each attempt, each announced retry
and the time of the last activity into the count the running scope bound; where no scope bound
one it counts nothing. A request that outlives its scope counts into nothing, without a line in
the log, while an observer that fails at the hook still logs its traceback. A call that reports
nothing itself still sends a frame with its liveness
as soon as it reaches a provider, also in a segment as the host opens it: both callers of the
call path bind the call to the segment's publisher, and the frame reaches the run's progress.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from inqtrix.agents.kernel.deps import acall_operation
from inqtrix.harness import dispatch, invocation_for
from inqtrix.harness.contracts.operations import ModelToolSpec
from inqtrix.harness.contracts.progress import Liveness, LivenessCount, bind_liveness
from inqtrix.harness.runtime.tool_binding import build_model_tools
from inqtrix.providers.attempts import (
    AttemptInfo,
    AttemptOutcome,
    bind_attempt_observer,
    call_with_retries,
    provider_attempt,
)
from inqtrix.providers.liveness import LivenessObserver
from inqtrix.runs import live_channel
from inqtrix.runs.live_channel import LocalLiveChannel
from tests.harness.dispatch_probe import ProbeOut, catalog, completed, invocation, segment, spec
from tests.harness.progress_probe import loop_turns, probe_publisher
from tests.runs.progress_segment import end_segment, memory_store, open_segment

pytestmark = pytest.mark.usefixtures("standalone_provider_calls")


_ATTEMPT = AttemptInfo(
    purpose="",
    provider="Probe",
    model="m",
    operation="chat",
    attempt=1,
    estimated_input_tokens=0,
    max_output_tokens=None,
)


async def _provider_call() -> str:
    """One logical provider call through the attempt hook, answered at once: what a gateway call is to the hook."""

    async def send(_settlement) -> str:
        return "ok"

    return await call_with_retries(
        send,
        provider_label="Probe",
        model="m",
        operation="chat",
        deadline=time.monotonic() + 5.0,
        outer_deadline=None,
        timeout_label="Probe",
    )


def test_the_observer_counts_attempts_retries_and_the_last_activity_into_the_bound_count():
    observer = LivenessObserver(clock=iter([10.0, 11.0, 12.0, 13.0]).__next__)
    count = LivenessCount()

    with bind_liveness(count):
        ticket = observer.before_attempt(_ATTEMPT)
        observer.after_attempt(ticket, AttemptOutcome("failed", retry={"status_code": 503}))
        ticket = observer.before_attempt(replace(_ATTEMPT, attempt=2))
        observer.after_attempt(ticket, AttemptOutcome("ok"))

    assert count.liveness() == Liveness(provider_calls=2, retries=1, last_attempt_at=13.0)


def test_where_no_scope_bound_a_count_the_observer_counts_nothing():
    observer = LivenessObserver(clock=lambda: 10.0)

    ticket = observer.before_attempt(_ATTEMPT)
    observer.after_attempt(ticket, AttemptOutcome("ok"))

    assert ticket is None


@pytest.mark.asyncio
async def test_every_provider_attempt_reaches_the_bound_count_without_an_observer_of_the_caller():
    count = LivenessCount()

    with bind_liveness(count):
        assert await _provider_call() == "ok"

    assert (count.provider_calls, count.retries) == (1, 0)
    assert count.last_attempt_at is not None


@pytest.mark.asyncio
async def test_an_attempt_that_outlives_its_scope_ends_quietly_while_a_failing_observer_still_logs_its_traceback(
    caplog,
):
    """A cancel that cleans up a call's task ends the call's scope while its request runs on. That request, and the
    retry its failure announced, count into a scope that sends nothing more: no error and no line in the log. An
    observer that fails at the same hook, after the request or before the retry, still logs its traceback."""
    publisher, _clock, _sent = probe_publisher()
    began, release = asyncio.Event(), asyncio.Event()

    class Broken:
        def before_attempt(self, info: AttemptInfo) -> object:
            if info.attempt == 2:
                raise RuntimeError("observer bug before the retry")
            return None

        def after_attempt(self, ticket: object, outcome: AttemptOutcome) -> None:
            raise RuntimeError("observer bug after the request")

    async def request() -> None:
        with bind_attempt_observer(Broken()):
            for attempt in (1, 2):  # the request, then its retry
                async with provider_attempt(
                    replace(_ATTEMPT, attempt=attempt), label="Probe", deadline=time.monotonic() + 5.0
                ):
                    began.set()
                    await release.wait()

    with publisher.bind("invocation", "call_1"):
        running = asyncio.create_task(request())  # the task's context binds the scope's liveness
        await began.wait()
    release.set()  # the scope ended; its request ends after it
    await running

    logged = [
        (record.getMessage(), record.exc_info[0] if record.exc_info else None)
        for record in caplog.records
        if record.name == "inqtrix.providers.attempts"
    ]
    assert logged == [
        ("Provider attempt observer failed after the request", RuntimeError),
        ("Provider attempt observer failed before the request", RuntimeError),
    ], "an attempt that outlived its scope logged a traceback, or a failing observer logged none"


@pytest.mark.asyncio
async def test_a_call_that_reports_nothing_shows_its_liveness_as_soon_as_it_reaches_a_provider():
    publisher, _clock, sent = probe_publisher()

    async def handler(payload, call):
        await _provider_call()
        await publisher.pump()  # the publisher's turn, while the call still runs
        return completed(ProbeOut(text=payload.text))

    await dispatch(
        catalog(spec("probe.read", handler)),
        "probe.read",
        {"text": "x"},
        invocation("probe.read", call_id="call_1"),
        segment(),
        progress=publisher.invocation,
    )

    first = sent.frames[0]
    assert (first.scope, first.scope_id, first.operation_id, first.final) == ("invocation", "call_1", "probe.read", False)
    assert (first.stage, first.done, first.liveness.provider_calls, first.liveness.retries) == (None, None, 1, 0)


class _ToolHost:
    """The host a bound tool asks: it admits the call and builds nothing of its own; its segment is *ctx*."""

    def __init__(self, registry, ctx) -> None:
        self.registry, self.ctx = registry, ctx

    async def refusal(self, spec):
        return None

    async def prepare(self, spec, tool_call_id, args):
        return None

    def failure_text(self, spec, error):
        return None

    def failure_artifact(self, spec, args):
        return None

    def invocation_for(self, spec, tool_call_id, args):
        return invocation_for(self.registry, spec.operation_id, args, run_id=self.ctx.run_id, tool_call_id=tool_call_id)

    def context(self):
        return self.ctx

    async def project(self, spec, result, args):
        return None

    async def archive_text(self, title, text):
        return "art_1"

    def archive_pointer(self, ref):
        return ref

    async def offload_if_bulky(self, tool_name, text):
        return text


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["model_tool", "host_call"])
async def test_in_an_opened_segment_a_call_that_reports_nothing_shows_its_liveness_in_the_runs_progress(
    monkeypatch, caller, standalone_provider_calls
):
    from langgraph.prebuilt import ToolRuntime

    channel = LocalLiveChannel()
    monkeypatch.setattr(live_channel, "_active", channel)
    store = memory_store()
    seen: list[dict] = []
    ended = asyncio.Event()

    async def handler(payload, call):
        await _provider_call()
        await loop_turns()  # the publisher's turn, while the call still runs
        seen.append(await channel.read_progress("default", call.invocation.run_id))
        return completed(ProbeOut(text=payload.text))

    registry = catalog(replace(spec("probe.read", handler), model_tool=ModelToolSpec(name="probe_tool", description="Read.")))

    async def work(handle) -> None:
        ctx = (await open_segment(store, handle)).context
        if caller == "host_call":
            deps = SimpleNamespace(plugin_registry=registry, execution=ctx)
            await acall_operation(deps, "probe.read", {"text": "x"}, purpose="probe")
        else:
            (tool,) = build_model_tools(registry, {"probe.read"}, lambda _context: _ToolHost(registry, ctx))
            runtime = ToolRuntime(state={}, context=None, config={}, stream_writer=None, tool_call_id="call_1", store=None)
            await tool.ainvoke({"type": "tool_call", "id": "call_1", "name": "probe_tool", "args": {"text": "x", "runtime": runtime}})
        await end_segment(handle)
        ended.set()

    async def bound_work(handle):
        from inqtrix.harness.contracts.budget import bind_budget_guard

        with bind_budget_guard(standalone_provider_calls, subject=None):
            await work(handle)

    store.submit(mode="research", workflow_contract=1, question="q", stack_name="default", work=bound_work)
    try:
        await asyncio.wait_for(ended.wait(), 5.0)
    finally:
        await store.aclose()

    assert seen[0], f"the {caller} reported no progress to its run"
    (frame,) = seen[0].values()
    data = frame["data"]
    assert (data["scope"], data["operation_id"], data["final"]) == ("invocation", "probe.read", False)
    assert (data["liveness"]["provider_calls"], data["liveness"]["retries"]) == (1, 0)
