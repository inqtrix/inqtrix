"""Transactional session input admission, including retries after retention."""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import func, select, update

from inqtrix.project.agent_sessions_postgres import PostgresAgentSessionStore
from inqtrix.services.agent_sessions_service import AgentSessionsService
from inqtrix.storage.agent_control_orm import run_artifact_revisions, run_artifacts
from inqtrix.storage.agent_sessions_orm import agent_inputs, agent_sessions
from inqtrix.storage.db import build_engine, build_session_factory
from inqtrix.storage.identity_orm import resource_shares, user_authorization_generations, users
from inqtrix.storage.migrate import run_migrations
from inqtrix.storage.runs_orm import runs
from inqtrix.storage.user_event_orm import user_events
from tests.runs.test_agent_inputs import client, message
from tests.storage._canonical_users import ensure_canonical_users

pytestmark = pytest.mark.postgres
URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")


@pytest.fixture(scope="session", autouse=True)
def migrated():
    if URL:
        run_migrations(URL)


@pytest_asyncio.fixture
async def inbox():
    engine = build_engine(URL)
    factory = build_session_factory(engine)
    owner, recipient = uuid.uuid4(), uuid.uuid4()
    sid, target = f"as-{uuid.uuid4()}", f"run-{uuid.uuid4()}"
    async with factory.begin() as db:
        await ensure_canonical_users(db, (owner, recipient))
        await db.execute(agent_sessions.insert().values(id=sid, created_by_user_id=owner, created_at=1, updated_at=1))
        await db.execute(runs.insert().values(
            run_id=target, tenant_id="default", session_id=sid, created_by_user_id=owner,
            created_by_tenant_id="default", execution_actor_user_id=owner, question="Example",
            created_at=1, mode="agent_kernel", kind="agent", status="running", workflow_contract=1,
        ))
    service = AgentSessionsService(store=PostgresAgentSessionStore(engine=engine, app_role="inqtrix_app"), durable=True)
    try:
        async with client(service, owner) as http:
            yield http, f"/v1/agent-sessions/{sid}/inputs", target, factory, owner, recipient, service
    finally:
        async with factory.begin() as db:
            await db.execute(resource_shares.delete().where(resource_shares.c.resource_id == target))
            await db.execute(agent_sessions.delete().where(agent_sessions.c.id == sid))
            await db.execute(runs.delete().where(runs.c.session_id == sid))
            await db.execute(user_events.delete().where(user_events.c.target_user_id.in_([owner, recipient])))
            await db.execute(user_authorization_generations.delete().where(
                user_authorization_generations.c.user_id.in_([owner, recipient])
            ))
            await db.execute(users.delete().where(users.c.id.in_([owner, recipient])))
        await engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_inputs_have_distinct_positions_and_one_receipt_per_key(inbox):
    http, path, target, factory, owner, *_ = inbox
    first, second = (message(target_run_id=target) for _ in range(2))
    results = await asyncio.gather(*(http.post(path, json=item) for item in (first, second, first)))
    assert [r.status_code for r in results] == [200, 200, 200]
    a, b, replay = (r.json() for r in results)
    assert a == replay and {a["sequence"], b["sequence"]} == {1, 2}
    assert [r["sequence"] for r in (await http.get(path)).json()["data"]] == [1, 2]
    async with factory.begin() as db:
        assert await db.scalar(select(func.count()).select_from(user_events).where(
            user_events.c.target_user_id == owner, user_events.c.resource_id == a["session_id"],
        )) == 2
        await db.execute(runs.delete().where(runs.c.run_id == target))
    replay = (await http.post(path, json=first)).json()
    assert replay["input_id"] == a["input_id"] and replay["target_run_id"] is None
    assert (await http.post(path, json=first | {"target_run_id": "missing"})).status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("permission", ["view", "edit"])
