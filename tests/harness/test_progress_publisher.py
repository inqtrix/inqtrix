"""The publisher keeps the newest state of each scope and sends it as the run may show it.

Frames whose references the host withholds, as it does for an incognito run whose channel may keep a copy on
disk, go out without titles and references. A frame keeps the three newest
partial results and the newest value of each fact, and a value outside the contract is refused
where it is reported. The provider attempts counted while a scope is bound go out as
its liveness. A phase entered again goes on counting its frames. Once started, the publisher
sends what is due at once while no time passes, and what still waits when it closes.
"""

from __future__ import annotations

import pytest

from inqtrix.harness.contracts.progress import FactKey, Liveness, ProgressRef, current_liveness
from tests.harness.progress_probe import loop_turns, probe_publisher


@pytest.mark.asyncio
@pytest.mark.parametrize(("withheld", "titles"), [(False, ["Window 1"]), (True, [])], ids=["sent", "withheld"])
async def test_withheld_references_leave_without_titles_or_references(withheld, titles):
    publisher, _clock, sent = probe_publisher(withhold_references=withheld)
    with publisher.bind("invocation", "call_1") as call:
        call.update(
            stage="read",
            done=1,
            facts={FactKey.SOURCES: 1},
            latest=[ProgressRef(kind="document", ref_id="doc_1", title="Window 1")],
        )
        call.warn("window_skipped")
        await publisher.pump()

    (frame,) = sent.frames
    assert [ref.title for ref in frame.latest] == titles
    assert (frame.stage, frame.done, dict(frame.facts), frame.warnings) == (
        "read",
        1,
        {FactKey.SOURCES: 1},
        ("window_skipped",),
    )


@pytest.mark.asyncio
async def test_a_frame_keeps_the_three_newest_partial_results_and_the_newest_value_of_each_fact():
    publisher, _clock, sent = probe_publisher()
    refs = [ProgressRef(kind="source", ref_id=f"src_{number}") for number in range(5)]
    with publisher.bind("invocation", "call_1") as call:
        call.update(latest=refs[:2], facts={FactKey.RESULTS: 3})
        call.update(latest=refs[2:], facts={FactKey.RESULTS: 5, FactKey.SOURCES: 2})
        call.update(done=1)
        await publisher.pump()

    (frame,) = sent.frames
    assert [ref.ref_id for ref in frame.latest] == ["src_2", "src_3", "src_4"]
    assert dict(frame.facts) == {FactKey.RESULTS: 5, FactKey.SOURCES: 2}


def test_a_value_outside_the_contract_is_refused_where_it_is_reported():
    """Refused at the caller, a wrong unit, fact or count never reaches the sending, where it would end the segment's progress."""
    publisher, _clock, _sent = probe_publisher()
    with publisher.bind("invocation", "call_1") as call:
        with pytest.raises(ValueError):
            call.update(unit="lightyear")
        with pytest.raises(ValueError):
            call.update(facts={"opinions": 1})
        with pytest.raises(TypeError):
            call.update(done=12 / 5)
        with pytest.raises(TypeError):
            call.update(facts={FactKey.SOURCES: 2.5})


@pytest.mark.asyncio
async def test_the_attempts_counted_while_a_scope_is_bound_go_out_as_its_liveness():
    publisher, _clock, sent = probe_publisher()
    with publisher.bind("run", "model_turn"):
        current_liveness().attempt_started(5.0)
        await publisher.pump()

    assert current_liveness() is None
    (frame,) = sent.frames
    assert (frame.scope, frame.scope_id, frame.liveness) == (
        "run",
        "model_turn",
        Liveness(provider_calls=1, retries=0, last_attempt_at=5.0),
    )


@pytest.mark.asyncio
async def test_a_phase_entered_again_goes_on_counting_its_frames():
    """Frames count per scope within one segment, so a reader drops none of the second entry."""
    publisher, _clock, sent = probe_publisher()
    with publisher.bind("phase", "research") as phase:
        phase.update(done=1)
    await publisher.pump()
    with publisher.bind("phase", "research") as phase:
        phase.update(done=2)
        await publisher.pump()

    assert [(frame.seq, frame.done, frame.final) for frame in sent.frames] == [(1, 1, True), (2, 2, False)]


@pytest.mark.asyncio
async def test_a_started_publisher_sends_what_is_due_at_once_and_the_rest_when_it_closes():
    publisher, _clock, sent = probe_publisher()
    publisher.start()
    with publisher.bind("phase", "search") as phase:
        phase.update(done=1)
        await loop_turns()
        assert [frame.done for frame in sent.frames] == [1]
        phase.update(done=2)
        await loop_turns()
        assert [frame.done for frame in sent.frames] == [1]
        await publisher.aclose()

    assert [(frame.done, frame.final) for frame in sent.frames] == [(1, False), (2, False)]
