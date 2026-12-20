"""The frozen context of a segment comes from its binding and its request, and guards every call.

The host builds it when the segment starts: the subjects by id, the pins from the
admitted request, the binding's probe and the segment's ports. Every capability call
awaits the probe before and after its handler, also without an actor; a revoked
authority stops the call before the handler runs. The kernel's host answers only the
segment it runs. Where a segment starts, it removes what a dead attempt of its run left in the
progress of the run and of its ancestors.
"""

from __future__ import annotations

import asyncio
import dataclasses
import threading
import uuid
from types import SimpleNamespace

import fakeredis
import pytest

from inqtrix.agents.control_memory import MemoryAgentControlStore
from inqtrix.harness.contracts.progress import ProgressPayload, ProgressRef
from inqtrix.harness.contracts.segments import ProgressRoute
from inqtrix.harness.progress import call_progress, span_progress
from inqtrix.runs import live_channel
from inqtrix.runs.live_channel import LocalLiveChannel, progress_sender
from inqtrix.runs.live_channel_valkey import ValkeyLiveChannel
from tests.harness.progress_probe import loop_turns
from inqtrix.agents.kernel.deps import KernelDeps
from inqtrix.agents.kernel.segment_host import KernelSegmentHost
from inqtrix.auth.principal import Principal, UserContext
from inqtrix.harness import PluginRegistry
from inqtrix.harness.contracts.operations import OperationResult
from tests._catalog import call
from tests.harness.dispatch_probe import ProbeIn, ProbeOut, catalog as probe_catalog, completed, spec
from inqtrix.harness.contracts.segments import SegmentBinding
from inqtrix.harness import KeyedLocks
from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.errors import AuthorizationRevoked
from inqtrix.harness.events import EventCatalog, EventEmitter
from inqtrix.runs.harness_ports import ControlArtifactPort
from inqtrix.services.execution_context import SegmentOpener
from tests._process_loop import run_on_configured_loop
from tests.runs.progress_segment import end_segment, memory_store, open_segment
from tests.runs.test_event_tail_hub import _delta

ACTOR = Principal(
    user_id=uuid.UUID("44444444-4444-4444-8444-444444444444"),
    kind="oidc_session",
    tenant_id="tenant_a",
    role="member",
    scopes=frozenset({"runs:write"}),
)


class _Runs:
    """The run store's owner lookup and visibility read, for one run the actor owns."""

    def __init__(self, owner: uuid.UUID | None, markers: tuple[dict, ...] = (), snapshot: dict | None = None) -> None:
        self.owner = owner
        self.markers = markers
        self.stored = dict(snapshot or {})

    async def aowner_user_id(self, run_id: str) -> uuid.UUID | None:
        del run_id
        return self.owner

    async def aget(self, run_id: str, **scope) -> dict:
        return {"run_id": run_id, "snapshot": dict(self.stored)}

    async def aattempt_markers(self, run_id: str) -> list[dict]:
        del run_id
        return [dict(marker) for marker in self.markers]


class _Permissions:
    async def resolve_user_context(self, principal: Principal) -> UserContext:
        return UserContext(principal=principal)


class _Probe:
    def __init__(self, *, revoked: bool = False) -> None:
        self.calls = 0
        self.revoked = revoked

    async def __call__(self) -> None:
        self.calls += 1
        if self.revoked:
            raise AuthorizationRevoked("authority revoked")


def _run_context(probe, *, principal=ACTOR, cancel_token=None) -> SimpleNamespace:
    return SimpleNamespace(
        principal=principal,
        run_id="run_ctx",
        workspace_id="ws_desk",
        stack_name="stack_b",
        cancel_token=cancel_token if cancel_token is not None else threading.Event(),
        segment=SegmentBinding(
            segment_id="seg_ctx_3", attempt=4, fence_attempt=4, authority=probe,
            note_loaded_skills=lambda revisions: None,
        ),
    )


