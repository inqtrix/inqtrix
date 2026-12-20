"""The progress contract holds what it promises.

A scope sends at most one frame a second, except its first frame, a new stage, a new warning
and its end; the run sends its changed scopes together, once a second, and wakes the viewers of
the run and of each ancestor once per bundle. The durable end of a call keeps the position of its
last frame, and the end of a phase leaves the calls in it open. A frame carries no free text but
the title of a reference. A reporter used after its call ended raises, and a call without an
event path marks its span and sends nothing.
"""

from __future__ import annotations

from collections import Counter
from types import SimpleNamespace

import pytest

import inqtrix.harness.progress as progress_module
from inqtrix.harness import dispatch
from inqtrix.harness.contracts.progress import FactKey, FinalProgress, ProgressPayload, ProgressUnit
from inqtrix.harness.progress import ProgressOutOfScope, ProgressPublisher, SpanProgressReporter
from inqtrix.runs.live_channel import LocalLiveChannel, Wake, progress_sender
from tests.harness.dispatch_probe import ProbeEvents, ProbeOut, catalog, completed, invocation, segment, spec
from tests.harness.progress_probe import Clock, probe_publisher


@pytest.mark.asyncio
async def test_a_scope_sends_at_most_one_frame_a_second_but_its_first_a_new_stage_a_warning_and_its_end():
    publisher, clock, sent = probe_publisher()
    with publisher.bind("invocation", "call_1", operation_id="documents.analyze") as call:
        call.update(stage="read", done=1, total=12, unit=ProgressUnit.WINDOW)
        await publisher.pump()
        for done in range(2, 8):
            clock.now += 0.125
            call.update(done=done)
            await publisher.pump()
        assert [frame.done for frame in sent.frames] == [1]
        clock.now += 0.25
        await publisher.pump()
        clock.now += 0.125
        call.update(stage="merge")
        await publisher.pump()
        clock.now += 0.125
        call.warn("window_skipped")
        await publisher.pump()
    await publisher.pump()

    assert [(frame.seq, frame.stage, frame.done, frame.warnings, frame.final) for frame in sent.frames] == [
        (1, "read", 1, (), False),
        (2, "read", 7, (), False),
        (3, "merge", 7, (), False),
        (4, "merge", 7, ("window_skipped",), False),
        (5, "merge", 7, ("window_skipped",), True),
    ]


@pytest.mark.asyncio
async def test_the_run_sends_its_changed_scopes_together_once_a_second():
    """One bundle is one write and one wake for the run and its ancestors, whatever the number of scopes."""
    publisher, clock, sent = probe_publisher()
    with (
        publisher.bind("invocation", "call_a") as first,
        publisher.bind("invocation", "call_b") as second,
        publisher.bind("phase", "search") as phase,
    ):
        reporters = (first, second, phase)
        for reporter in reporters:
            reporter.update(done=0)
        await publisher.pump()
        for done in range(1, 8):
            clock.now += 0.125
            for reporter in reporters:
                reporter.update(done=done)
            await publisher.pump()
        clock.now += 0.125
        await publisher.pump()

        assert [sorted((frame.scope_id, frame.done) for frame in bundle) for bundle in sent.bundles] == [
            [("call_a", 0), ("call_b", 0), ("search", 0)],
            [("call_a", 7), ("call_b", 7), ("search", 7)],
        ]


@pytest.mark.asyncio
async def test_the_run_and_each_ancestor_are_woken_once_per_bundle_never_once_per_frame():
    """Three scopes changing eight times a second wake the run and its parent once each a second, not per frame."""
    channel, clock = LocalLiveChannel(), Clock()
    wakes: list[Wake] = []
    channel.listen(wakes.append)
    send = progress_sender(
        channel, tenant_id="default", run_id="run_child", ancestor_run_ids=("run_parent",), segment_id="seg_1", attempt=1
    )
    publisher = ProgressPublisher(send, clock=clock)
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

    progress_wakes = Counter(wake.run_id for wake in wakes if wake.kind == "progress")
    assert progress_wakes == {"run_child": 2, "run_parent": 2}, "the wake went out per frame, not per bundle"
    assert all(wake.kind == "progress" and wake.tenant_id == "default" for wake in wakes)


