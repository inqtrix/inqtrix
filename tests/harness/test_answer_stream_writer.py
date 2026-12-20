"""The answer writer of a segment: a model turn's text, bundled, through the run's reader guard, in order.

A bundle goes out at its size or once its first part waited its interval. Its ordinal counts without a
gap within one attempt of one message, and its offset counts the UTF-8 bytes before it. The end of a
text that may still become a citation label or an identifier of the run's ledger waits for what
follows, and goes out at the end of the turn; every bundle passes the run's one reader guard, so an
identifier cut in two never stands in a frame. Before every change of block (the end of the turn, the
next message) what waits goes out. The last frame of a turn says how the turn ended, once. A stop takes
the guarded text of the message it cut off.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import Sequence
from typing import Any

import pytest

from inqtrix.agents.control_memory import MemoryAgentControlStore
from inqtrix.agents.kernel.deps import KernelDeps
from inqtrix.harness.answer_stream import AnswerStreamWriter
from inqtrix.harness.contracts.events import AnswerDeltaPayload, MessageRef
from inqtrix.prompt_language import resolve_answer_language

DOCUMENT_ID = "kd_9f13a4c77e02"
"""An identifier of the run's ledger, long enough that no prose holds it by chance."""

MARKER = "[interne Kennung entfernt]"
MESSAGE = MessageRef(message_id="msg_run000000001_1_3", attempt=1)
NEXT = MessageRef(message_id="msg_run000000001_1_5", attempt=1)


class Outlet:
    """The host's side of the live answer stream as a test plays it: every bundle with whether it begins."""

    def __init__(self, *sequences: int, fails: bool = False) -> None:
        self.bundles: list[tuple[list[AnswerDeltaPayload], bool]] = []
        self.sequences = list(sequences) or [0]
        self.fails = fails
        self.sent = asyncio.Event()

    async def send(self, frames: Sequence[AnswerDeltaPayload], begins: bool) -> None:
        if self.fails:
            raise ConnectionError("the live channel is down")
        self.bundles.append((list(frames), begins))
        self.sent.set()

    async def durable_sequence(self) -> int:
        return self.sequences.pop(0) if len(self.sequences) > 1 else self.sequences[0]

    @property
    def frames(self) -> list[AnswerDeltaPayload]:
        return [frame for frames, _begins in self.bundles for frame in frames]

    def text(self) -> str:
        return "".join(frame.delta for frame in self.frames)


async def _deps(question: str = "Wie hoch sind die Zölle?") -> KernelDeps:
    """A kernel run asked *question*, whose ledger holds one document of the project."""
    deps = KernelDeps(
        run_id="run_answer_writer", control=MemoryAgentControlStore(),
        platform=None, llm=None, model=None, reasoning_effort=None, timeout=1,
    )
    deps.question = question
    deps.answer_language = resolve_answer_language(question)
    await deps.register_references(
        [{"label": "K1", "document_id": DOCUMENT_ID, "title": "Zollbericht", "url": f"inqtrix://documents/{DOCUMENT_ID}"}]
    )
    return deps


async def _writer(outlet: Outlet, *, question: str = "Wie hoch sind die Zölle?", **options: Any) -> AnswerStreamWriter:
    """A writer over *outlet* with the run's own hold-back and reader guard, as the kernel builds it."""
    deps = await _deps(question)
    return AnswerStreamWriter(outlet, hold_back=deps.hold_back, guard=deps.guard_reader_text, **options)


async def _written(parts: Sequence[str], outcome: str = "answer", **options: Any) -> Outlet:
    """What one turn sends that writes *parts* and ends with *outcome*."""
    outlet = Outlet()
    writer = await _writer(outlet, **options)
    try:
        await writer.begin(MESSAGE)
        for part in parts:
            writer.stream_answer_text(part)
        await writer.end_turn(outcome)  # type: ignore[arg-type]
    finally:
        writer.close()
    return outlet


@pytest.mark.asyncio
async def test_ordinals_have_no_gap_and_offsets_count_the_utf8_bytes_before() -> None:
    """An umlaut at a bundle's border and a CRLF: the offset counts bytes, never characters."""
    parts = ["Zölle ", "steigen\r\n", "über ", "alle Grenzwerte."]

    frames = (await _written(parts, max_bytes=8)).frames

    assert len(frames) > 1
    assert [frame.ordinal for frame in frames] == list(range(len(frames)))
    assert [frame.offset for frame in frames] == [
        sum(len(earlier.delta.encode("utf-8")) for earlier in frames[:index]) for index in range(len(frames))
    ]
    assert "".join(frame.delta for frame in frames) == "".join(parts)


