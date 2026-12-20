"""Replay after a cursor, the frame chain, and a run's end read from its row.

A reader resumes a run's events after a cursor: ``?after``, or without it the ``Last-Event-ID``
header. A cursor that is no sequence number is refused, never read as the start. Every delivered
frame names the sequence the same response delivered before it (``prev_sequence``); the first frame
of a response to ``after=N`` names ``N``, also when row ``N`` is gone. Whether the run has ended comes
from its row: a reader past the terminal event ends at once, and a page with more to come never says
that the run ended.
"""

from __future__ import annotations

import json
import threading
from typing import Any

import pytest

import inqtrix.research.web_research as web_research_module
from inqtrix.settings import ServerSettings
from tests.contract._app import (
    make_contract_client,
    minimal_agent_result,
    parse_sse_frames,
    wait_for_run_status,
)

TERMINAL = "inqtrix.run.completed"
LIVE_MARKER = "inqtrix.stream.live"
CURSOR_REFUSED = {
    "error": {
        "message": "The event cursor must be a sequence number from 0 to 9223372036854775807.",
        "type": "invalid_request_error",
    }
}


@pytest.fixture(autouse=True)
def _progress_run(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(question: str, **kwargs: Any) -> dict[str, Any]:
        for index in range(8):
            kwargs["run_event_sink"]("inqtrix.progress.message", {"message": f"Zeile {index}"})
        return minimal_agent_result(answer="Fertig.")

    monkeypatch.setattr(web_research_module, "run_web_graph", fake_run)


def _completed_run(client: Any) -> tuple[str, list[dict[str, Any]]]:
    run_id = client.post("/v1/runs", json={"question": "Wiedergabe?"}).json()["run_id"]
    wait_for_run_status(client, run_id, "completed")
    events = client.get(f"/v1/runs/{run_id}/events?format=json").json()["data"]
    assert events[-1]["type"] == TERMINAL
    return run_id, events


def _frames(body: str) -> list[dict[str, Any]]:
    return [json.loads(data) for _name, data in parse_sse_frames(body) if data]


def _stream_body(client: Any, url: str) -> str | None:
    """The stream's whole body, or ``None`` when it did not end on its own within ten seconds.

    A stream that waits is released afterwards by stopping the store's tail, which ends every live
    stream, so a regression fails the test instead of hanging the suite.
    """
    body: list[str] = []
    reader = threading.Thread(target=lambda: body.append(client.get(url).text), daemon=True)
    reader.start()
    reader.join(timeout=10)
    if not reader.is_alive():
        return body[0]
    client.portal.call(client.app.state.container.run_store.tail.aclose)
    reader.join(timeout=10)
    return None


@pytest.mark.parametrize("cursor", ["abc", "1.5", "", "-1", "9223372036854775808"])
def test_an_after_that_is_no_sequence_number_is_refused(cursor: str) -> None:
    with make_contract_client() as client:
        run_id, _events = _completed_run(client)
        page = client.get(f"/v1/runs/{run_id}/events", params={"format": "json", "after": cursor})
        stream = client.get(f"/v1/runs/{run_id}/events", params={"after": cursor})

    assert (page.status_code, page.json()) == (400, CURSOR_REFUSED)
    assert (stream.status_code, stream.json()) == (400, CURSOR_REFUSED)


@pytest.mark.parametrize("cursor", ["abc", "1.5", "-1", "9223372036854775808"])
def test_a_last_event_id_that_is_no_sequence_number_is_refused(cursor: str) -> None:
    with make_contract_client() as client:
        run_id, _events = _completed_run(client)
        answer = client.get(f"/v1/runs/{run_id}/events?format=json", headers={"Last-Event-ID": cursor})

    assert (answer.status_code, answer.json()) == (400, CURSOR_REFUSED)


def test_a_cursor_past_the_log_answers_an_empty_page_not_an_error() -> None:
    with make_contract_client() as client:
        run_id, _events = _completed_run(client)
        page = client.get(f"/v1/runs/{run_id}/events?format=json&after=9223372036854775807")

    assert page.status_code == 200
    assert page.json()["data"] == []


def test_the_last_event_id_header_resumes_a_reader_without_after() -> None:
    with make_contract_client() as client:
        run_id, events = _completed_run(client)
        page = client.get(f"/v1/runs/{run_id}/events?format=json", headers={"Last-Event-ID": "3"}).json()
        resumed = client.get(f"/v1/runs/{run_id}/events", headers={"Last-Event-ID": "3"}).text

    later = [event["sequence"] for event in events if event["sequence"] > 3]
    assert [event["sequence"] for event in page["data"]] == later
    assert [frame["sequence"] for frame in _frames(resumed)] == later


def test_after_wins_over_the_last_event_id_header() -> None:
    with make_contract_client() as client:
        run_id, events = _completed_run(client)
        page = client.get(
            f"/v1/runs/{run_id}/events?format=json&after=6", headers={"Last-Event-ID": "2"}
        ).json()
        stream = client.get(f"/v1/runs/{run_id}/events?after=6", headers={"Last-Event-ID": "2"}).text

    later = [event["sequence"] for event in events if event["sequence"] > 6]
    assert [event["sequence"] for event in page["data"]] == later
    assert [frame["sequence"] for frame in _frames(stream)] == later


def test_every_frame_names_the_frame_delivered_before_it() -> None:
    with make_contract_client() as client:
        run_id, events = _completed_run(client)
        page = client.get(f"/v1/runs/{run_id}/events?format=json&after=4").json()
        stream = client.get(f"/v1/runs/{run_id}/events?after=4").text

    sequences = [event["sequence"] for event in events if event["sequence"] > 4]
    for frames in (page["data"], _frames(stream)):
        assert [frame["sequence"] for frame in frames] == sequences
        assert [frame["prev_sequence"] for frame in frames] == [4, *sequences[:-1]]


def test_the_first_frame_after_a_cursor_names_the_cursor_when_that_row_is_gone() -> None:
    # A buffer of four keeps only the last four events: rows 2 to the fifth-last are gone.
    with make_contract_client(server_settings=ServerSettings(run_event_buffer_size=4)) as client:
        run_id = client.post("/v1/runs", json={"question": "Wiedergabe?"}).json()["run_id"]
        wait_for_run_status(client, run_id, "completed")
        page = client.get(f"/v1/runs/{run_id}/events?format=json&after=2").json()
        stream = client.get(f"/v1/runs/{run_id}/events?after=2").text

    for frames in (page["data"], _frames(stream)):
        sequences = [frame["sequence"] for frame in frames]
        assert len(sequences) == 4 and sequences[0] > 3
        assert [frame["prev_sequence"] for frame in frames] == [2, *sequences[:-1]]


def test_a_reader_past_the_terminal_event_ends_at_once() -> None:
    with make_contract_client() as client:
        run_id, events = _completed_run(client)
        last = events[-1]["sequence"]
        page = client.get(f"/v1/runs/{run_id}/events?format=json&after={last}").json()
        body = _stream_body(client, f"/v1/runs/{run_id}/events?after={last}")

    assert page["data"] == []
    assert (page["terminal"], page["has_more"], page["next_after"]) == (True, False, last)
    assert body == "", "the stream waited past the terminal event or sent the live marker"


def test_a_stream_replays_a_log_longer_than_one_page_whole_and_without_gaps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def long_run(question: str, **kwargs: Any) -> dict[str, Any]:
        for index in range(1100):
            kwargs["run_event_sink"]("inqtrix.progress.message", {"message": f"Zeile {index}"})
        return minimal_agent_result(answer="Fertig.")

    monkeypatch.setattr(web_research_module, "run_web_graph", long_run)
    with make_contract_client(server_settings=ServerSettings(run_event_buffer_size=2000)) as client:
        run_id = client.post("/v1/runs", json={"question": "Lang?"}).json()["run_id"]
        wait_for_run_status(client, run_id, "completed", timeout=30)
        body = _stream_body(client, f"/v1/runs/{run_id}/events")
        first_page = client.get(f"/v1/runs/{run_id}/events?format=json").json()

    assert body is not None, "the stream of the ended run did not end after its replay"
    frames = _frames(body)
    sequences = [frame["sequence"] for frame in frames]
    assert len(sequences) > 1100
    assert sequences == list(range(1, len(sequences) + 1))
    assert [frame["prev_sequence"] for frame in frames] == list(range(len(sequences)))
    assert frames[-1]["type"] == TERMINAL
    assert (len(first_page["data"]), first_page["has_more"], first_page["terminal"]) == (1000, True, False)


def test_a_page_with_more_to_come_never_says_that_the_run_ended() -> None:
    with make_contract_client() as client:
        run_id, events = _completed_run(client)
        pages: list[dict[str, Any]] = []
        after = 0
        for _page in range(len(events)):
            page = client.get(f"/v1/runs/{run_id}/events?format=json&after={after}&limit=3").json()
            pages.append(page)
            after = page["next_after"]
            if not page["has_more"]:
                break

    assert [len(page["data"]) for page in pages[:-1]] == [3] * (len(pages) - 1)
    assert [page["terminal"] for page in pages] == [False] * (len(pages) - 1) + [True]
    assert [event["sequence"] for page in pages for event in page["data"]] == [
        event["sequence"] for event in events
    ]
    first_of_each = [page["data"][0]["prev_sequence"] for page in pages]
    assert first_of_each == [0, *[page["next_after"] for page in pages[:-1]]]