@pytest.mark.asyncio
async def test_a_calls_end_keeps_the_position_of_its_last_frame_and_nothing_else():
    """The finished event folds stage, count, total and unit; its facts and warnings come from the result alone."""
    publisher, clock, sent = probe_publisher()
    with publisher.bind("invocation", "call_1", operation_id="documents.analyze") as call:
        call.update(stage="read", done=3, total=12, unit=ProgressUnit.WINDOW, facts={FactKey.SOURCES: 2})
        call.warn("window_skipped")
        await publisher.pump()
        clock.now += 0.25
        call.update(done=5)
    folded = FinalProgress(stage="read", done=5, total=12, unit=ProgressUnit.WINDOW)
    # Folded where the call ended, before its last frame went out: that frame carries the same position.
    assert publisher.final_progress("invocation", "call_1") == folded
    await publisher.pump()

    last = sent.frames[-1]
    assert (last.final, dict(last.facts), last.warnings) == (True, {FactKey.SOURCES: 2}, ("window_skipped",))
    assert FinalProgress(stage=last.stage, done=last.done, total=last.total, unit=last.unit) == folded
    assert publisher.final_progress("invocation", "call_1") == folded
    assert set(FinalProgress.model_fields) == {"stage", "done", "total", "unit"}
    assert publisher.final_progress("invocation", "call_that_reported_nothing") is None


@pytest.mark.asyncio
async def test_the_end_of_a_phase_leaves_the_calls_in_it_open():
    publisher, _clock, sent = probe_publisher()
    with publisher.bind("invocation", "call_1") as call:
        with publisher.bind("phase", "search") as phase:
            phase.update(done=1)
            call.update(done=1)
        call.update(done=2)
        await publisher.pump()

        assert sorted((frame.scope_id, frame.done, frame.final) for frame in sent.frames) == [
            ("call_1", 2, False),
            ("search", 1, True),
        ]


@pytest.mark.asyncio
async def test_a_phase_binding_is_never_the_current_reporter_and_its_end_sends_the_phases_last_frame():
    """A phase opened by one call and ended by another binds nothing in between: the calls bind their own."""
    from contextlib import ExitStack

    from inqtrix.harness.contracts.progress import current_liveness
    from inqtrix.harness.progress import current_progress, phase_progress

    publisher, _clock, sent = probe_publisher()
    held = ExitStack()
    phase = held.enter_context(phase_progress(publisher)("read_evidence"))
    assert (current_progress(), current_liveness()) == (None, None)
    with publisher.bind("invocation", "call_1") as call:
        assert current_progress() is call
        phase.update(done=0, total=2)
    phase.update(done=1)
    held.close()
    await publisher.pump()

    assert [(frame.scope, frame.scope_id, frame.done, frame.final) for frame in sent.frames] == [
        ("phase", "read_evidence", 1, True),
    ]
    with pytest.raises(ProgressOutOfScope):
        phase.update(done=2)


def test_a_phase_without_a_publisher_marks_the_span_its_block_runs_in(monkeypatch):
    from inqtrix.harness.progress import phase_progress

    span = _Span()
    monkeypatch.setattr(progress_module, "_trace", SimpleNamespace(get_current_span=lambda: span))

    with phase_progress(None)("plan") as phase:
        phase.update(done=1, total=3)

    assert isinstance(phase, SpanProgressReporter)
    assert span.attributes == {"inqtrix.progress.done": 1, "inqtrix.progress.total": 3}