async def test_run_recipients_cannot_post_even_malformed_input_or_cancel(inbox, permission):
    http, path, target, factory, owner, recipient, service = inbox
    async with factory.begin() as db:
        await db.execute(resource_shares.insert().values(
            tenant_id="default", recipient_user_id=recipient, granted_by_user_id=owner,
            resource_type="run", resource_id=target, permission=permission, accepted_at=func.now(),
        ))
    payload = message(target_run_id=target)
    accepted = await http.post(path, json=payload)
    assert accepted.status_code == 200
    async with client(service, recipient) as other:
        assert (await other.post(path, json=payload)).status_code == 404
        assert (await other.post(path, content=b"{")).status_code == 404
        assert (await other.get(path)).status_code == 404
        assert (await other.post(f"{path}/{accepted.json()['input_id']}/cancel")).status_code == 404
    assert (await http.post(path, content=b"{")).status_code == 400


@pytest.mark.asyncio
async def test_ownership_lifecycle_and_claim_state_are_checked_at_write_time(inbox):
    http, path, target, factory, owner, *_ = inbox
    payload = message(target_run_id=target)
    accepted = await http.post(path, json=payload)
    assert accepted.status_code == 200
    ident = accepted.json()["input_id"]
    async with factory.begin() as db:
        await db.execute(update(agent_inputs).where(agent_inputs.c.input_id == ident).values(state="claimed", run_attempt=1))
    assert (await http.post(f"{path}/{ident}/cancel")).status_code == 409
    async with factory.begin() as db:
        await db.execute(update(users).where(users.c.id == owner).values(disabled_at=func.now()))
    assert (await http.post(path, json=payload)).status_code == 404
    async with factory.begin() as db:
        await db.execute(update(users).where(users.c.id == owner).values(disabled_at=None))
        await db.execute(update(agent_sessions).where(agent_sessions.c.created_by_user_id == owner).values(
            lifecycle_status="deleting",
        ))
    assert (await http.post(path, json=payload)).status_code == 404


@pytest.mark.asyncio
async def test_a_committed_predecessor_admits_only_the_exact_followup_and_replaces_once(inbox):
    http, path, target, factory, owner, *_ = inbox
    async with factory.begin() as db:
        await db.execute(update(runs).where(runs.c.run_id == target).values(status="completed"))
        await db.execute(update(agent_sessions).where(agent_sessions.c.created_by_user_id == owner).values(
            followup_after_run_id=target,
        ))
    hint = (await http.post(path, json=message(target_run_id=target))).json()
    assert hint["hold_reason"] == "too_late"
    options = {"agent_overrides": {"tier": "schnell"}, "source_policy": {"knowledge": "disabled"}}
    payload = message(target_run_id=target, delivery="next_turn", options=options, replaces_input_id=hint["input_id"])
    response = await http.post(path, json=payload)
    assert response.status_code == 200 and response.json()["hold_reason"] is None
    assert (await http.post(path, json=payload)).json() == response.json()
    assert (await http.post(path, json=payload | {"options": {}})).status_code == 409
    assert (await http.post(path, json=payload | {"client_key": str(uuid.uuid4())})).status_code == 409
    async with factory.begin() as db:
        options = await db.scalar(select(agent_inputs.c.options).where(agent_inputs.c.input_id == response.json()["input_id"]))
        assert options["agent_overrides"]["tier"] == "schnell"
        await db.execute(update(agent_sessions).where(agent_sessions.c.created_by_user_id == owner).values(
            followup_after_run_id=None,
        ))
    assert (await http.post(path, json=payload)).json() == response.json()
    late = await http.post(path, json=message(delivery="next_turn", target_run_id=target))
    assert late.json()["hold_reason"] == "no_confirmed_predecessor"
    assert [row["state"] for row in (await http.get(path)).json()["data"]] == ["cancelled", "pending", "pending"]