REQUEST = SimpleNamespace(
    session_id="sess_ctx",
    knowledge_filters={"collection_ids": ["col_a"]},
    skill_revisions={"skill_a": 2},
    document_id="ed_target",
)


def _open(context, *, owner=ACTOR.user_id):
    opener = SegmentOpener(
        control_store=MemoryAgentControlStore(),
        run_store=_Runs(owner),
        permissions=_Permissions(),
        event_catalog=EventCatalog.build([]),
    )
    return asyncio.run(opener.aopen(context, REQUEST))


def test_the_context_comes_from_the_binding_and_the_admitted_request():
    probe = _Probe()
    cancel = threading.Event()
    context = _run_context(probe, cancel_token=cancel)
    opened = _open(context)
    ctx = opened.context

    assert (ctx.tenant_id, ctx.actor_user_id, ctx.owner_user_id) == ("tenant_a", str(ACTOR.user_id), str(ACTOR.user_id))
    assert ctx.actor_scopes == frozenset({"runs:write"})
    assert (ctx.run_id, ctx.session_id, ctx.segment_id, ctx.attempt, ctx.stack_name) == (
        "run_ctx", "sess_ctx", "seg_ctx_3", 4, "stack_b",
    )
    assert ctx.pins.knowledge_collection_ids == frozenset({"col_a"})
    assert dict(ctx.pins.skill_revisions) == {"skill_a": 2}
    assert (ctx.pins.target_document_id, ctx.pins.workspace_id) == ("ed_target", "ws_desk")
    assert ctx.cancellation is cancel and ctx.authority_check is probe
    assert isinstance(ctx.artifacts, ControlArtifactPort) and ctx.events is context.segment.closing.events and isinstance(ctx.events, EventEmitter)
    assert isinstance(ctx.locks, KeyedLocks)
    # The subjects stay with the host; the context names them by id only.
    assert opened.principal is ACTOR and opened.visible_to.principal is ACTOR
    assert not hasattr(ctx, "visible_to") and not hasattr(ctx, "principal")


def test_a_segment_without_an_actor_has_no_subject_and_still_a_probe():
    probe = _Probe()
    opened = _open(_run_context(probe, principal=None), owner=None)
    ctx = opened.context

    assert (ctx.tenant_id, ctx.actor_user_id, ctx.owner_user_id) == ("default", None, None)
    assert opened.visible_to is None
    # The collections the request names are the boundary, also without an actor.
    assert ctx.pins.knowledge_collection_ids == frozenset({"col_a"})
    assert ctx.authority_check is probe


def _routed(context: SimpleNamespace, route: ProgressRoute | None) -> SimpleNamespace:
    """*context* whose binding carries *route*, as a claim names it."""
    context.segment = dataclasses.replace(context.segment, progress_route=route)
    return context


