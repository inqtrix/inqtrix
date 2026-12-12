"""The loop guard itself: it reports a blocked loop and nothing else."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable

import pytest

from inqtrix import aio
from tests._loop_guard import portal_report, wakeup_report, watch_for_blocked_loops

_BLOCK_SECONDS = 0.2


@pytest.mark.parametrize(
    "blocking_call",
    [
        pytest.param(lambda: time.sleep(_BLOCK_SECONDS), id="sleep"),
        pytest.param(lambda: threading.Event().wait(_BLOCK_SECONDS), id="thread-event"),
    ],
)
def test_a_blocking_call_on_a_new_loop_is_reported(
    monkeypatch: pytest.MonkeyPatch, blocking_call: Callable[[], object]
) -> None:
    async def handler_that_blocks() -> None:
        blocking_call()

    with watch_for_blocked_loops(monkeypatch) as slow:
        asyncio.run(handler_that_blocks())

    assert len(slow.messages) == 1
    assert "handler_that_blocks" in slow.messages[0]


def test_a_blocking_call_on_the_process_loop_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    async def coroutine_that_blocks() -> None:
        time.sleep(_BLOCK_SECONDS)

    with watch_for_blocked_loops(monkeypatch) as slow:
        aio.call_from_thread(coroutine_that_blocks())

    assert len(slow.messages) == 1
    assert "coroutine_that_blocks" in slow.messages[0]


def test_the_same_call_off_the_loop_is_not_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    async def handler_that_waits_elsewhere() -> None:
        await asyncio.to_thread(time.sleep, _BLOCK_SECONDS)

    with watch_for_blocked_loops(monkeypatch) as slow:
        asyncio.run(handler_that_waits_elsewhere())

    assert slow.messages == []


def test_a_loop_built_after_it_is_not_watched(monkeypatch: pytest.MonkeyPatch) -> None:
    with watch_for_blocked_loops(monkeypatch):
        pass

    loop = asyncio.new_event_loop()
    try:
        assert loop.get_debug() is False
    finally:
        loop.close()


@pytest.mark.parametrize(
    ("message", "seconds"),
    [
        pytest.param(
            "Executing <Handle BaseSelectorEventLoop._read_from_self()> took 0.081 seconds", 0.081, id="wakeup"
        ),
        pytest.param(
            "Executing <Handle BaseSelectorEventLoop._read_from_self() created at "
            "/usr/lib/python3.12/asyncio/selector_events.py:120> took 0.081 seconds",
            0.081,
            id="wakeup-of-a-loop-built-in-debug-mode",
        ),
        pytest.param(
            "Executing <Handle BaseSelectorEventLoop._read_from_self()> took 0.500 seconds", 0.5, id="at-the-ceiling"
        ),
    ],
)
def test_a_slow_wakeup_of_the_loop_is_counted_not_failed(
    monkeypatch: pytest.MonkeyPatch, message: str, seconds: float
) -> None:
    # The wakeup only drains the loop's self-pipe; a long one is the loop
    # thread waiting for the processor under load, not code of ours.
    with watch_for_blocked_loops(monkeypatch) as slow:
        logging.getLogger("asyncio").warning(message)

    assert slow.messages == []
    assert slow.wakeups == [seconds]


def test_the_wakeup_of_a_loop_built_under_the_guard_is_the_counted_step(monkeypatch: pytest.MonkeyPatch) -> None:
    # asyncio's debug log names a step as its handle prints itself. A loop
    # built while the guard watches is in debug mode from its start, so its
    # wakeup handle also names where asyncio created it.
    with watch_for_blocked_loops(monkeypatch) as slow:
        loop = asyncio.new_event_loop()
        try:
            wakeup = str(loop._selector.get_key(loop._ssock.fileno()).data[0])
            logging.getLogger("asyncio").warning(f"Executing {wakeup} took 0.081 seconds")
        finally:
            loop.close()

    assert " created at " in wakeup
    assert slow.messages == []
    assert slow.wakeups == [0.081]


@pytest.mark.parametrize(
    "message",
    [
        pytest.param("Executing <Handle handler_that_blocks()> took 0.081 seconds", id="other-handle"),
        pytest.param(
            "Executing <Handle BaseSelectorEventLoop._read_from_self() created at x.py:1> took 0.081 seconds",
            id="wakeup-with-more-text",
        ),
        pytest.param(
            "Executing <Task pending name='Task-1' coro=<_read_from_self()>> took 0.081 seconds",
            id="task-of-that-name",
        ),
        pytest.param(
            "Executing <Handle BaseSelectorEventLoop._read_from_self()> took 0.501 seconds",
            id="wakeup-over-the-ceiling",
        ),
        pytest.param(
            "Executing <Task pending name='anyio.from_thread.BlockingPortal._call_func' "
            "coro=<TaskHandle._run_coro() running at /venv/anyio/_core/_tasks.py:327> "
            "cb=[TaskGroup._spawn.<locals>.task_done() at /venv/anyio/_backends/_asyncio.py:794]> "
            "took 0.101 seconds",
            id="portal-step-over-the-ceiling",
        ),
        pytest.param(
            "Executing <Task pending name='Task-7' coro=<BlockingPortal._call_func()>> took 0.054 seconds",
            id="task-running-that-coroutine-under-another-name",
        ),
    ],
)
def test_every_other_slow_step_still_fails(monkeypatch: pytest.MonkeyPatch, message: str) -> None:
    with watch_for_blocked_loops(monkeypatch) as slow:
        logging.getLogger("asyncio").warning(message)

    assert slow.messages == [message]
    assert slow.wakeups == []
    assert slow.portal_steps == []


def test_the_summary_names_the_count_and_the_longest_wakeup() -> None:
    assert wakeup_report([]) is None
    assert wakeup_report([0.06, 0.109]) == (
        "loop guard: 2 slow wakeups of a loop (<Handle BaseSelectorEventLoop._read_from_self()>) "
        "over 0.05 s counted, not failed; longest 0.109 s (over 0.5 s one fails)"
    )


@pytest.mark.parametrize(
    ("seconds_text", "seconds"),
    [pytest.param("0.054", 0.054, id="as-seen-under-load"), pytest.param("0.100", 0.1, id="at-the-ceiling")],
)
def test_a_slow_step_of_the_test_clients_portal_task_is_counted_not_failed(
    monkeypatch: pytest.MonkeyPatch, seconds_text: str, seconds: float
) -> None:
    # The test client runs the app on a portal loop of its own; under the load of
    # a gate one of its steps waited for the processor a few milliseconds over
    # the threshold.
    message = (
        "Executing <Task pending name='anyio.from_thread.BlockingPortal._call_func' "
        "coro=<TaskHandle._run_coro() running at /venv/anyio/_core/_tasks.py:327> "
        "cb=[TaskGroup._spawn.<locals>.task_done() at /venv/anyio/_backends/_asyncio.py:794]> "
        f"took {seconds_text} seconds"
    )
    with watch_for_blocked_loops(monkeypatch) as slow:
        logging.getLogger("asyncio").warning(message)

    assert slow.messages == []
    assert slow.portal_steps == [seconds]
    assert slow.wakeups == []


def test_a_block_in_the_app_code_the_test_client_runs_still_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    # The counter-probe of the exemption: a real block in a handler the test
    # client runs is a step of the portal task far over its ceiling.
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route
    from starlette.testclient import TestClient

    async def handler_that_blocks(request):
        del request
        time.sleep(_BLOCK_SECONDS)
        return PlainTextResponse("blocked")

    app = Starlette(routes=[Route("/", handler_that_blocks)])
    with watch_for_blocked_loops(monkeypatch) as slow:
        with TestClient(app) as client:
            assert client.get("/").text == "blocked"

    assert len(slow.messages) == 1
    assert "BlockingPortal._call_func" in slow.messages[0]
    assert slow.portal_steps == []


def test_the_summary_names_the_count_and_the_longest_portal_step() -> None:
    assert portal_report([]) is None
    assert portal_report([0.054, 0.061]) == (
        "loop guard: 2 slow steps of the test client's portal task "
        "(anyio.from_thread.BlockingPortal._call_func) over 0.05 s counted, not failed; "
        "longest 0.061 s (over 0.1 s one fails)"
    )