@pytest.mark.asyncio
async def test_inputs_require_a_live_author_and_a_readable_canvas_of_the_same_session(inbox):
    http, path, target, factory, owner, *_ = inbox
    sid = path.split("/")[3]
    artifact_id = f"art_{uuid.uuid4().hex}"
    ref = {"kind": "canvas", "id": artifact_id, "revision": 1}
    payload = message(target_run_id=target, source_refs=[ref])
    assert (await http.post(path, json=payload)).status_code == 403
    async with factory.begin() as db:
        await db.execute(run_artifacts.insert().values(
            tenant_id="default", artifact_id=artifact_id, run_id=target, session_id=sid,
            kind="deliverable", revision=2, created_at=1, updated_at=1,
        ))
    assert (await http.post(path, json=payload)).status_code == 403
    async with factory.begin() as db:
        await db.execute(run_artifact_revisions.insert().values(artifact_id=artifact_id, revision=1, created_at=1))
    from inqtrix.harness.contracts.ports import ArtifactNotFound
    from inqtrix.storage.agent_control_postgres import PostgresAgentControlStore

    control = PostgresAgentControlStore(engine=db.bind, app_role="inqtrix_app")
    assert (await control.get_session_artifact_by_id(sid, artifact_id, require_revision=1)).revision == 2
    with pytest.raises(ArtifactNotFound):
        await control.get_session_artifact_by_id(sid, artifact_id, require_revision=2)
    accepted = await http.post(path, json=payload)
    assert accepted.json()["source_refs"] == [{"artifact_id": artifact_id, "revision": 1}]
    assert (await http.post(path, json=payload | {"source_refs": []})).status_code == 409
    async with factory.begin() as db:
        await db.execute(update(users).where(users.c.id == owner).values(erasure_operation_id="erasing"))
    assert (await http.post(path, json=message(target_run_id=target))).status_code == 404
    assert (await http.get(path)).status_code == 404


@pytest.mark.asyncio
async def test_replacement_cannot_lose_a_held_message_when_the_target_is_full(inbox):
    http, path, target, factory, *_ = inbox
    async with factory.begin() as db:
        await db.execute(update(runs).where(runs.c.run_id == target).values(cancel_requested=True))
    for n in range(4):
        result = await http.post(path, json=message(target_run_id=target, text="a" if n == 0 else "b" * 16384))
        assert result.json()["hold_reason"] == "stopped"
        if n == 0:
            held = result.json()["input_id"]
    assert (await http.post(path, json=message(target_run_id=target, text="x" * 16383))).status_code == 200
    replacement = message(target_run_id=target, delivery="next_turn", replaces_input_id=held)
    assert (await http.post(path, json=replacement)).status_code == 409
    old = (await http.get(path)).json()["data"][0]
    assert old["input_id"] == held and old["state"] == "pending"


@pytest.mark.asyncio
async def test_claim_takeover_and_atomic_event_are_bound_to_the_current_attempt(inbox, monkeypatch):
    from types import SimpleNamespace
    from inqtrix.harness.contracts.ports import RunAttemptFenced
    from inqtrix.storage import agent_control_postgres
    from inqtrix.storage.agent_control_postgres import PostgresAgentControlStore
    from inqtrix.storage.runs_orm import run_events

    http, path, target, factory, owner, *_ = inbox
    payload = message(target_run_id=target)
    saved = (await http.post(path, json=payload)).json()
    ids = (saved["input_id"],)
    async with factory.begin() as db:
        await db.execute(update(runs).where(runs.c.run_id == target).values(attempt=1, current_segment_id="first"))
        control = PostgresAgentControlStore(engine=db.bind, app_role="inqtrix_app")
    ctx = SimpleNamespace(
        run_id=target, tenant_id="default", owner_user_id=str(owner), actor_user_id=str(owner), segment_id="first",
        session_id=saved["session_id"], pins=SimpleNamespace(workspace_id=None), attempt=1,
    )
    assert [row.input_id for row in await control.read_inputs(ctx, pending=True)] == list(ids)
    assert await control.transition_inputs(ctx, "claim", ids) == (set(ids), None)
    assert (await http.post(f"{path}/{ids[0]}/cancel")).status_code == 409
    async with factory.begin() as db:
        await db.execute(update(runs).where(runs.c.run_id == target).values(attempt=2))
    with pytest.raises(RunAttemptFenced):
        await control.transition_inputs(ctx, "consume", ids)
    ctx.attempt = 2
    original = agent_control_postgres.append_events

    async def fail_after_event(*args, **kwargs):
        await original(*args, **kwargs)
        raise RuntimeError("interrupted receipt")

    with monkeypatch.context() as patch:
        patch.setattr(agent_control_postgres, "append_events", fail_after_event)
        with pytest.raises(RuntimeError, match="interrupted receipt"):
            await control.transition_inputs(ctx, "consume", ids)
    assert (await http.get(path)).json()["data"][0]["state"] == "claimed"
    assert await control.transition_inputs(ctx, "consume", ids) == (set(ids), 1)
    assert await control.transition_inputs(ctx, "consume", ids) == (set(), None)
    async with factory.begin() as db:
        receipt = (await db.execute(select(run_events).where(run_events.c.run_id == target))).one()
        assert (receipt.type, receipt.attempt, receipt.segment_id) == ("inqtrix.agent.input.consumed", 2, "first")
        assert receipt.data == {"input_id": ids[0], "message_id": f"agent-input:{ids[0]}"}
        confirmed = (await db.execute(select(agent_inputs).where(agent_inputs.c.input_id == ids[0]))).one()
        assert confirmed.run_attempt == 2 and confirmed.checkpoint_message_id == receipt.data["message_id"]
    assert (await http.post(path, json=payload)).json()["state"] == "consumed"