class _DiskChannel(LocalLiveChannel):
    """The channel of one process, answering as one whose store may keep a copy on disk."""

    async def keeps_nothing_on_disk(self) -> bool:
        return False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("incognito", "channel", "titles"),
    [
        (False, _DiskChannel, ["Vertrag"]),
        (True, LocalLiveChannel, ["Vertrag"]),
        (True, _DiskChannel, []),
    ],
    ids=["normal", "incognito-nothing-on-disk", "incognito-copy-on-disk"],
)
async def test_a_segment_reports_through_a_publisher_into_the_progress_of_its_run_and_its_ancestors(
    monkeypatch, incognito, channel, titles
):
    """The claim's route decides: its tenant keys the run's viewers, its ancestors get the frames too, and an
    incognito run's frames carry titles and references only over a channel that keeps nothing on disk."""
    channel = channel()
    monkeypatch.setattr(live_channel, "_active", channel)
    context = _routed(_run_context(_Probe()), ProgressRoute("tenant_rows", ("run_parent",), incognito))
    opener = SegmentOpener(
        control_store=MemoryAgentControlStore(), run_store=_Runs(ACTOR.user_id), permissions=_Permissions(),
        event_catalog=EventCatalog.build([]),
    )
    ctx = (await opener.aopen(context, REQUEST)).context

    with ctx.progress.bind("invocation", "call_1") as call:
        call.update(done=1, latest=[ProgressRef(kind="document", ref_id="doc_1", title="Vertrag")])
        await loop_turns()
        progress = [await channel.read_progress("tenant_rows", run_id) for run_id in ("run_ctx", "run_parent")]
    await context.segment.closing.events.aclose()
    await context.segment.closing.progress(True)
    ended = [await channel.read_progress("tenant_rows", run_id) for run_id in ("run_ctx", "run_parent")]

    assert call_progress(ctx) == ctx.progress.invocation
    assert [list(state) for state in progress] == [["run_ctx|invocation|call_1"]] * 2
    frame = progress[1]["run_ctx|invocation|call_1"]
    assert (frame["run_id"], frame["parent_run_id"], frame["segment_id"], frame["attempt"]) == (
        "run_ctx", "run_parent", "seg_ctx_3", 4,
    )
    assert [ref["title"] for ref in frame["data"]["latest"]] == titles
    assert ended == [{}, {}], "the end of the segment left the call's progress behind"


def _valkey_channel() -> ValkeyLiveChannel:
    """The channel over a Valkey that the processes share."""
    return ValkeyLiveChannel(client=fakeredis.FakeAsyncValkey(server=fakeredis.FakeServer(), decode_responses=True))


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", [LocalLiveChannel, _valkey_channel], ids=["local", "valkey"])
async def test_the_attempt_that_takes_a_run_over_removes_what_the_dead_attempt_left_in_the_progress(
    monkeypatch, channel
):
    """A worker that died ended none of its scopes: their frames stay in the progress of its run and of each ancestor,
    where every viewer that joins reads them. The attempt that took the run over removes them where it starts, and
    the frames of every other run stay."""
    channel = channel()
    monkeypatch.setattr(live_channel, "_active", channel)
    turn = ProgressPayload(scope="run", scope_id="model_turn", seq=5, stage="thinking")
    call = ProgressPayload(scope="invocation", scope_id="call_old", seq=2, done=1)

    def sender(run_id: str, ancestors: tuple[str, ...], segment_id: str, attempt: int):
        return progress_sender(
            channel, tenant_id="tenant_rows", run_id=run_id, ancestor_run_ids=ancestors, segment_id=segment_id,
            attempt=attempt,
        )

    await sender("run_ctx", ("run_parent",), "seg_ctx_3", 3)([turn, call])  # the attempt whose worker died
    await sender("run_parent", (), "seg_parent_1", 1)([turn])
    await sender("run_sibling", ("run_parent",), "seg_sibling_1", 1)([call])
    context = _routed(_run_context(_Probe()), ProgressRoute("tenant_rows", ("run_parent",), False))
    opener = SegmentOpener(
        control_store=MemoryAgentControlStore(), run_store=_Runs(ACTOR.user_id), permissions=_Permissions(),
        event_catalog=EventCatalog.build([]),
    )

    await opener.aopen(context, REQUEST)  # attempt 4 of the segment
    progress = [await channel.read_progress("tenant_rows", run_id) for run_id in ("run_ctx", "run_parent")]
    await context.segment.closing.events.aclose()
    await context.segment.closing.progress(False)

    assert progress[0] == {}, "a viewer of the run still reads what the dead attempt left"
    assert sorted(progress[1]) == ["run_parent|run|model_turn", "run_sibling|invocation|call_old"], (
        "a viewer of the parent still reads what the dead attempt left, or lost what another run reported"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("incognito", "channel", "live"),
    [
        (False, _DiskChannel, True),
        (True, LocalLiveChannel, True),
        (True, _DiskChannel, False),
    ],
    ids=["normal", "incognito-nothing-on-disk", "incognito-copy-on-disk"],
)
async def test_incognito_answers_stay_off_a_persistent_channel(monkeypatch, incognito, channel, live):
    """A segment's answer outlet sends into the answer stream of its run alone, never of an ancestor. An incognito
    run's segment gets one only where the channel keeps nothing on disk, as it answered where the segment started;
    a normal run's segment gets one on any channel."""
    channel = channel()
    monkeypatch.setattr(live_channel, "_active", channel)
    context = _routed(_run_context(_Probe()), ProgressRoute("tenant_rows", ("run_parent",), incognito))
    opener = SegmentOpener(
        control_store=MemoryAgentControlStore(), run_store=_Runs(ACTOR.user_id), permissions=_Permissions(),
        event_catalog=EventCatalog.build([]),
    )
    opened = await opener.aopen(context, REQUEST)
    if opened.answer is not None:
        await opened.answer.send([_delta(0)], True)
    streams = [await channel.read_answer("tenant_rows", run_id) for run_id in ("run_ctx", "run_parent")]
    await context.segment.closing.events.aclose()
    await context.segment.closing.progress(False)

    assert (opened.answer is not None) is live
    assert [[frame["data"]["delta"] for _entry, frame in stream] for stream in streams] == [
        ["Wort0 "] if live else [],
        [],
    ]
    if live:
        frame = streams[0][0][1]
        assert (frame["run_id"], frame["segment_id"], frame["attempt"]) == ("run_ctx", "seg_ctx_3", 4)


