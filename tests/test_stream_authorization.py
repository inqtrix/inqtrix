"""The generation-gated frame authorization shared by every SSE event stream.

The gate's contract: a decision holds for a quarter of a second, and the
frames inside that window pass on it without a read. The first frame past
the window decides again: the FULL authoritative chain runs on the first
frame, whenever the commit-ordered generation moved, whenever the time
ceiling elapsed, and at every decision for principals without a
generation — never less. The generation is a hint; the chain decides. A
revocation reaches a flowing stream at the end of the window, well within
a second. A transient frame passes the same gate as a stored one: after a
revocation no progress frame goes out.
"""

from __future__ import annotations

import uuid
from functools import partial

import pytest

from inqtrix.auth.principal import STATIC_PRINCIPAL, Principal
from inqtrix.harness.contracts.events import PROGRESS_EVENT
from inqtrix.runs.event_tail import TailHub, TailKey, TailSubscription
from inqtrix.runs.live_channel import LocalLiveChannel, progress_field
from inqtrix.server.event_stream import live_frames
from inqtrix.server.routers.events import _bundled_frames, _Feed, _pump_tail
from inqtrix.server.routers.runs import TERMINAL_EVENTS, live_marker
from inqtrix.server.stream_authorization import (
    GenerationGatedFrameAuthorization,
    viewer_frame_gate,
)


_WINDOW = 0.25
"""How long a decision holds, hardcoded here: the expectation must not come from the module under test."""


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Chain:
    def __init__(self, result: bool = True) -> None:
        self.calls = 0
        self.result = result

    async def __call__(self) -> bool:
        self.calls += 1
        return self.result


def _gate(chain, generations, clock, ceiling=30.0):
    values = iter(generations)

    async def read() -> int | None:
        return next(values)

    return GenerationGatedFrameAuthorization(
        full_check=chain,
        read_generation=read,
        ceiling_seconds=ceiling,
        clock=clock,
    )


async def _no_generation() -> int | None:
    return None


@pytest.mark.asyncio
async def test_the_gate_reads_at_most_once_per_window() -> None:
    """Twenty frames in 100 ms cost one read of the generation; the first frame past the window reads again."""
    chain = _Chain()
    clock = _Clock()
    reads: list[float] = []

    async def read() -> int:
        reads.append(clock.now)
        return 5

    gate = GenerationGatedFrameAuthorization(full_check=chain, read_generation=read, clock=clock)
    start = clock.now
    for frame in range(20):
        clock.now = start + frame * 0.005
        assert await gate.allowed()
    assert reads == [start], "a flowing stream read the generation per frame, not once per window"
    clock.now = start + _WINDOW
    assert await gate.allowed()
    assert reads == [start, start + _WINDOW], "the window ended without a new read"
    assert chain.calls == 1, "an unmoved generation still skips the full chain"


@pytest.mark.asyncio
async def test_a_revocation_reaches_the_stream_within_the_window() -> None:
    """A revocation ends a flowing stream at its first frame past the window, well within a second.

    The revocation commits right after a decision. The frames inside the window pass on that decision;
    the first frame at its end reads the moved generation, and the full chain refuses. A frame goes out
    every 1/128 s, which keeps the times exact, for one second at most.
    """
    chain = _Chain()
    clock = _Clock()
    generation = {"value": 5}

    async def read() -> int:
        return generation["value"]

    gate = GenerationGatedFrameAuthorization(full_check=chain, read_generation=read, clock=clock)
    start = clock.now
    assert await gate.allowed()
    generation["value"], chain.result = 6, False
    ended_after: float | None = None
    for frame in range(1, 129):
        clock.now = start + frame / 128
        if not await gate.allowed():
            ended_after = clock.now - start
            break
    assert ended_after is not None and ended_after <= _WINDOW, (
        "the revocation did not reach the stream within the window"
    )
    assert ended_after == _WINDOW, "a frame inside the window read again: the gate kept no decision"


@pytest.mark.asyncio
@pytest.mark.parametrize("read_generation", [None, _no_generation], ids=["no_reader", "reads_none"])
async def test_a_principal_without_generation_keeps_the_window_for_the_full_chain(read_generation) -> None:
    """Without a generation the full chain decides once per window, and again after every window.

    An api-key or static principal has no reader, the memory identity backend reads ``None``. Neither has
    a hint to pass a frame on: past the window the full chain runs again, never the ceiling of a generation.
    """
    chain = _Chain()
    clock = _Clock()
    gate = GenerationGatedFrameAuthorization(full_check=chain, read_generation=read_generation, clock=clock)
    start = clock.now
    for frame in range(20):
        clock.now = start + frame * 0.005
        assert await gate.allowed()
    assert chain.calls == 1, "the full chain ran per frame, not once per window"
    for window in (1, 2, 3):
        clock.now = start + window * _WINDOW
        assert await gate.allowed()
    assert chain.calls == 4, "past a window the full chain must decide again"