@pytest.mark.asyncio
@pytest.mark.parametrize("cut", ["before_write", "pending_only", "after_checkpoint"])
async def test_hint_recovers_across_a_graph_crash_without_double_delivery(inbox, monkeypatch, cut):
    from dataclasses import replace
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from inqtrix.harness.runtime.segment import run_segment
    from inqtrix.runs.checkpointing import CheckpointerHandle, blocked_checkpoint_types
    from inqtrix.services.agent_input_inbox import AgentInputInbox
    from inqtrix.storage.agent_control_postgres import PostgresAgentControlStore
    from inqtrix.storage.runs_orm import run_events
    from tests._process_loop import limited
    from tests.agents.test_harness_kernel_contract import _text_turn, _user_input
    from tests.agents.test_kernel_checkpoint_durability import SimulatedProcessExit
    from tests.storage.test_checkpoint_ownership_postgres import _graph, claim_config

    http, path, target, factory, owner, *_ = inbox
    message_text = "Include both dates."
    receipt = (await http.post(path, json=message(text=message_text, target_run_id=target))).json()
    async with factory.begin() as db:
        await db.execute(update(runs).where(runs.c.run_id == target).values(attempt=1, current_segment_id="first"))
        control = PostgresAgentControlStore(engine=db.bind, app_role="inqtrix_app")
    handle = CheckpointerHandle(database_url=URL, max_connections=2)
    await handle.aopen()
    saver = handle.saver()
    calls = []

    async def chat(messages, **kwargs):
        calls.append(messages)
        assert (await http.get(path)).json()["data"][0]["state"] == "consumed"
        return _text_turn("Finished.")

    async def drive(attempt):
        graph = _graph(handle, chat)
        ctx = SimpleNamespace(
            run_id=target, tenant_id="default", owner_user_id=str(owner), actor_user_id=str(owner),
            segment_id="first", session_id=receipt["session_id"], pins=SimpleNamespace(workspace_id=None),
            attempt=attempt, authority_check=AsyncMock(), events=SimpleNamespace(flush=AsyncMock()),
        )
        bound = AgentInputInbox(control, ctx, lambda _: None)
        req = SimpleNamespace(
            config=claim_config(ctx), run_id=target, variant=None, presentations={}, remaining_calls=12,
            context=replace(limited(30)(), phases=MagicMock(), inbox=bound),
            restore=AsyncMock(return_value=None), result_calls=frozenset(), before_stream=AsyncMock(),
            first_input=AsyncMock(return_value=_user_input("Compare.")["messages"]),
            resume_value=AsyncMock(), execution_snapshot=dict,
        )
        return await run_segment(
            req, graphs=SimpleNamespace(graph=lambda *args: graph), control=control, run_store=SimpleNamespace(
                achildren=AsyncMock(return_value=[]),
            ), checkpointer=handle, probe=blocked_checkpoint_types,
        )

    put, write = saver.aput, saver.aput_writes
    hint_written = False

    async def put_writes(config, writes, task_id, task_path=""):
        nonlocal hint_written
        receives = any(
            key == "messages" and any(getattr(m, "id", None) == "agent-input:" + receipt["input_id"]
                                      for m in (value if isinstance(value, list) else [value]))
            for key, value in writes
        )
        if receives and cut == "before_write":
            raise SimulatedProcessExit()
        await write(config, writes, task_id, task_path)
        hint_written |= receives

    async def checkpoint(config, data, metadata, versions):
        if hint_written and cut == "pending_only":
            raise SimulatedProcessExit()
        saved = await put(config, data, metadata, versions)
        if hint_written and cut == "after_checkpoint":
            raise SimulatedProcessExit()
        return saved

    try:
        async with asyncio.timeout(15):
            with monkeypatch.context() as patch:
                patch.setattr(saver, "aput", checkpoint)
                patch.setattr(saver, "aput_writes", put_writes)
                with pytest.raises(SimulatedProcessExit):
                    await drive(1)
            assert not calls
            assert (await http.get(path)).json()["data"][0]["state"] == "claimed"
            async with factory.begin() as db:
                await db.execute(update(runs).where(runs.c.run_id == target).values(attempt=2))
            outcome = await drive(2)
            assert outcome.kind == "completed", outcome.error
            assert len(calls) == 1 and str(calls[0]).count(message_text) == 1
            assert (await http.get(path)).json()["data"][0]["state"] == "consumed"
            async with factory.begin() as db:
                logged = (await db.execute(select(run_events.c.data).where(
                    run_events.c.run_id == target, run_events.c.type == "inqtrix.agent.input.consumed",
                ))).scalars().all()
                assert [item["input_id"] for item in logged] == [receipt["input_id"]]
    finally:
        await handle.adelete_thread_strict(target)
        await handle.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["answer", "stopping", "unconfirmed", "failed", "cancelled", "disabled_owner"])