def _open_label_at_the_end(text: str) -> bool:
    """Whether *text* ends inside a citation label that has not closed yet."""
    opened = text.rfind("[")
    return opened > text.rfind("]")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "parts",
    [
        ["Die Zölle steigen [W", "1, W2] deutlich."],
        ["Die Zölle steigen [W1][", "W2] deutlich."],
        ["Die Zölle steigen [", "K1] deutlich."],
    ],
    ids=["grouped", "adjacent", "across_the_border"],
)
async def test_a_frame_never_ends_inside_a_citation_label(parts: list[str]) -> None:
    frames = (await _written(parts, max_bytes=1)).frames

    text = ""
    for frame in frames:
        text += frame.delta
        assert not _open_label_at_the_end(text), f"a frame ended inside a label: {text!r}"
    assert text == "".join(parts)


@pytest.mark.asyncio
async def test_the_rest_of_a_label_goes_out_when_the_turn_ends_in_it() -> None:
    frames = (await _written(["Die Quelle ist [W"], max_bytes=1)).frames

    assert "".join(frame.delta for frame in frames) == "Die Quelle ist [W"
    assert frames[-1].delta.endswith("[W") and frames[-1].turn_outcome == "answer"


@pytest.mark.asyncio
async def test_an_identifier_cut_by_the_bundle_border_never_stands_in_a_frame() -> None:
    """The guard sees each bundle whole: the part of an identifier at a bundle's end waits for the rest."""
    outlet = await _written([f"Laut {DOCUMENT_ID[:6]}", f"{DOCUMENT_ID[6:]} steigen die Zölle."], max_bytes=1)

    assert DOCUMENT_ID not in outlet.text()
    assert all(DOCUMENT_ID[:6] not in frame.delta for frame in outlet.frames)
    assert MARKER in outlet.text()


@pytest.mark.asyncio
async def test_an_identifier_the_user_wrote_stays_in_the_live_text() -> None:
    outlet = Outlet()
    writer = await _writer(outlet, question=f"Was steht in {DOCUMENT_ID}?", max_bytes=1)
    try:
        await writer.begin(MESSAGE)
        writer.stream_answer_text(f"In {DOCUMENT_ID} steht der Zollsatz.")
        await writer.end_turn("answer")
    finally:
        writer.close()

    assert outlet.text() == f"In {DOCUMENT_ID} steht der Zollsatz."


@pytest.mark.asyncio
async def test_what_waits_goes_out_before_the_turn_ends_and_before_the_next_message() -> None:
    outlet = Outlet()
    writer = await _writer(outlet, interval=30.0)
    try:
        await writer.begin(MESSAGE)
        writer.stream_answer_text("Ich suche die Quelle [W")
        await writer.begin(NEXT)
        first = [frame.delta for frame in outlet.frames]
        writer.stream_answer_text("Die Zölle steigen.")
        await writer.end_turn("answer")
    finally:
        writer.close()

    assert "".join(first) == "Ich suche die Quelle [W"
    assert [frame.message for frame in outlet.frames] == [MESSAGE] * len(first) + [NEXT] * (
        len(outlet.frames) - len(first)
    )
    assert "".join(frame.delta for frame in outlet.frames if frame.message == NEXT) == "Die Zölle steigen."


@pytest.mark.asyncio
async def test_the_last_frame_of_a_turn_says_once_how_it_ended() -> None:
    frames = (await _written(["Ich suche ", "erst nach Quellen."], outcome="tool_call", max_bytes=4)).frames

    assert len(frames) > 1
    assert [frame.turn_outcome for frame in frames] == [None] * (len(frames) - 1) + ["tool_call"]


@pytest.mark.asyncio
async def test_a_turn_whose_text_went_out_ends_with_an_empty_frame() -> None:
    frames = (await _written(["Fertig."], max_bytes=1)).frames

    assert [(frame.delta, frame.turn_outcome) for frame in frames] == [("Fertig.", None), ("", "answer")]


@pytest.mark.asyncio
async def test_a_turn_without_text_sends_no_frame() -> None:
    outlet = await _written([], outcome="tool_call")

    assert outlet.bundles == []


