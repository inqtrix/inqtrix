"""The frozen context of a segment comes from its binding and its request, and guards every call.

The host builds it when the segment starts: the subjects by id, the pins from the
admitted request, the binding's probe and the segment's ports. Every capability call
awaits the probe before and after its handler, also without an actor; a revoked
authority stops the call before the handler runs. The kernel's host answers only the
segment it runs.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from types import SimpleNamespace

import pytest

from inqtrix.agents.control_memory import MemoryAgentControlStore
from inqtrix.agents.kernel.deps import KernelDeps, set_kernel_deps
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
from inqtrix.runs.harness_ports import ControlArtifactPort, RunEventSinkPort
from inqtrix.services.execution_context import SegmentOpener
from tests._process_loop import run_on_configured_loop

ACTOR = Principal(
    user_id=uuid.UUID("44444444-4444-4444-8444-444444444444"),
    kind="oidc_session",
    tenant_id="tenant_a",
    role="member",
    scopes=frozenset({"runs:write"}),
)


class _Runs:
    """The run store's owner lookup and visibility read, for one run the actor owns."""

    def __init__(self, owner: uuid.UUID | None, markers: tuple[dict, ...] = ()) -> None:
        self.owner = owner
        self.markers = markers

    async def aowner_user_id(self, run_id: str) -> uuid.UUID | None:
        del run_id
        return self.owner

    async def aget(self, run_id: str, **scope) -> dict:
        return {"run_id": run_id}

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
        control_store=MemoryAgentControlStore(), run_store=_Runs(owner), permissions=_Permissions()
    )
    return asyncio.run(opener.aopen(context, REQUEST))


def test_the_context_comes_from_the_binding_and_the_admitted_request():
    probe = _Probe()
    cancel = threading.Event()
    opened = _open(_run_context(probe, cancel_token=cancel))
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
    assert isinstance(ctx.artifacts, ControlArtifactPort) and isinstance(ctx.events, RunEventSinkPort)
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
    host = KernelSegmentHost()
    set_kernel_deps(deps)
    try:
        assert host.principal(ctx) is ACTOR
        assert host.visible_to(ctx) is visible_to
        assert host.search_provider(ctx) is search
        with pytest.raises(RuntimeError, match="seg_ctx_9"):
            host.visible_to(other_segment)
    finally:
        set_kernel_deps(None)
    with pytest.raises(RuntimeError):
        host.visible_to(ctx)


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
    )

    opened = asyncio.run(opener.aopen(_run_context(_Probe()), REQUEST))

    assert dict(opened.tool_attempts) == {("call_a", "editor.patch.propose", "1"): 2}
    assert dict(_open(_run_context(_Probe())).tool_attempts) == {}