async def test_only_the_landed_full_answer_releases_the_followup(inbox, ending):
    from unittest.mock import AsyncMock

    from inqtrix.runs.postgres_store import PostgresRunStore

    http, path, target, factory, owner, editor, _ = inbox
    for delivery in ("next_step", "next_turn"):
        assert (await http.post(path, json=message(delivery=delivery, target_run_id=target))).status_code == 200
    async with factory.begin() as db:
        await db.execute(update(runs).where(runs.c.run_id == target).values(
            attempt=2, claimed_by="agent-test", cancel_requested=ending == "stopping",
        ))
        if ending == "disabled_owner":
            await db.execute(resource_shares.insert().values(
                tenant_id="default", recipient_user_id=editor, granted_by_user_id=owner,
                resource_type="run", resource_id=target, permission="edit", accepted_at=func.now(),
            ))
            await db.execute(update(runs).where(runs.c.run_id == target).values(execution_actor_user_id=editor))
    queue = AsyncMock()
    backend = PostgresRunStore(
        engine=build_engine(URL), app_role="inqtrix_app", dispatch_queue=queue, max_concurrent=3,
        max_queue_size=8, completed_ttl_seconds=300, worker_id="agent-test", recover_orphans=False,
    )

    async def predecessor():
        async with factory.begin() as db:
            return await db.scalar(select(agent_sessions.c.followup_after_run_id).where(
                agent_sessions.c.created_by_user_id == owner,
            ))

    try:
        assert not await backend.acomplete(target, {}, fence_attempt=1, full_answer=True)
        assert await predecessor() is None
        assert all(r["hold_reason"] is None for r in (await http.get(path)).json()["data"])
        if ending == "disabled_owner":
            async with factory.begin() as db:
                await db.execute(update(users).where(users.c.id == owner).values(disabled_at=func.now()))
        if ending == "failed":
            assert await backend.afail(target, "Example", fence_attempt=2)
        elif ending == "cancelled":
            assert await backend.amark_cancelled(target, reason="cancelled", fence_attempt=2)
        else:
            assert await backend.acomplete(target, {}, fence_attempt=2, full_answer=ending != "unconfirmed")
        if ending == "disabled_owner":
            async with factory.begin() as db:
                assert await db.scalar(select(runs.c.status).where(runs.c.run_id == target)) == "completed"
                await db.execute(update(users).where(users.c.id == owner).values(disabled_at=None))
        hint, follow = (await http.get(path)).json()["data"]
        assert hint["hold_reason"] and hint["state"] == "pending"
        assert follow["state"] == "pending"
        if ending == "answer":
            assert await predecessor() == target
            assert follow["hold_reason"] is None and hint["hold_reason"] == "too_late"
            from inqtrix.runs.records import RunSessionActive

            async def submit():
                return await backend.asubmit(
                    question="New", stack_name="default", work=None, mode="agent_kernel", kind="agent",
                    session_id=hint["session_id"], workflow_contract=1, created_by_user_id=owner,
                    created_by_tenant_id="default",
                )

            with pytest.raises(RunSessionActive):
                await submit()
            assert await predecessor() == target
            queue.enqueue.assert_not_awaited()
            assert (await http.post(f"{path}/{follow['input_id']}/cancel")).status_code == 200
            started = await submit()
            assert await predecessor() is None
            late = await http.post(path, json=message(delivery="next_turn", target_run_id=target))
            assert late.json()["hold_reason"] == "no_confirmed_predecessor"
            async with factory.begin() as db:
                await db.execute(runs.delete().where(runs.c.run_id == started["run_id"]))
        else:
            assert await predecessor() is None and follow["hold_reason"]
    finally:
        await backend.aclose()