def _strings(schema: dict, node: dict, path: str, found: dict[str, str]) -> dict[str, str]:
    """Each string a payload can carry, by its path: closed (one of a fixed set), bounded by length, or open."""
    if "$ref" in node:
        node = schema["$defs"][node["$ref"].rsplit("/", 1)[-1]]
    if "anyOf" in node:
        for option in node["anyOf"]:
            _strings(schema, option, path, found)
    elif "enum" in node or "const" in node:
        found[path] = "closed"
    elif node.get("type") == "string":
        found[path] = f"at most {node['maxLength']}" if "maxLength" in node else "open"
    elif node.get("type") == "array":
        _strings(schema, node.get("items", {}), f"{path}[]", found)
    elif node.get("type") == "object":
        for name, child in node.get("properties", {}).items():
            _strings(schema, child, f"{path}.{name}" if path else name, found)
        if "propertyNames" in node:
            _strings(schema, node["propertyNames"], f"{path}{{key}}", found)
        if isinstance(node.get("additionalProperties"), dict):
            _strings(schema, node["additionalProperties"], f"{path}{{value}}", found)
    return found


def test_a_frame_carries_no_free_text_but_the_title_of_a_reference():
    """Every other string of a frame is a value of a closed set, an id or a code."""
    schema = ProgressPayload.model_json_schema()

    assert _strings(schema, schema, "", {}) == {
        "scope": "closed",
        "scope_id": "open",
        "operation_id": "open",
        "stage": "open",
        "unit": "closed",
        "facts{key}": "closed",
        "latest[].kind": "closed",
        "latest[].ref_id": "open",
        "latest[].title": "at most 120",
        "warnings[]": "open",
        "liveness.waiting_for": "closed",
        "liveness.budget.meters{key}": "closed",
        "liveness.budget.run_id": "open",
        "liveness.budget.root_run_id": "open",
        "liveness.budget.tier": "open",
    }


@pytest.mark.asyncio
async def test_a_reporter_used_after_its_call_ended_raises_and_sends_nothing():
    publisher, _clock, sent = probe_publisher()
    kept = []

    async def handler(payload, call):
        kept.append(call.progress)
        call.progress.update(done=1)
        return completed(ProbeOut(text=payload.text))

    await dispatch(
        catalog(spec("probe.read", handler)),
        "probe.read",
        {"text": "x"},
        invocation("probe.read"),
        segment(),
        progress=publisher.invocation,
    )
    await publisher.pump()
    before = sent.frames

    with pytest.raises(ProgressOutOfScope):
        kept[0].update(done=2)
    with pytest.raises(ProgressOutOfScope):
        kept[0].warn("late")
    await publisher.pump()

    assert sent.frames == before


class _Span:
    def __init__(self) -> None:
        self.attributes: dict[str, object] = {}

    def is_recording(self) -> bool:
        return True

    def set_attribute(self, key: str, value: object) -> None:
        self.attributes[key] = value


@pytest.mark.asyncio
async def test_a_call_without_an_event_path_marks_its_span_and_sends_nothing(monkeypatch):
    span, events, seen = _Span(), ProbeEvents(), []
    monkeypatch.setattr(progress_module, "_trace", SimpleNamespace(get_current_span=lambda: span))

    async def handler(payload, call):
        seen.append(call.progress)
        call.progress.update(stage="read", done=2, total=5, unit=ProgressUnit.WINDOW, facts={FactKey.SOURCES: 4})
        call.progress.warn("window_skipped")
        return completed(ProbeOut(text=payload.text))

    await dispatch(
        catalog(spec("probe.read", handler)), "probe.read", {"text": "x"}, invocation("probe.read"), segment(events=events)
    )

    assert isinstance(seen[0], SpanProgressReporter)
    assert span.attributes == {
        "inqtrix.progress.stage": "read",
        "inqtrix.progress.done": 2,
        "inqtrix.progress.total": 5,
        "inqtrix.progress.unit": "window",
        "inqtrix.progress.facts.sources": 4,
        "inqtrix.progress.warnings": ("window_skipped",),
    }
    assert events.emitted == []
    with pytest.raises(ProgressOutOfScope):
        seen[0].update(done=3)
