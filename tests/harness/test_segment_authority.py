"""Every run segment carries its segment and one authority probe, also without an actor.

The worker and the in-process path share the probe: it checks the run in every segment,
the actor and the pinned dependencies through the authorizer, and a segment with an actor
never runs without one. The segment's binding reaches the algorithm with the dispatch's
segment id and attempt.
"""

from __future__ import annotations

from tests._workflows import workflow_of

import time
import uuid
from types import SimpleNamespace

import pytest

from inqtrix import aio
from inqtrix.auth.principal import Principal
from inqtrix.harness.contracts.results import RunResult, RunRequest
from inqtrix.harness.contracts.errors import AuthorizationRevoked
from inqtrix.runs.memory_store import RunStore
from inqtrix.runs.shared import run_segment_id
from inqtrix.services.execution_context import SegmentAuthority
from inqtrix.services.run_service import RunService
from inqtrix.settings import AgentSettings

REQUEST = RunRequest(mode="research", question="Probe")
ACTOR = Principal(
    user_id=uuid.UUID("33333333-3333-4333-8333-333333333333"),
    kind="oidc_session",
    tenant_id="default",
    role="member",
)


class _RunChecks:
    def __init__(self, *, revoked: bool = False) -> None:
        self.revoked = revoked
        self.sync_checks: list[str] = []
        self.async_checks: list[str] = []

    def check_execution_authority(self, run_id: str) -> None:
        self.sync_checks.append(run_id)
        if self.revoked:
            raise AuthorizationRevoked("run authority revoked")

    async def acheck_execution_authority(self, run_id: str) -> None:
        self.async_checks.append(run_id)
        if self.revoked:
            raise AuthorizationRevoked("run authority revoked")


class _Authorizer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def check(self, request, principal) -> None:
        self.calls.append(("sync", principal))

    async def acheck(self, request, principal) -> None:
        self.calls.append(("async", principal))


def _authority(store, *, authorizer=None, principal=None) -> SegmentAuthority:
    return SegmentAuthority(
        run_store=store, run_id="run_probe", authorizer=authorizer, request=REQUEST, principal=principal
    )


@pytest.mark.asyncio
async def test_a_segment_without_an_actor_checks_its_run_in_both_forms():
    store = _RunChecks()
    authority = _authority(store)
    assert not authority.scoped
    authority.check()
    await authority.acheck()
    assert store.sync_checks == ["run_probe"]
    assert store.async_checks == ["run_probe"]


@pytest.mark.asyncio
async def test_a_revoked_run_stops_a_segment_without_an_actor():
    authority = _authority(_RunChecks(revoked=True))
    with pytest.raises(AuthorizationRevoked):
        authority.check()
    with pytest.raises(AuthorizationRevoked):
        await authority.acheck()


@pytest.mark.asyncio
async def test_a_segment_with_an_actor_never_runs_without_the_authorizer():
    store = _RunChecks()
    authority = _authority(store, principal=ACTOR)
    assert authority.scoped
    with pytest.raises(AuthorizationRevoked):
        authority.check()
    with pytest.raises(AuthorizationRevoked):
        await authority.acheck()
    # The run itself was checked first.
    assert store.sync_checks == store.async_checks == ["run_probe"]


@pytest.mark.asyncio
async def test_a_wired_authorizer_rechecks_the_dependencies_also_without_an_actor():
    authorizer = _Authorizer()
    for principal in (ACTOR, None):
        authority = _authority(_RunChecks(), authorizer=authorizer, principal=principal)
        authority.check()
        await authority.acheck()
    assert authorizer.calls == [("sync", ACTOR), ("async", ACTOR), ("sync", None), ("async", None)]


class _Registry:
    def __init__(self, algorithm) -> None:
        self._algorithm = algorithm

    def workflow(self, mode: str):
        del mode
        return workflow_of(self._algorithm)


class _BindingProbe:
    """Records the segment binding of its run and runs the awaited probe from the segment."""

    def __init__(self) -> None:
        self.binding = None

    def run(self, request, *, runtime, context) -> RunResult:
        del request, runtime
        self.binding = context.segment
        aio.call_from_thread(context.segment.authority())
        return RunResult(answer="fertig", raw={"answer": "fertig", "usage": {}})


def test_an_in_process_run_without_an_actor_carries_its_segment_and_probes_the_run():
    store = RunStore(max_concurrent=1, max_queue_size=2, completed_ttl_seconds=30, event_buffer_size=20)
    probed: list[str] = []
    original = store.acheck_execution_authority

    async def recording(run_id: str) -> None:
        probed.append(run_id)
        await original(run_id)

    store.acheck_execution_authority = recording  # type: ignore[method-assign]
    algorithm = _BindingProbe()
    service = RunService(
        registry=_Registry(algorithm),
        runtime=SimpleNamespace(settings=SimpleNamespace(quota=SimpleNamespace(max_tokens_per_run=0))),
        run_store=store,
    )
    summary = service.submit(
        question="Probe",
        history="",
        messages=[],
        resolved=SimpleNamespace(
            mode="research", stack_name="", agent_overrides={}, knowledge_filters={},
            providers=SimpleNamespace(), strategies=SimpleNamespace(), agent_settings=AgentSettings(),
        ),
        workspace_id=None,
    )
    run_id = str(summary["run_id"])
    deadline = time.monotonic() + 5
    while store.get(run_id)["status"] not in {"completed", "failed"} and time.monotonic() < deadline:
        time.sleep(0.01)
    assert store.get(run_id)["status"] == "completed"
    binding = algorithm.binding
    assert binding is not None
    assert (binding.segment_id, binding.attempt, binding.fence_attempt) == (run_segment_id(run_id, 1), 1, None)
    assert probed == [run_id]


def test_an_in_process_run_hands_the_owner_its_store_records_to_the_probe(monkeypatch):
    from inqtrix.services import execution_context, run_service

    owner = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    seen: list[object] = []

    class Capturing(execution_context.SegmentAuthority):
        def __init__(self, **kwargs) -> None:
            seen.append(kwargs["owner_user_id"])
            super().__init__(**kwargs)

    monkeypatch.setattr(run_service, "SegmentAuthority", Capturing)
    store = RunStore(max_concurrent=1, max_queue_size=2, completed_ttl_seconds=30, event_buffer_size=20)
    monkeypatch.setattr(store, "owner_user_id", lambda run_id: owner)
    service = RunService(
        registry=_Registry(_BindingProbe()),
        runtime=SimpleNamespace(settings=SimpleNamespace(quota=SimpleNamespace(max_tokens_per_run=0))),
        run_store=store,
    )
    summary = service.submit(
        question="Probe",
        history="",
        messages=[],
        resolved=SimpleNamespace(
            mode="research", stack_name="", agent_overrides={}, knowledge_filters={},
            providers=SimpleNamespace(), strategies=SimpleNamespace(), agent_settings=AgentSettings(),
        ),
        workspace_id=None,
    )
    run_id = str(summary["run_id"])
    deadline = time.monotonic() + 5
    while store.get(run_id)["status"] not in {"completed", "failed"} and time.monotonic() < deadline:
        time.sleep(0.01)
    assert seen == [owner]