@pytest.mark.asyncio
async def test_two_workers_bind_the_oldest_order_and_its_charge_once_across_a_rollback(inbox, monkeypatch):
    from unittest.mock import AsyncMock

    from inqtrix.auth.principal import Principal
    from inqtrix.quota.models import QuotaDimension
    from inqtrix.runs import postgres_store
    from inqtrix.runs.records import RunSessionActive
    from inqtrix.services.quota_service import QuotaService
    from inqtrix.settings import QuotaSettings
    from inqtrix.storage.quota_orm import quota_usage_adjustments, quota_usage_counters
    from inqtrix.storage.quota_postgres import PostgresQuotaStore

    http, path, target, factory, owner, _, service = inbox
    sid = path.split("/")[3]
    inputs = [message(delivery="next_turn", target_run_id=target) for _ in range(2)]
    ids = [(await http.post(path, json=body)).json()["input_id"] for body in inputs]
    assert await service.store.due_followups(sid) == []
    async with factory.begin() as db:
        await db.execute(update(runs).where(runs.c.run_id == target).values(status="completed"))
        await db.execute(update(agent_sessions).where(agent_sessions.c.id == sid).values(followup_after_run_id=target))
    [first] = await service.store.due_followups(sid)
    assert first.row.input_id == ids[0]
    assert first in await service.store.due_followups(None)
    principal = Principal(user_id=owner, kind="oidc_session", role="member")
    queue = AsyncMock()
    stores = [postgres_store.PostgresRunStore(
        engine=build_engine(URL), app_role="inqtrix_app", dispatch_queue=queue, max_concurrent=3,
        max_queue_size=8, completed_ttl_seconds=300, worker_id=name, recover_orphans=False,
    ) for name in ("left", "right")]
    meter = QuotaService(
        settings=QuotaSettings(enabled=True, runs_default=1),
        store=PostgresQuotaStore(app_role="inqtrix_app", session_factory=factory),
    )

    async def submit(store):
        return await store.asubmit(
            question=first.row.text, mode="agent_kernel", kind="agent", session_id=sid, stack_name="default",
            workflow_contract=1, work=None, created_by_user_id=owner, created_by_tenant_id="default",
            followup=first, run_quota=meter.run_quota(principal),
        )

    async def balances():
        async with factory.begin() as db:
            return (
                await db.scalar(select(func.count()).select_from(runs).where(runs.c.session_id == sid)),
                await db.scalar(select(func.count()).select_from(quota_usage_adjustments).where(
                    quota_usage_adjustments.c.subject_user_id == owner,
                )),
                await db.scalar(select(quota_usage_counters.c.used).where(
                    quota_usage_counters.c.subject_user_id == owner,
                    quota_usage_counters.c.dimension == QuotaDimension.RUNS.value,
                )),
            )

    try:
        from inqtrix.exceptions import RunNotFound

        async with factory.begin() as db:
            await db.execute(update(users).where(users.c.id == owner).values(erasure_operation_id="erasing"))
        with pytest.raises(RunNotFound):
            await submit(stores[0])
        assert await balances() == (1, 0, None)
        async with factory.begin() as db:
            await db.execute(update(users).where(users.c.id == owner).values(erasure_operation_id=None))
        with monkeypatch.context() as patch:
            patch.setattr(postgres_store, "append_events", AsyncMock(side_effect=RuntimeError("queue event")))
            with pytest.raises(RuntimeError, match="queue event"):
                await submit(stores[0])
        assert await balances() == (1, 0, None)
        assert [first] == await service.store.due_followups(sid)
        queue.enqueue.side_effect = RuntimeError("queue unavailable")
        results = await asyncio.gather(*(submit(store) for store in stores), return_exceptions=True)
        assert sum(isinstance(result, RunSessionActive) for result in results) == 1
        [accepted] = [result for result in results if isinstance(result, dict)]
        assert await balances() == (2, 1, 1)
        queue.enqueue.assert_awaited_once()
        assert await service.store.due_followups(sid) == []
        replay = (await http.post(path, json=inputs[0])).json()
        assert replay["state"] == "claimed" and replay["followup_run_id"] == accepted["run_id"]
        with pytest.raises(RunSessionActive):
            await submit(stores[0])
        assert await balances() == (2, 1, 1)
    finally:
        for store in stores:
            await store.aclose()
        async with factory.begin() as db:
            for table in (quota_usage_adjustments, quota_usage_counters):
                await db.execute(table.delete().where(table.c.subject_user_id == owner))