@pytest.mark.asyncio
async def test_quiet_generation_skips_the_chain_until_the_ceiling() -> None:
    chain = _Chain()
    clock = _Clock()
    gate = _gate(chain, [5, 5, 5, 5], clock)

    assert await gate.allowed()
    assert chain.calls == 1, "first frame always runs the full chain"
    clock.now += 1.0
    assert await gate.allowed()
    clock.now += 1.0
    assert await gate.allowed()
    assert chain.calls == 1, "unchanged generation within the ceiling: hint only"
    clock.now += 31.0
    assert await gate.allowed()
    assert chain.calls == 2, (
        "the ceiling is part of the security contract: session expiry "
        "writes no bump, so the chain must re-run on time alone"
    )


@pytest.mark.asyncio
async def test_moved_generation_reruns_the_chain_immediately() -> None:
    chain = _Chain()
    clock = _Clock()
    gate = _gate(chain, [5, 6], clock)

    assert await gate.allowed()
    clock.now += 1.0
    assert await gate.allowed()
    assert chain.calls == 2, "a bump within the ceiling must re-check NOW"


@pytest.mark.asyncio
async def test_failed_chain_ends_the_stream_even_with_a_quiet_generation() -> None:
    chain = _Chain(result=False)
    clock = _Clock()
    gate = _gate(chain, [5], clock)
    assert not await gate.allowed()


@pytest.mark.asyncio
async def test_failing_reader_degrades_to_the_chain_loudly(caplog) -> None:
    chain = _Chain()
    clock = _Clock()

    async def broken() -> int | None:
        raise RuntimeError("hint store down")

    gate = GenerationGatedFrameAuthorization(
        full_check=chain, read_generation=broken, clock=clock
    )
    with caplog.at_level("WARNING", logger="inqtrix"):
        assert await gate.allowed()
        clock.now += _WINDOW
        assert await gate.allowed()
    assert chain.calls == 2, "a broken hint must not weaken the check"
    warnings = [
        r for r in caplog.records if "Generation read" in r.message
    ]
    assert len(warnings) == 1, "warn once per stream, not per frame"


@pytest.mark.asyncio
async def test_bump_between_read_and_chain_is_caught_next_frame() -> None:
    # The generation is read BEFORE the chain runs. A mutation committing
    # in between bumps the stored value again, so the next frame past the
    # window compares against a stale last_generation and re-checks -- the
    # ordering loses nothing.
    chain = _Chain()
    clock = _Clock()
    gate = _gate(chain, [5, 6], clock)
    assert await gate.allowed()  # stores 5
    clock.now += 1.0
    chain.result = False  # the chain now reflects the revocation
    assert not await gate.allowed(), (
        "the moved generation forces the chain, which ends the stream"
    )


def test_every_router_wires_the_viewer_gate_and_the_indexing_keepalive() -> None:
    """Source pin for the route glue no request-level test can reach.

    No request-level test notices a router that falls back to a
    per-frame authorization closure, or an indexing stream without its
    keepalive. The gate unit tests cover the class and its one factory;
    THIS pins that the run, indexing and bundled streams build their gate
    there, and that the run and indexing twins hand their live part to the
    one shared loop, which keeps the heartbeat for both.
    """
    from pathlib import Path

    import inqtrix.server.event_stream as event_stream_module
    import inqtrix.server.routers.events as events_module
    import inqtrix.server.routers.indexing as indexing_module
    import inqtrix.server.routers.runs as runs_module

    for module in (runs_module, indexing_module, events_module):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "viewer_frame_gate(" in source, module.__name__
        assert "GenerationGatedFrameAuthorization(" not in source, (
            f"{module.__name__} must build its gate through the one factory"
        )
    for module in (runs_module, indexing_module):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "live_frames(" in source, (
            f"{module.__name__} must read its live frames through the shared loop"
        )
    loop_source = Path(event_stream_module.__file__).read_text(encoding="utf-8")
    assert ": keepalive" in loop_source, (
        "the quiet-period keepalive (and its gate recheck) of both streams "
        "must not silently disappear again"
    )
    assert "next_heartbeat" in loop_source