@pytest.mark.asyncio
async def test_an_answers_frames_follow_the_segments_newest_stored_event_and_the_runs_end_lets_them_run_out(monkeypatch):
    """Where a message begins, the segment's queued events are stored first, and its frames follow the newest stored
    event the segment knows: the one its own flush stored, else the run's newest where the segment opened. The end of
    the segment that ended its run lets the run's answer stream run out 60 seconds later: until then a viewer's tail
    still reads the frames that came just before the end."""
    clock = SimpleNamespace(now=100.0)
    channel = LocalLiveChannel(clock=lambda: clock.now)
    monkeypatch.setattr(live_channel, "_active", channel)
    store = memory_store()
    seen: dict[str, object] = {}
    done = asyncio.Event()

    async def work(handle) -> None:
        opened = await open_segment(store, handle)
        record = store._records[handle.run_id]  # noqa: SLF001 - the run's log
        seen["opened"], seen["head"] = await opened.answer.durable_sequence(), record.event_seq
        opened.context.events.emit("inqtrix.progress.message", {"message": "Zwischenstand"})
        seen["after"] = await opened.answer.durable_sequence()
        seen["stored"] = record.event_seq
        await opened.answer.send([_delta(0, after=int(seen["after"]))], True)
        seen["held"] = await channel.read_answer("default", handle.run_id)
        await end_segment(handle)
        done.set()

    run = store.submit(mode="research", workflow_contract=1, question="ask", stack_name="default", work=work, kind="agent")
    try:
        await asyncio.wait_for(done.wait(), 5.0)
        kept = await channel.read_answer("default", run["run_id"])
        clock.now += 60.1
        left = await channel.read_answer("default", run["run_id"])
    finally:
        await store.aclose()

    assert seen["opened"] == seen["head"] and int(seen["head"]) > 0, "the frames do not follow the run's newest event"
    assert seen["after"] == seen["stored"] > seen["head"], "the frames do not follow the event the segment just stored"
    assert [frame["data"]["after_sequence"] for _entry, frame in seen["held"]] == [seen["stored"]]
    assert kept == seen["held"], "the end of the run removed its answer stream at once"
    assert left == [], "the answer stream outlived its run by more than 60 seconds"


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["route", "channel"])
async def test_a_segment_without_a_route_or_a_channel_that_keeps_progress_reports_to_the_spans(monkeypatch, missing):
    monkeypatch.setattr(live_channel, "_active", None if missing == "channel" else LocalLiveChannel())
    route = None if missing == "route" else ProgressRoute("default")
    context = _routed(_run_context(_Probe()), route)
    opener = SegmentOpener(
        control_store=MemoryAgentControlStore(), run_store=_Runs(ACTOR.user_id), permissions=_Permissions(),
        event_catalog=EventCatalog.build([]),
    )
    opened = await opener.aopen(context, REQUEST)
    ctx = opened.context
    await context.segment.closing.events.aclose()

    assert ctx.progress is None and context.segment.closing.progress is None
    assert opened.answer is None, "a segment without a route or a channel got an answer outlet"
    assert call_progress(ctx) is span_progress