@pytest_asyncio.fixture
async def ready_order(inbox):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from inqtrix.runs.postgres_store import PostgresRunStore
    from inqtrix.services.agent_context import AgentContextResolver
    from inqtrix.services.quota_service import QuotaService
    from inqtrix.services.run_service import RunService
    from inqtrix.settings import QuotaSettings, Settings
    from inqtrix.storage.quota_orm import quota_usage_adjustments, quota_usage_counters
    from inqtrix.storage.quota_postgres import PostgresQuotaStore

    http, path, target, factory, owner, _, sessions = inbox
    sid = path.split("/")[3]
    payload = message(delivery="next_turn", target_run_id=target)
    assert (await http.post(path, json=payload)).status_code == 200
    async with factory.begin() as db:
        await db.execute(update(runs).where(runs.c.run_id == target).values(status="completed"))
        await db.execute(update(agent_sessions).where(agent_sessions.c.id == sid).values(followup_after_run_id=target))
    queue = AsyncMock()
    backend = PostgresRunStore(
        engine=build_engine(URL), app_role="inqtrix_app", dispatch_queue=queue, max_concurrent=3,
        max_queue_size=8, completed_ttl_seconds=300, worker_id="worker", recover_orphans=False,
    )
    meter = QuotaService(settings=QuotaSettings(enabled=True, runs_default=1),
                         store=PostgresQuotaStore(app_role="inqtrix_app", session_factory=factory))
    settings = Settings()
    from inqtrix.agents.kernel.algorithm import kernel_workflow

    registry = SimpleNamespace(ids=lambda **_: ("agent_kernel",), workflow=lambda _: kernel_workflow(object()))
    resolver = AgentContextResolver(providers=None, strategies=None, settings=settings, registry=registry)
    service = RunService(
        run_store=backend, quota_service=meter, session_store=sessions.store, scoped_accounts=True,
        resolver=resolver, registry=registry, runtime=SimpleNamespace(settings=settings),
        dependency_authorizer=AsyncMock(), answer_artifact_store=AsyncMock(),
    )
    try:
        yield backend, service, queue, meter
    finally:
        await backend.aclose()
        async with factory.begin() as db:
            await db.execute(runs.delete().where(runs.c.created_by_user_id == owner, runs.c.session_id.is_(None)))
            for table in (quota_usage_adjustments, quota_usage_counters):
                await db.execute(table.delete().where(table.c.subject_user_id == owner))


@pytest.mark.asyncio
async def test_recovered_order_keeps_its_own_trace_across_worker_segments(inbox, ready_order, recording):
    from inqtrix.observability.otel import operation_span, run_execute_span
    from inqtrix.runs.records import RunSessionActive

    _, path, _, factory, _, _, sessions = inbox
    [order] = await sessions.store.due_followups(path.split("/")[3])
    _, service, queue, _ = ready_order
    with operation_span("maintenance") as outer:
        await service.start_followups()
        queue.enqueue.assert_awaited_once()
        run_id = queue.enqueue.await_args.kwargs["run_id"]
        async with factory.begin() as db:
            payload = await db.scalar(select(runs.c.request_payload).where(runs.c.run_id == run_id))
        [submit] = [s for s in recording.get_finished_spans() if s.name == "inqtrix.followup.submit"]
        assert submit.parent is None and submit.context.trace_id != outer.context.trace_id
        for attempt in (1, 2):
            with run_execute_span(run_id=run_id, tenant_id="default", attempt=attempt, payload=payload) as segment:
                assert segment.parent.span_id == submit.context.span_id
                assert segment.context.trace_id == submit.context.trace_id
        # A stale discovery may submit again after the original commit.
        with pytest.raises(RunSessionActive):
            await service._start_order(order)
        queue.enqueue.assert_awaited_once()
        attempts = [s for s in recording.get_finished_spans() if s.name == "inqtrix.followup.submit"]
        assert len(attempts) == 2 and attempts[1].parent is None
        assert attempts[1].context.trace_id != submit.context.trace_id


