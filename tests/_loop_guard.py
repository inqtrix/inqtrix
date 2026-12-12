"""Watch every event loop of a test for a single step that holds it up."""

from __future__ import annotations

import asyncio
import gc
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from inqtrix import aio

SLOW_STEP_SECONDS = 0.05

# The loop's own wakeup: it only drains the self-pipe after another thread
# called ``call_soon_threadsafe``; no code of ours runs in it (signal handlers
# are queued as handles of their own). A long one means the loop thread waited
# for the processor under load, so it is counted and reported, not failed.
# Only this exact step is exempt; every other slow step still fails the test.
# A loop built while the guard watches runs in debug mode from its start, so
# its wakeup also names where asyncio created it; that is the same step.
LOOP_WAKEUP_STEP = "<Handle BaseSelectorEventLoop._read_from_self()>"
_WAKEUP_MESSAGE = re.compile(
    r"Executing <Handle BaseSelectorEventLoop\._read_from_self\(\)"
    r"(?: created at [^>]*[/\\]asyncio[/\\]selector_events\.py:\d+)?>"
    r" took (\d+(?:\.\d+)?) seconds"
)
# Above this even the wakeup fails the test again: the longest one seen under
# full load took 0.109 s, so a wakeup of half a second is no longer a wait for
# the processor but a stall, for example a thread of ours holding the GIL.
LOOP_WAKEUP_CEILING_SECONDS = 0.5

# Every exempt wakeup of the session, for the warning line of its summary.
exempt_wakeups: list[float] = []

# The test client runs the app on a portal loop of its own, each call as one
# task of anyio's blocking portal, so every step of the app's code it drives is
# a step of that task. On a machine running two suites and a stack at once such
# a step was seen waiting for the processor a few milliseconds over the
# threshold. Steps of exactly this task up to the ceiling below are counted
# like the wakeup; a longer one is a block in the app's code and still fails,
# and a task of any other name fails as before.
PORTAL_TASK = "anyio.from_thread.BlockingPortal._call_func"
_PORTAL_MESSAGE = re.compile(
    r"Executing <Task \w+ name='anyio\.from_thread\.BlockingPortal\._call_func' .*>"
    r" took (\d+(?:\.\d+)?) seconds",
    re.DOTALL,
)
PORTAL_STEP_CEILING_SECONDS = 0.1

# Every exempt portal step of the session, for its own warning line.
exempt_portal_steps: list[float] = []


class SlowSteps(logging.Handler):
    """Collects what asyncio's debug mode says about a slow step."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.messages: list[str] = []
        self.wakeups: list[float] = []
        self.portal_steps: list[float] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if not message.startswith("Executing "):
            return
        wakeup = _WAKEUP_MESSAGE.fullmatch(message)
        if wakeup is not None and float(wakeup.group(1)) <= LOOP_WAKEUP_CEILING_SECONDS:
            self.wakeups.append(float(wakeup.group(1)))
            return
        portal = _PORTAL_MESSAGE.fullmatch(message)
        if portal is not None and float(portal.group(1)) <= PORTAL_STEP_CEILING_SECONDS:
            self.portal_steps.append(float(portal.group(1)))
            return
        self.messages.append(message)


def wakeup_report(durations: list[float]) -> str | None:
    """The warning line for the exempt wakeups of a session, or None."""
    if not durations:
        return None
    return (
        f"loop guard: {len(durations)} slow wakeups of a loop ({LOOP_WAKEUP_STEP}) "
        f"over {SLOW_STEP_SECONDS} s counted, not failed; longest {max(durations):.3f} s "
        f"(over {LOOP_WAKEUP_CEILING_SECONDS} s one fails)"
    )


def portal_report(durations: list[float]) -> str | None:
    """The warning line for the exempt portal steps of a session, or None."""
    if not durations:
        return None
    return (
        f"loop guard: {len(durations)} slow steps of the test client's portal task ({PORTAL_TASK}) "
        f"over {SLOW_STEP_SECONDS} s counted, not failed; longest {max(durations):.3f} s "
        f"(over {PORTAL_STEP_CEILING_SECONDS} s one fails)"
    )


@contextmanager
def watch_for_blocked_loops(monkeypatch: pytest.MonkeyPatch) -> Iterator[SlowSteps]:
    """Report each step of a loop that runs longer than ``SLOW_STEP_SECONDS``.

    One thread drives a process's loop, so a call that blocks there holds up every
    run and request of the process. Debug mode times each step and logs the slow
    ones; ``set_debug`` stays forced on because a test runner may switch it off
    again after building its loop.
    """
    build_loop = asyncio.BaseEventLoop.__init__
    set_debug = asyncio.BaseEventLoop.set_debug

    def build_watched_loop(self, *args, **kwargs):
        build_loop(self, *args, **kwargs)
        self.slow_callback_duration = SLOW_STEP_SECONDS

    def keep_debug_on(self, enabled):
        del enabled
        set_debug(self, True)

    # A collection over everything earlier tests left behind lands on whichever
    # step is running; that says nothing about the step.
    gc.collect()
    gc.disable()
    # The loop sync code reaches was built before any test ran.
    process_loop = aio.default_loop()
    if process_loop is not None:
        process_loop.slow_callback_duration = SLOW_STEP_SECONDS
        set_debug(process_loop, True)
    slow = SlowSteps()
    logger = logging.getLogger("asyncio")
    logger.addHandler(slow)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(asyncio.BaseEventLoop, "__init__", build_watched_loop)
            patch.setattr(asyncio.BaseEventLoop, "set_debug", keep_debug_on)
            yield slow
    finally:
        gc.enable()
        logger.removeHandler(slow)
        if process_loop is not None and not process_loop.is_closed():
            set_debug(process_loop, False)