def test_only_a_dispatched_segment_opens():
    unbound = _run_context(_Probe())
    unbound.segment = None
    with pytest.raises(RuntimeError, match="binding"):
        _open(unbound)


def test_a_context_cannot_be_built_without_its_probe():
    with pytest.raises(TypeError):
        ExecutionContext(  # type: ignore[call-arg]
            tenant_id="default", actor_user_id=None, owner_user_id=None, actor_scopes=frozenset(),
            run_id="run_x", session_id=None, segment_id="seg_x", attempt=1, stack_name="default",
            pins=SimpleNamespace(), cancellation=threading.Event(),
            artifacts=object(), events=object(), locks=KeyedLocks(),
        )


def _registry(ran: list[str]) -> PluginRegistry:
    async def handler(payload: ProbeIn, call: object) -> OperationResult:
        ran.append(payload.text)
        return completed(ProbeOut(text=payload.text))

    return probe_catalog(spec("probe.echo", handler))


def test_every_call_awaits_the_probe_before_and_after_also_without_an_actor():
    probe = _Probe()
    ctx = _open(_run_context(probe, principal=None), owner=None).context
    ran: list[str] = []

    out = asyncio.run(call(_registry(ran), "probe.echo", {"text": "x"}, ctx))

    assert out.text == "x" and ran == ["x"]
    assert probe.calls == 2


def test_a_revoked_authority_stops_the_call_before_its_handler():
    probe = _Probe(revoked=True)
    ctx = _open(_run_context(probe)).context
    ran: list[str] = []

    with pytest.raises(AuthorizationRevoked):
        asyncio.run(call(_registry(ran), "probe.echo", {"text": "x"}, ctx))

    assert ran == [] and probe.calls == 1


def test_the_kernel_host_answers_only_the_segment_it_runs():
    probe = _Probe()
    ctx = _open(_run_context(probe)).context
    other = _open(_run_context(probe)).context
    other_segment = ExecutionContext(
        tenant_id=other.tenant_id, actor_user_id=other.actor_user_id, owner_user_id=other.owner_user_id,
        actor_scopes=other.actor_scopes, run_id=other.run_id, session_id=other.session_id,
        segment_id="seg_ctx_9", attempt=other.attempt, stack_name=other.stack_name, pins=other.pins,
        cancellation=other.cancellation, authority_check=other.authority_check,
        artifacts=other.artifacts, events=other.events, locks=other.locks,
    )
    visible_to = UserContext(principal=ACTOR)
    search = object()
    deps = KernelDeps(
        run_id="run_ctx", control=None, platform=None, llm=None, model=None, reasoning_effort=None,
        timeout=1, execution=ctx, principal=ACTOR, visible_to=visible_to, search_provider=search,
    )
    host = KernelSegmentHost(deps)

    assert host.principal(ctx) is ACTOR
    assert host.visible_to(ctx) is visible_to
    assert host.search_provider(ctx) is search
    with pytest.raises(RuntimeError, match="seg_ctx_9"):
        host.visible_to(other_segment)