@pytest.mark.asyncio
async def test_manual_and_scheduled_starts_cannot_both_spend_the_last_unit(inbox, ready_order):
    from inqtrix.auth.principal import Principal
    from inqtrix.quota.models import QuotaExceeded
    from inqtrix.storage.quota_orm import quota_usage_counters

    http, path, _, factory, owner, _, _ = inbox
    backend, service, queue, meter = ready_order
    principal = Principal(user_id=owner, kind="oidc_session", role="member")
    # A manual root in a different conversation has the same quota account.
    manual, scheduled = await asyncio.gather(
        backend.asubmit(
            question="Separate", mode="research", stack_name="default", work=None, workflow_contract=1,
            created_by_user_id=owner, created_by_tenant_id="default", run_quota=meter.run_quota(principal),
        ),
        service.start_followups(), return_exceptions=True,
    )
    assert scheduled is None
    [row] = (await http.get(path)).json()["data"]
    if isinstance(manual, QuotaExceeded):
        assert row["state"] == "claimed" and row["followup_run_id"]
    else:
        assert isinstance(manual, dict)
        assert row["state"] == "pending" and row["hold_reason"] == "quota_exceeded"
    await service.start_followups()
    queue.enqueue.assert_awaited_once()
    async with factory.begin() as db:
        assert await db.scalar(select(quota_usage_counters.c.used).where(
            quota_usage_counters.c.subject_user_id == owner,
        )) == 1
        assert await db.scalar(select(func.count()).select_from(runs).where(runs.c.created_by_user_id == owner)) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("removed", ["target", "predecessor"])
async def test_removing_a_link_never_attaches_an_old_order_to_a_new_root(inbox, removed):
    from unittest.mock import AsyncMock

    from inqtrix.runs.postgres_store import PostgresRunStore

    http, path, target, factory, owner, _, sessions = inbox
    sid = path.split("/")[3]
    assert (await http.post(path, json=message(delivery="next_turn", target_run_id=target))).status_code == 200
    previous = f"run-{uuid.uuid4()}"
    async with factory.begin() as db:
        await db.execute(update(runs).where(runs.c.run_id == target).values(status="completed"))
        await db.execute(runs.insert().values(
            run_id=previous, tenant_id="default", session_id=sid, created_by_user_id=owner,
            created_by_tenant_id="default", execution_actor_user_id=owner, question="Follow-up",
            created_at=2, mode="agent_kernel", kind="agent", status="completed", workflow_contract=1,
        ))
        await db.execute(update(agent_sessions).where(agent_sessions.c.id == sid).values(followup_after_run_id=previous))
    backend = PostgresRunStore(
        engine=build_engine(URL), app_role="inqtrix_app", dispatch_queue=AsyncMock(), max_concurrent=3,
        max_queue_size=8, completed_ttl_seconds=300, worker_id="worker", recover_orphans=False,
    )
    try:
        assert len(await sessions.store.due_followups(sid)) == 1
        await backend.adelete(target if removed == "target" else previous, requester_user_id=owner)
        new = await backend.asubmit(
            question="New", mode="agent_kernel", kind="agent", session_id=sid, stack_name="default",
            workflow_contract=1, work=None, created_by_user_id=owner, created_by_tenant_id="default",
        )
        assert await backend.acomplete(new["run_id"], {}, full_answer=True)
        assert not await sessions.store.due_followups(sid)
        [held] = (await http.get(path)).json()["data"]
        assert held["hold_reason"] and held["followup_run_id"] is None
    finally:
        await backend.aclose()