@pytest.mark.asyncio
async def test_the_viewer_gate_reads_the_users_generation_and_none_without_a_user() -> None:
    """The one factory feeds the gate the user's generation; a principal without a user has none."""
    reads: list[tuple[str, uuid.UUID]] = []

    class _Permissions:
        async def authorization_generation(self, *, tenant_id: str, user_id: uuid.UUID) -> int:
            reads.append((tenant_id, user_id))
            return 7

    user_id = uuid.uuid4()
    chain = _Chain()
    gate = viewer_frame_gate(
        _Permissions(), Principal(user_id=user_id, kind="oidc_session", tenant_id="t1"), chain
    )
    assert await gate.allowed()
    assert reads == [("t1", user_id)], "the gate reads the admitted user's generation"
    assert chain.calls == 1

    unscoped = _Chain()
    gate = viewer_frame_gate(_Permissions(), STATIC_PRINCIPAL, unscoped)
    assert await gate.allowed()
    assert unscoped.calls == 1, "the full chain decides for a principal without a user"
    assert len(reads) == 1, "a principal without a user has no generation to read"


def test_ceiling_constant_stays_a_security_bound() -> None:
    """The ceiling is the ONLY revocation bound for session/PAT expiry
    (which writes no bump); the module promises well below a minute."""
    from inqtrix.server.stream_authorization import (
        FULL_CHECK_CEILING_SECONDS,
    )

    assert 0 < FULL_CHECK_CEILING_SECONDS <= 60.0
    gate = GenerationGatedFrameAuthorization(
        full_check=_Chain(), read_generation=None
    )
    assert gate._ceiling_seconds == FULL_CHECK_CEILING_SECONDS


@pytest.mark.asyncio
async def test_the_stored_generation_is_the_pre_chain_read() -> None:
    """Killing pin for the read-before-chain ordering.

    A mutant that stores a post-chain RE-READ swallows a bump committing
    between the read and the chain: with values [5, 6, 6] it would cache
    6 on the first frame and skip the second frame's re-check entirely.
    """
    chain = _Chain()
    clock = _Clock()
    reads = {"count": 0}
    values = iter([5, 6, 6])

    async def read() -> int | None:
        reads["count"] += 1
        return next(values)

    gate = GenerationGatedFrameAuthorization(
        full_check=chain, read_generation=read, clock=clock
    )
    assert await gate.allowed()
    assert reads["count"] == 1, "exactly one read per frame"
    clock.now += 1.0
    assert await gate.allowed()
    assert chain.calls == 2, (
        "the bump that landed between read and chain must force a "
        "re-check on the NEXT frame"
    )


_WATCHED = TailKey("default", "run_watched")


class _Connected:
    """A client that stays."""

    async def is_disconnected(self) -> bool:
        return False


class _Revocable:
    """A stream's gate that allows every frame until the viewer's access is revoked."""

    def __init__(self) -> None:
        self.revoked = False

    async def allowed(self) -> bool:
        return not self.revoked

    async def still_visible(self, feed: object) -> bool:
        return True


async def _no_rows(tenant_id: str, run_id: str, after: int, limit: int) -> list[dict]:
    return []


async def _progress(channel: LocalLiveChannel, seq: int) -> None:
    """One bundle of the watched run's progress, as a segment's publisher writes it."""
    frame = {
        "type": PROGRESS_EVENT,
        "run_id": _WATCHED.run_id,
        "parent_run_id": None,
        "segment_id": "seg_1",
        "attempt": 1,
        "data": {"scope": "run", "scope_id": "model_turn", "seq": seq},
    }
    await channel.write_progress(
        _WATCHED.tenant_id, [_WATCHED.run_id], {progress_field(_WATCHED.run_id, "run", "model_turn"): frame}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", ["run", "bundled"])
async def test_after_a_revocation_no_progress_frame_goes_out(stream: str) -> None:
    """The run stream and the bundled stream pass each progress frame through the viewer's gate."""
    channel = LocalLiveChannel()
    hub = TailHub(_no_rows, job_kind="Test run")
    hub.follow(channel, progress=channel)
    subscription = TailSubscription(
        _WATCHED.run_id, after=0, replay=[], terminal=False, viewer=hub.join(_WATCHED, head=0)
    )
    gate = _Revocable()
    if stream == "run":
        frames = live_frames(subscription, _Connected(), gate.allowed, TERMINAL_EVENTS)
    else:
        feed = _Feed(f"run:{_WATCHED.run_id}", last_types=TERMINAL_EVENTS)
        feed.tail = subscription
        feed.source = partial(_pump_tail, feed, subscription, live_marker(_WATCHED.run_id))
        frames = _bundled_frames([feed], gate, _Connected())  # type: ignore[arg-type]
    try:
        await _progress(channel, 1)
        before = [await anext(frames) for _ in range(1 if stream == "run" else 2)]
        gate.revoked = True
        await _progress(channel, 2)
        after = [frame async for frame in frames]
    finally:
        subscription.close()
        await hub.aclose()

    assert PROGRESS_EVENT in before[-1]
    assert after == [], "a progress frame went out after the revocation"