def test_writes_that_share_a_key_wait_for_each_other_and_release_on_failure():
    async def scenario() -> list[str]:
        locks = KeyedLocks()
        order: list[str] = []
        first_holds = asyncio.Event()

        async def first() -> None:
            async with locks.hold(["run"]):
                order.append("first in")
                first_holds.set()
                await asyncio.sleep(0.05)
                order.append("first out")

        async def second() -> None:
            await first_holds.wait()
            async with locks.hold(["run"]):
                order.append("second in")

        async def other_key() -> None:
            await first_holds.wait()
            async with locks.hold(["doc_b"]):
                order.append("other key in")

        await asyncio.gather(first(), second(), other_key())
        with pytest.raises(ValueError):
            async with locks.hold(["run"]):
                raise ValueError("write failed")
        async with locks.hold(["run"]):
            order.append("after failure")
        return order

    order = asyncio.run(scenario())
    assert order.index("other key in") < order.index("first out")
    assert order.index("first out") < order.index("second in")
    assert order[-1] == "after failure"


def test_every_kernel_tool_call_awaits_the_probe_also_without_an_actor():
    probe = _Probe()
    ctx = _open(_run_context(probe, principal=None), owner=None).context
    deps = KernelDeps(
        run_id="run_ctx", control=None, platform=None, llm=None, model=None, reasoning_effort=None,
        timeout=1, execution=ctx,
    )

    run_on_configured_loop(deps.require_tool_allowed("web_search"))

    assert probe.calls == 1


def test_a_run_without_a_recorded_owner_has_the_actor_as_its_one_subject():
    from inqtrix.agents.run_access import SAME_AS_ACTOR

    opened = _open(_run_context(_Probe()), owner=None)

    assert opened.owner_visible_to is SAME_AS_ACTOR
    assert (opened.context.actor_user_id, opened.context.owner_user_id) == (str(ACTOR.user_id), None)


def test_an_authority_lost_during_the_call_discards_its_result():
    class _LostDuring(_Probe):
        async def __call__(self) -> None:
            self.calls += 1
            if self.calls > 1:
                raise AuthorizationRevoked("authority revoked during the call")

    probe = _LostDuring()
    ctx = _open(_run_context(probe)).context
    ran: list[str] = []

    with pytest.raises(AuthorizationRevoked):
        asyncio.run(call(_registry(ran), "probe.echo", {"text": "x"}, ctx))

    assert ran == ["x"] and probe.calls == 2


def test_a_segment_counts_the_attempt_markers_its_run_left():
    """A resumed segment knows how often each call that is not idempotent already started."""
    marker = {"invocation_id": "call_a", "operation_id": "editor.patch.propose", "args_sha256": "1", "attempt": 1}
    opener = SegmentOpener(
        control_store=MemoryAgentControlStore(),
        run_store=_Runs(ACTOR.user_id, markers=(marker, {**marker, "attempt": 2})),
        permissions=_Permissions(),
        event_catalog=EventCatalog.build([]),
    )

    opened = asyncio.run(opener.aopen(_run_context(_Probe()), REQUEST))

    assert dict(opened.tool_attempts) == {("call_a", "editor.patch.propose", "1"): 2}
    assert dict(_open(_run_context(_Probe())).tool_attempts) == {}


def test_a_segment_takes_the_phases_its_runs_snapshot_holds():
    """A resumed segment goes on from the phases its run's last segment left in the run's snapshot."""
    stored = {"phase_id": "research", "state": "active", "count": 1, "total": 2, "started_at": 5.0, "finished_at": None}
    opener = SegmentOpener(
        control_store=MemoryAgentControlStore(),
        run_store=_Runs(ACTOR.user_id, snapshot={"current_node": "agent_kernel", "phases": [stored]}),
        permissions=_Permissions(),
        event_catalog=EventCatalog.build([]),
    )

    opened = asyncio.run(opener.aopen(_run_context(_Probe()), REQUEST))

    assert opened.stored_phases == (stored,)
    assert _open(_run_context(_Probe())).stored_phases == ()