@pytest.mark.asyncio
async def test_a_bundle_goes_out_at_its_size_at_once_and_otherwise_after_its_interval() -> None:
    outlet = Outlet()
    writer = await _writer(outlet, interval=0.05, max_bytes=64)
    try:
        await writer.begin(MESSAGE)
        writer.stream_answer_text("Kurz.")
        await asyncio.sleep(0)
        assert outlet.frames == [], "a small bundle went out before its interval"
        await asyncio.wait_for(outlet.sent.wait(), 1.0)
        assert outlet.text() == "Kurz."

        slow = AnswerStreamWriter(outlet, hold_back=lambda text: 0, guard=lambda text: text, interval=30.0, max_bytes=8)
        try:
            outlet.sent.clear()
            await slow.begin(NEXT)
            slow.stream_answer_text("Lang genug.")
            await asyncio.wait_for(outlet.sent.wait(), 1.0)
        finally:
            slow.close()
    finally:
        writer.close()

    assert outlet.frames[-1].delta == "Lang genug."


@pytest.mark.asyncio
async def test_each_frame_names_when_its_first_part_reached_the_writer() -> None:
    times = itertools.count(100.0, 100.0)
    outlet = await _written(["Erster Teil. ", "Zweiter Teil."], max_bytes=1, wall_clock=lambda: next(times))

    assert [frame.received_at for frame in outlet.frames[:2]] == [100.0, 200.0]


@pytest.mark.asyncio
async def test_a_messages_frames_follow_the_runs_stored_events_up_to_its_beginning() -> None:
    outlet = Outlet(41, 57)
    writer = await _writer(outlet, max_bytes=1)
    try:
        await writer.begin(MESSAGE)
        writer.stream_answer_text("Ich suche.")
        await writer.end_turn("tool_call")
        await writer.begin(NEXT)
        writer.stream_answer_text("Die Antwort.")
        await writer.end_turn("answer")
    finally:
        writer.close()

    assert {(frame.message.message_id, frame.after_sequence) for frame in outlet.frames} == {
        (MESSAGE.message_id, 41), (NEXT.message_id, 57),
    }


@pytest.mark.asyncio
async def test_a_new_attempt_begins_its_own_stream_from_ordinal_zero() -> None:
    outlet = Outlet()
    writer = await _writer(outlet, max_bytes=1)
    retry = MessageRef(message_id=MESSAGE.message_id, attempt=2)
    try:
        await writer.begin(MESSAGE)
        writer.stream_answer_text("Die Zö")
        await writer.begin(retry)
        writer.stream_answer_text("Die Zölle.")
        await writer.end_turn("answer")
    finally:
        writer.close()

    assert [(frames[0].message.attempt, frames[0].ordinal, begins) for frames, begins in outlet.bundles][:1] == [
        (1, 0, True)
    ]
    second = [(frames, begins) for frames, begins in outlet.bundles if frames[0].message == retry]
    assert second[0][1] is True and second[0][0][0].ordinal == 0
    assert all(not begins for _frames, begins in second[1:])


@pytest.mark.asyncio
async def test_a_stop_takes_the_guarded_text_of_the_open_message() -> None:
    outlet = Outlet()
    writer = await _writer(outlet, max_bytes=1)
    await writer.begin(MESSAGE)
    writer.stream_answer_text("Die Zölle steigen laut ")
    writer.stream_answer_text(f"{DOCUMENT_ID} um")

    stopped = writer.abort()
    writer.stream_answer_text(" nichts mehr.")
    await asyncio.sleep(0.05)

    assert stopped == f"Die Zölle steigen laut {MARKER} um"
    assert writer.abort() == stopped
    assert " nichts mehr." not in outlet.text()


@pytest.mark.asyncio
async def test_a_stop_after_a_turn_that_called_a_tool_takes_no_text() -> None:
    outlet = Outlet()
    writer = await _writer(outlet, max_bytes=1)
    try:
        assert writer.abort() == ""
    finally:
        writer.close()
    writer = await _writer(outlet, max_bytes=1)
    await writer.begin(MESSAGE)
    writer.stream_answer_text("Ich suche erst.")
    await writer.end_turn("tool_call")

    assert writer.abort() == ""


@pytest.mark.asyncio
async def test_a_failed_send_costs_only_the_live_text_and_warns_once(caplog: pytest.LogCaptureFixture) -> None:
    outlet = Outlet(fails=True)
    with caplog.at_level(logging.WARNING, logger="inqtrix.harness.answer_stream"):
        writer = await _writer(outlet, max_bytes=1)
        try:
            await writer.begin(MESSAGE)
            writer.stream_answer_text("Erster Satz. ")
            writer.stream_answer_text("Zweiter Satz.")
            await writer.end_turn("answer")
        finally:
            writer.close()

    assert writer.abort() == "Erster Satz. Zweiter Satz."
    assert len([record for record in caplog.records if record.levelno == logging.WARNING]) == 1
