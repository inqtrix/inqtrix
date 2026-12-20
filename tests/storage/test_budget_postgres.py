"""Durable leases and settlements share the semantics of the single-loop ledger."""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import event, func, text

from inqtrix.harness.budget import AccountGuard
from inqtrix.harness.contracts.budget import BudgetLimits, BudgetMeter as M, BudgetPurpose as P, SettlementStatus
from inqtrix.harness.contracts.errors import BudgetExhausted
from inqtrix.harness.contracts.ports import RunAttemptFenced
from inqtrix.quota.models import QuotaAdjustmentConflict, QuotaDimension, QuotaSubject, current_period_start
from inqtrix.storage.db import build_session_factory, tenant_session
from inqtrix.storage.identity_orm import resource_shares
from inqtrix.storage.migrate import run_migrations
from inqtrix.storage.quota_postgres import PostgresQuotaStore
from tests.storage._canonical_users import ensure_canonical_users
from tests.storage.test_checkpoint_ownership_postgres import CONTRACTS, running_attempt

pytestmark = pytest.mark.postgres
URL = os.environ.get("INQTRIX_TEST_DATABASE_URL", "")


@pytest.fixture(scope="session", autouse=True)
def migrated():
    if URL:
        run_migrations(URL)


def ledger_for(engine, tenant="default", *, subject=None):
    from inqtrix.harness import BUDGET_TRANSITIONS
    from inqtrix.runs.budget_postgres import PostgresBudgetLedger

    return PostgresBudgetLedger(
        factory=build_session_factory(engine), tenant_id=tenant, app_role="inqtrix_app", transitions=BUDGET_TRANSITIONS, subject=subject,
    )


@pytest_asyncio.fixture
async def running():
    async with running_attempt() as (_, store, engine, claim):
        yield store, engine, claim, ledger_for(engine)


async def takeover(store, engine, claim):
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE runs SET lease_until=0 WHERE run_id=:run"), {"run": claim.run_id})
    successor = await store.aclaim_for_execution(
        claim.run_id, "default", allow_takeover=True, workflow_contracts=CONTRACTS,
    )
    assert successor and successor.attempt == claim.attempt + 1 and successor.segment_id == claim.segment_id
    return successor


async def start(ledger, claim):
    return await AccountGuard.start(ledger, claim.run_id, claim.segment_id, claim.attempt, clock=lambda: 50)


async def reserve(guard, amount):
    return await guard.reserve_call(
        purpose=P.ANSWER, provider="local", model="test", est_input_tokens=amount, max_output_tokens=0,
    )


@pytest_asyncio.fixture
async def shared(running):
    store, engine, _, _ = running
    factory = build_session_factory(engine)
    owner, editor = uuid.uuid4(), uuid.uuid4()
    async with factory.begin() as db:
        await ensure_canonical_users(db, (owner, editor))
    submitted = await store.asubmit(
        question="Example", stack_name="default", mode="agent_kernel", kind="agent", work=None,
        created_by_user_id=owner, created_by_tenant_id="default", request_payload={"question": "Example"},
        workflow_contract=CONTRACTS["agent_kernel"],
    )
    rid = submitted["run_id"]
    async with factory.begin() as db:
        await db.execute(resource_shares.insert().values(
            tenant_id="default", recipient_user_id=editor, resource_type="run", resource_id=rid,
            permission="edit", granted_by_user_id=owner, accepted_at=func.now(),
        ))
    try:
        claim = await store.aclaim_for_execution(rid, "default", allow_takeover=False, workflow_contracts=CONTRACTS)
        assert claim.execution_actor_user_id == owner
        yield store, engine, claim, owner, editor, PostgresQuotaStore(session_factory=factory, app_role="inqtrix_app")
    finally:
        async with factory.begin() as db:
            await db.execute(text("DELETE FROM resource_shares WHERE resource_id=:rid"), {"rid": rid})
            await db.execute(text("DELETE FROM runs WHERE run_id=:rid"), {"rid": rid})
            for table, key in (("quota_usage_adjustments", "subject_user_id"), ("quota_usage_counters", "subject_user_id"),
                               ("user_events", "target_user_id"), ("user_authorization_generations", "user_id"),
                               ("users", "id")):
                await db.execute(text(f"DELETE FROM {table} WHERE {key} IN (:a, :b)"), {"a": owner, "b": editor})


async def amounts(quota, *actors, now=50):
    return await quota.read_usage(
        tenant_id="default", subject_user_ids=actors, now=now,
        dimensions=[QuotaDimension.LLM_TOKENS, QuotaDimension.EMBEDDING_TOKENS],
    )


@pytest.mark.parametrize("takeover_before_read", [False, True])
@pytest.mark.asyncio
async def test_two_executions_share_a_segment_but_only_replays_share_the_quota_receipt(shared, takeover_before_read):
    store, engine, claim, actor, _, quota = shared
    ledger = ledger_for(engine, subject=QuotaSubject("default", actor))
    rid = claim.run_id
    await ledger.open_root(rid, "quick", BudgetLimits(total_tokens=200, hard_wall_seconds=600))
    for amount, total in ((17, 17), (18, 35), (18, 53)):
        guard = await start(ledger, claim)
        item = await reserve(guard, amount)
        guard.settle_call(item, sent=True, input_tokens=amount, output_tokens=0)
        settlement = await guard.fold()
        assert await guard.fold() == settlement
        finished = claim
        if takeover_before_read and total < 53:
            claim = await takeover(store, engine, finished)
        other = ledger_for(engine)
        assert (await amounts(quota, actor))[actor][QuotaDimension.LLM_TOKENS] == total
        for _ in range(2):
            result = (await other.snapshot(rid)).last_settlement
            assert result == settlement and result.attempt == finished.attempt
            assert result.billing_id("llm") == f"run:{rid}:{finished.segment_id}:{finished.attempt}:llm"
            assert await quota.add_usage_once(
                tenant_id="default", subject_user_id=actor, dimension=QuotaDimension.LLM_TOKENS,
                period_start=current_period_start(0), amount=result.known[M.INPUT_TOKENS],
                adjustment_id=result.billing_id("llm"),
            ) == total
        account = await other.snapshot(rid)
        assert account.committed[M.INPUT_TOKENS] == total and account.lease is None
        assert account.hard_deadline_at == 650
        if not takeover_before_read and total < 53:
            claim = await takeover(store, engine, claim)


@pytest.mark.parametrize("fast_answer", [False, True])
@pytest.mark.asyncio
async def test_a_shared_run_charges_the_actor_of_each_segment_even_after_an_early_reply(shared, fast_answer):
    store, engine, claim, a, b, quota = shared
    rid = claim.run_id
    await ledger_for(engine).open_root(rid, "standard", BudgetLimits(total_tokens=100))
    now = 50
    for actor, following, tokens in ((a, b, 17), (b, a, 11), (a, None, 7)):
        assert claim.execution_actor_user_id == actor
        ledger = ledger_for(engine, subject=QuotaSubject("default", actor))
        guard = await AccountGuard.start(ledger, rid, claim.segment_id, claim.attempt, clock=lambda: now)
        guard.settle_call(await reserve(guard, tokens), sent=True, input_tokens=tokens, output_tokens=0)
        if following:
            assert await store.amark_waiting(rid, status="waiting_for_input", fence_attempt=claim.attempt)
            if fast_answer:
                await store.aresume_run(rid, actor_user_id=following)
        receipt = await guard.fold()
        now = 32 * 86400
        assert await guard.fold() == receipt
        if following:
            if not fast_answer:
                await store.aresume_run(rid, actor_user_id=following)
            claim = await store.aclaim_for_execution(rid, "default", allow_takeover=False, workflow_contracts=CONTRACTS)
    first, later = await amounts(quota, a, b), await amounts(quota, a, b, now=now)
    assert [first[actor][QuotaDimension.LLM_TOKENS] for actor in (a, b)] == [17, 0]
    assert [later[actor][QuotaDimension.LLM_TOKENS] for actor in (a, b)] == [7, 11]


@pytest.mark.asyncio
async def test_only_measured_portions_are_charged_at_a_fenced_close(shared):
    store, engine, claim, actor, _, quota = shared
    ledger = ledger_for(engine, subject=QuotaSubject("default", actor))
    rid = claim.run_id
    await ledger.open_root(rid, "quick", BudgetLimits(total_tokens=200))
    old = await start(ledger, claim)
    old.settle_call(await reserve(old, 3), sent=True, input_tokens=3, output_tokens=0)
    successor = await takeover(store, engine, claim)
    with pytest.raises(RunAttemptFenced):
        await old.fold()
    guard = await start(ledger, successor)
    item = await guard.reserve_call(
        purpose=P.ANSWER, provider="local", model="m", est_input_tokens=15, max_output_tokens=10,
    )
    guard.settle_call(item, sent=True, input_tokens=15, cache_read_tokens=5, output_tokens=3, output_final=False)
    item = await guard.reserve_call(
        purpose=P.EMBEDDING, provider="local", model="m", est_input_tokens=7, max_output_tokens=0,
    )
    guard.settle_call(item, sent=True, input_tokens=7, output_tokens=None)
    await reserve(guard, 1)
    result = await guard.fold()
    assert result.unknown_charge[M.OUTPUT_TOKENS] == 7
    assert (await ledger.snapshot(rid)).unknown_leases == 1
    assert (await amounts(quota, actor))[actor] == {QuotaDimension.LLM_TOKENS: 13, QuotaDimension.EMBEDDING_TOKENS: 7}


@pytest.mark.asyncio
async def test_an_embedding_conflict_rolls_back_the_account_and_llm_charge(shared):
    _, engine, claim, actor, _, quota = shared
    ledger = ledger_for(engine, subject=QuotaSubject("default", actor))
    await ledger.open_root(claim.run_id, "quick", BudgetLimits(total_tokens=100))
    guard = await start(ledger, claim)
    guard.settle_call(await reserve(guard, 19), sent=True, input_tokens=19, output_tokens=0)
    item = await guard.reserve_call(
        purpose=P.EMBEDDING, provider="local", model="m", est_input_tokens=5, max_output_tokens=0,
    )
    guard.settle_call(item, sent=True, input_tokens=5, output_tokens=None)
    await quota.add_usage_once(
        tenant_id="default", subject_user_id=actor, dimension=QuotaDimension.EMBEDDING_TOKENS,
        amount=7, period_start=0, adjustment_id=f"run:{claim.run_id}:{claim.segment_id}:{claim.attempt}:embedding",
    )
    with pytest.raises(QuotaAdjustmentConflict):
        await guard.fold()
    assert (await amounts(quota, actor))[actor] == {QuotaDimension.LLM_TOKENS: 0, QuotaDimension.EMBEDDING_TOKENS: 7}
    account = await ledger.snapshot(claim.run_id)
    assert account.lease == guard.lease and account.last_settlement is None
    async with engine.connect() as db:
        assert await db.scalar(text(
            "SELECT count(*) FROM quota_usage_adjustments WHERE subject_user_id=:id"
        ), {"id": actor}) == 1


@pytest.mark.asyncio
async def test_erasure_during_closing_never_recreates_personal_counters(shared):
    _, engine, claim, actor, _, quota = shared
    ledger = ledger_for(engine, subject=QuotaSubject("default", actor))
    await ledger.open_root(claim.run_id, "quick", BudgetLimits(total_tokens=100))
    guard = await start(ledger, claim)
    guard.settle_call(await reserve(guard, 7), sent=True, input_tokens=7, output_tokens=0)
    async with engine.begin() as db:
        await db.execute(text("UPDATE users SET erasure_operation_id='erase' WHERE id=:id"), {"id": actor})
        deleting = await db.scalar(text("SELECT pg_backend_pid()"))
        closing = asyncio.create_task(guard.fold())
        # Observe an actual overlap with the uncommitted erasure, independent of scheduler speed.
        async with asyncio.timeout(8):
            while not await db.scalar(text(
                "SELECT EXISTS(SELECT FROM pg_locks WHERE NOT granted AND :pid = ANY(pg_blocking_pids(pid)))"
            ), {"pid": deleting}):
                assert not closing.done()
                await asyncio.sleep(0.01)
    result = await closing
    assert (await ledger.snapshot(claim.run_id)).last_settlement == result
    assert (await amounts(quota, actor))[actor][QuotaDimension.LLM_TOKENS] == 0
    async with engine.connect() as db:
        assert await db.scalar(text(
            "SELECT count(*) FROM quota_usage_adjustments WHERE subject_user_id=:id"
        ), {"id": actor}) == 0


@pytest.mark.asyncio
async def test_old_owner_cannot_write_after_takeover_even_before_the_successor_leases(running):
    store, engine, first, ledger = running
    rid = first.run_id
    await ledger.open_root(rid, "quick", BudgetLimits(total_tokens=80, limits={M.INPUT_TOKENS: 60}))
    guard = await start(ledger, first)
    await reserve(guard, 33)
    # The joint grant grows by a quarter of the remaining 60.
    assert guard.lease.total_tokens == 35
    assert guard.lease.amounts[M.INPUT_TOKENS] == 33
    second = await takeover(store, engine, first)
    with pytest.raises(RunAttemptFenced):
        await guard.fold()
    with pytest.raises(RunAttemptFenced):
        await ledger.extend_lease(guard.lease, {M.INPUT_TOKENS: 34})
    with pytest.raises(RunAttemptFenced):
        await ledger.lease_segment(rid, "wrong", second.attempt, now=60)
    owner = await start(ledger_for(engine), second)
    assert owner.headroom(M.INPUT_TOKENS) == 27 and owner.headroom(M.OUTPUT_TOKENS) == 45
    recovered = await ledger.snapshot(rid)
    assert recovered.last_settlement.status is SettlementStatus.CHARGED_UNKNOWN
    assert recovered.last_settlement.attempt == first.attempt
    assert not recovered.last_settlement.known and recovered.unknown_leases == 1
    assert recovered.lease == owner.lease
    assert not recovered.cost_known


@pytest.mark.asyncio
async def test_open_root_participates_in_the_run_transaction_and_never_crosses_tenants(running):
    _, engine, claim, ledger = running
    factory = build_session_factory(engine)
    with pytest.raises(RuntimeError, match="rollback"):
        async with tenant_session(factory, tenant_id="default", app_role="inqtrix_app") as db:
            await ledger.open_root_in(db, claim.run_id, "quick", BudgetLimits())
            raise RuntimeError("rollback")
    with pytest.raises(KeyError):
        await ledger.snapshot(claim.run_id)
    account = await ledger.open_root(claim.run_id, "quick", BudgetLimits())
    assert await ledger.snapshot(claim.run_id) == account
    other = ledger_for(engine, "other")
    with pytest.raises(KeyError):
        await other.snapshot(claim.run_id)
    with pytest.raises(ValueError, match="tenant"):
        ledger_for(engine, subject=QuotaSubject("other", uuid.uuid4()))


@pytest.mark.asyncio
async def test_parallel_claimants_serialize_and_provider_calls_need_no_sql(running):
    _, engine, claim, ledger = running
    await ledger.open_root(claim.run_id, "quick", BudgetLimits(limits={M.MODEL_CALLS: 40}))
    results = await asyncio.gather(start(ledger, claim), start(ledger_for(engine), claim), return_exceptions=True)
    assert sum(isinstance(item, RuntimeError) for item in results) == 1
    guard, = [item for item in results if isinstance(item, AccountGuard)]
    statements = []

    def statement(*args):
        statements.append(args[2])

    event.listen(engine.sync_engine, "before_cursor_execute", statement)
    try:
        for _ in range(10):
            guard.settle_call(await reserve(guard, 1), input_tokens=1, output_tokens=0, sent=True)
        assert not statements
        await reserve(guard, 1)
        assert any("FOR UPDATE" in sql and "run_budget_accounts" in sql for sql in statements)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", statement)
    result = await guard.fold()
    assert result.known[M.MODEL_CALLS] == 10 and result.unknown_charge[M.MODEL_CALLS] == 1


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.asyncio
async def test_parking_still_allows_the_finishing_attempt_to_fold_but_not_to_extend(running, resume):
    store, _, claim, ledger = running
    rid = claim.run_id
    await ledger.open_root(rid, "quick", BudgetLimits(total_tokens=80))
    guard = await start(ledger, claim)
    guard.settle_call(await reserve(guard, 7), sent=True, input_tokens=7, output_tokens=0)
    assert await store.amark_waiting(rid, status="waiting_for_input", fence_attempt=claim.attempt)
    if resume:
        await store.aresume_run(rid)
    with pytest.raises(RunAttemptFenced):
        await ledger.extend_lease(guard.lease, {M.INPUT_TOKENS: 30})
    result = await guard.fold()
    assert result.segment_id == claim.segment_id and result.known[M.INPUT_TOKENS] == 7
    if resume:
        next_claim = await store.aclaim_for_execution(
            rid, "default", allow_takeover=False, workflow_contracts=CONTRACTS,
        )
        assert next_claim.segment_id != claim.segment_id
        assert (await start(ledger, next_claim)).headroom(M.INPUT_TOKENS) == 73


@pytest.mark.asyncio
async def test_queued_root_and_budget_commit_together_and_survive_worker_takeover(running):
    from inqtrix.harness.contracts.budget import RootBudget

    store, engine, _, ledger = running
    limits = BudgetLimits(total_tokens=200, run_token_ceiling=300, limits={M.MODEL_CALLS: 12})
    submitted = await store.asubmit(
        question="Test", stack_name="default", mode="agent_kernel", kind="agent", work=None,
        root_budget=RootBudget(tier="schnell", limits=limits), request_payload={"question": "Test"},
        workflow_contract=CONTRACTS["agent_kernel"],
    )
    rid = submitted["run_id"]
    try:
        account = await ledger.snapshot(rid)
        assert account.tier == "schnell" and account.limits == limits and account.lease is None
        claim = await store.aclaim_for_execution(rid, "default", allow_takeover=False, workflow_contracts=CONTRACTS)
        guard = await start(ledger, claim)
        guard.settle_call(await reserve(guard, 17), sent=True, input_tokens=17, output_tokens=0)
        await guard.fold()
        successor = await takeover(store, engine, claim)
        resumed = await start(ledger_for(engine), successor)
        assert resumed.view().run_token_ceiling == 300
        assert resumed.headroom(M.INPUT_TOKENS) == 183
        assert resumed.headroom(M.MODEL_CALLS) == 11
        await resumed.fold()
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM runs WHERE run_id=:rid"), {"rid": rid})
    with pytest.raises(KeyError):
        await ledger.snapshot(rid)


@pytest.mark.asyncio
@pytest.mark.parametrize(("metered", "remaining"), [(False, None), (True, None), (True, 23), (True, 0)])
async def test_worker_folds_the_admitted_root_before_acknowledgement(shared, monkeypatch, metered, remaining):
    from unittest.mock import AsyncMock

    from inqtrix import aio
    from inqtrix.auth.principal import Principal, UserContext
    from inqtrix.harness.contracts.budget import current_budget_guard, current_capacity_subject
    from inqtrix.harness.contracts.segments import CancelSignal
    from inqtrix.providers.base import ProviderContext
    from inqtrix.runs.valkey_queue import QueuedJob
    from inqtrix.server.container import build_container
    from inqtrix.settings import Settings
    from inqtrix.worker.loop import WorkerLoop
    from tests.contract._app import StubLLM, StubSearch, minimal_agent_result

    from inqtrix.services.quota_service import QuotaService
    from inqtrix.settings import QuotaSettings

    store, engine, _, actor, _, quota = shared
    app = build_container(
        providers=ProviderContext(llm=StubLLM(), search=StubSearch()), strategies=None,
        settings=Settings(), semaphore_factory=lambda: asyncio.Semaphore(2), run_store=store,
    )
    queue = AsyncMock()
    worker = WorkerLoop(
        store=store, queue=queue, resolver=app.resolver, registry=app.registry, runtime=app.runtime,
        concurrency=1, max_attempts=3, heartbeat_seconds=10, claim_idle_seconds=90,
        dependency_authorizer=AsyncMock(),
        quota_service=QuotaService(
            store=quota, settings=QuotaSettings(enabled=True, llm_tokens_default=100 if remaining is not None else 0),
        ) if metered else None,
    )
    principal = Principal(user_id=actor, tenant_id="default", kind="oidc_session")
    submitted = await app.run_service.asubmit(
        question="Question", history="", messages=[], resolved=app.resolver.resolve({"mode": "research"}),
        principal=principal, workspace_id=None,
        token_budget=200,
    )
    rid = submitted["run_id"]
    ledger = ledger_for(engine)
    observed = []

    def graph(*args, **kwargs):
        guard = current_budget_guard()
        observed.append((guard.lease.run_id, current_capacity_subject().user_id))
        async def use():
            assert guard.headroom(M.INPUT_TOKENS) == (200 if remaining is None else remaining)
            ticket = await reserve(guard, 17)
            guard.settle_call(ticket, sent=True, input_tokens=17, output_tokens=0)
        aio.call_from_thread(use())
        return minimal_agent_result(prompt_tokens=999, completion_tokens=0)

    async def ack(_message):
        account = await ledger.snapshot(rid)
        import time

        assert (await amounts(quota, actor, now=time.time()))[actor][QuotaDimension.LLM_TOKENS] == (
            before + (17 if metered and remaining != 0 else 0)
        )
        assert account.lease is None and account.last_settlement.llm_tokens == (0 if remaining == 0 else 17)
        if remaining:
            assert account.limits.total_tokens == remaining

    monkeypatch.setattr("inqtrix.research.web_research.run_web_graph", graph)
    before = 0
    if remaining is not None:
        first = await worker._aclaim(rid, "default", allow_takeover=False)
        previous = await AccountGuard.start(ledger, rid, first.segment_id, first.attempt)
        await previous.fold()
        await store.amark_waiting(rid, status="waiting_for_input", fence_attempt=first.attempt)
        before = 100 - remaining
        await worker._quota_service.record_subject(QuotaSubject("default", actor), QuotaDimension.LLM_TOKENS, before)
        await store.aresume_run(rid, actor_user_id=actor)
    queue.ack.side_effect = ack
    try:
        job = QueuedJob(message_id="1-0", run_id=rid, tenant_id="default", delivery_count=1)
        claim = await worker._aclaim(rid, "default", allow_takeover=False)
        assert await worker._execute_segment(job, claim, CancelSignal())
        queue.ack.assert_awaited_once_with("1-0")
        final = await store.aget(rid, visible_to=UserContext(principal=principal))
        if remaining == 0:
            assert observed == [] and final["status"] == "failed"
            assert final["error"]["type"] == "quota_exceeded"
        else:
            assert observed == [(rid, actor)]
            assert final["status"] == "completed"
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM runs WHERE run_id=:rid"), {"rid": rid})


@pytest.mark.asyncio
async def test_child_budget_inherits_the_root_and_returns_spend_before_parent_wake(shared):
    from inqtrix.harness import BUDGET_TRANSITIONS

    store, engine, root, owner, _, quota = shared
    store.budget_transitions = BUDGET_TRANSITIONS
    ledger = ledger_for(engine, subject=QuotaSubject("default", owner))
    rid = root.run_id
    await ledger.open_root(rid, "tief", BudgetLimits(
        limits={M.MODEL_CALLS: 100, M.CHILDREN: 6}, total_tokens=200, children_parallel=1,
    ))
    parent = await start(ledger, root)
    fields = dict(
        question="Task", stack_name="default", mode="agent_kernel", kind="agent_child", work=None,
        parent_run_id=rid, expected_parent_attempt=root.attempt, root_run_id="wrong-root",
        created_by_user_id=owner, created_by_tenant_id="default", request_payload={"question": "Task"},
        workflow_contract=CONTRACTS["agent_kernel"], child_batch_size=2,
    )
    try:
        job = await store.asubmit(**fields, origin_key="batch:0")
        child = job["run_id"]
        assert (await store.asubmit(**fields, origin_key="batch:0"))["run_id"] == child
        with pytest.raises(BudgetExhausted) as exc:
            await store.asubmit(**fields, origin_key="batch:1")
        assert exc.value.meter is M.CHILDREN_PARALLEL
        account = await ledger.snapshot(child)
        assert account.parent_run_id == rid and account.root_run_id == rid
        assert account.depth == 1 and account.limits.total_tokens == 45
        assert account.limits.limits[M.MODEL_CALLS] == 22
        assert (await ledger.snapshot(rid)).children_started == 1
        async with engine.connect() as db:
            assert await db.scalar(text("SELECT count(*) FROM runs WHERE parent_run_id=:r"), {"r": rid}) == 1

        await parent.fold()
        assert await store.amark_waiting(rid, status="waiting_for_children", fence_attempt=root.attempt)
        claim = await store.aclaim_for_execution(child, "default", allow_takeover=False, workflow_contracts=CONTRACTS)
        guard = await start(ledger, claim)
        guard.settle_call(await reserve(guard, 10), sent=True, input_tokens=10, output_tokens=0)
        await guard.fold()
        assert await store.acomplete(child, {"answer": "done"}, fence_attempt=claim.attempt)
        assert (await ledger.snapshot(child)).folded
        latest = await ledger.snapshot(rid)
        async with engine.connect() as db:
            snapshot = await db.scalar(text("SELECT snapshot FROM runs WHERE run_id=:r"), {"r": rid})
            assert snapshot["budget"]["meters"]["input_tokens"]["committed"] == 10
            assert snapshot["budget"]["children"] == {"started": 1, "active": 0}
        assert latest.committed[M.INPUT_TOKENS] == 10 and latest.children_active == 0
        assert not latest.children_carved and latest.carved_tokens == 0
        assert latest.last_settlement.llm_tokens == 0
        assert (await amounts(quota, owner))[owner][QuotaDimension.LLM_TOKENS] == 10
        resumed = await store.aclaim_for_execution(rid, "default", allow_takeover=False, workflow_contracts=CONTRACTS)
        assert (await start(ledger, resumed)).headroom(M.INPUT_TOKENS) == 190
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM runs WHERE parent_run_id=:r"), {"r": rid})


@pytest.mark.asyncio
async def test_overlapping_human_waits_shift_only_the_root_clock_once(shared, monkeypatch):
    import time
    from types import SimpleNamespace

    from inqtrix.auth.principal import Principal, UserContext
    from inqtrix.harness import BUDGET_TRANSITIONS
    from inqtrix.runs import postgres_store

    store, engine, root, owner, _, _ = shared
    store.budget_transitions = BUDGET_TRANSITIONS
    ledger = ledger_for(engine)
    rid = root.run_id
    now = int(time.time())
    start_at = now
    monkeypatch.setattr(postgres_store, "time", SimpleNamespace(time=lambda: now, monotonic=time.monotonic))
    await ledger.open_root(rid, "tief", BudgetLimits(
        limits={M.MODEL_CALLS: 100}, exploration_seconds=500, hard_wall_seconds=600,
    ))

    async def begin(claim):
        return await AccountGuard.start(ledger, claim.run_id, claim.segment_id, claim.attempt, clock=lambda: now)

    parent = await begin(root)
    try:
        children = []
        for i in range(3):
            job = await store.asubmit(
                question="Task", stack_name="default", mode="agent_kernel", kind="agent_child", work=None,
                parent_run_id=rid, expected_parent_attempt=root.attempt, root_run_id=rid,
                created_by_user_id=owner, created_by_tenant_id="default", request_payload={"question": "Task"},
                workflow_contract=CONTRACTS["agent_kernel"], child_batch_size=3, origin_key=f"batch:{i}",
            )
            children.append(job["run_id"])
        await parent.fold()
        assert await store.amark_waiting(rid, status="waiting_for_children", fence_attempt=root.attempt)
        now += 10
        claims = [await store.aclaim_for_execution(
            child, "default", allow_takeover=False, workflow_contracts=CONTRACTS,
        ) for child in children]
        first, second, worker = [await begin(claim) for claim in claims]
        assert worker.finalize_at() == start_at + 500
        ticket = await reserve(worker, 1)
        now += 10
        assert await store.amark_waiting(children[0], status="waiting_for_input", fence_attempt=claims[0].attempt)
        await first.fold()
        now += 20
        assert await store.amark_waiting(children[1], status="waiting_for_approval", fence_attempt=claims[1].attempt)
        await second.fold()
        now += 30
        await store.aresume_run(children[0], actor_user_id=owner)
        partial = await ledger.snapshot(rid)
        assert partial.human_waits_open == 1 and partial.deadline_at == start_at + 500
        # The second wait is still open when the worker reaches the original deadline.
        worker.settle_call(ticket, sent=True, input_tokens=1, output_tokens=0)
        now = start_at + 610
        during = await reserve(worker, 1)
        assert worker.finalize_at() == start_at + 1090
        worker.settle_call(during, sent=True, input_tokens=1, output_tokens=0)
        now += 30
        caller = UserContext(Principal(
            user_id=owner, kind="oidc_session", tenant_id="default", role="member", scopes=frozenset(),
        ))
        await store.acancel(children[1], visible_to=caller)
        tree = await ledger.snapshot(rid)
        assert tree.human_waits_open == 0 and tree.human_wait_since is None
        assert tree.deadline_at == start_at + 1120 and tree.hard_deadline_at == start_at + 1220
        assert (await ledger.snapshot(children[2])).deadline_at is None
        assert worker.finalize_at() == start_at + 1090
        now = start_at + 1200
        last = await reserve(worker, 1)
        assert worker.finalize_at() == start_at + 1120
        worker.settle_call(last, sent=True, input_tokens=1, output_tokens=0)
        await worker.fold()
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM runs WHERE parent_run_id=:r"), {"r": rid})


@pytest.mark.asyncio
async def test_time_extension_and_resume_commit_together(shared):
    from inqtrix.harness import BUDGET_TRANSITIONS

    store, engine, root, owner, _, _ = shared
    store.budget_transitions = BUDGET_TRANSITIONS
    ledger = ledger_for(engine)
    rid = root.run_id
    await ledger.open_root(rid, "standard", BudgetLimits(limits={M.WALL_SECONDS: 7200}, hard_wall_seconds=10800))
    guard = await start(ledger, root)
    await store.amark_waiting(rid, status="waiting_for_input", fence_attempt=root.attempt)
    await guard.fold()
    paused = await ledger.snapshot(rid)

    async def reject(session):
        raise ValueError("Decision failed.")

    with pytest.raises(ValueError, match="Decision failed"):
        await store.aresume_run(rid, actor_user_id=owner, control_write=reject, budget_extension=(M.WALL_SECONDS, 10800))
    assert await ledger.snapshot(rid) == paused
    await store.aresume_run(rid, actor_user_id=owner, budget_extension=(M.WALL_SECONDS, 10800))
    resumed = await ledger.snapshot(rid)
    assert resumed.human_waits_open == 0
    assert resumed.limits.limits[M.WALL_SECONDS] == 10800
    assert resumed.hard_deadline_at >= 10850
    claim = await store.aclaim_for_execution(rid, "default", allow_takeover=False, workflow_contracts=CONTRACTS)
    assert (await start(ledger, claim)).finalize_at() == resumed.hard_deadline_at - 30


@pytest.mark.asyncio
async def test_stop_during_park_preserves_the_measured_charge_of_the_worker(shared):
    import time
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from inqtrix.auth.principal import Principal, UserContext
    from inqtrix.harness import BUDGET_TRANSITIONS
    from inqtrix.harness.contracts.budget import current_budget_guard
    from inqtrix.harness.contracts.segments import CancelSignal
    from inqtrix.services.execution_context import segment_binding
    from inqtrix.services.quota_service import QuotaService
    from inqtrix.services.run_service import execute_run_request
    from inqtrix.settings import QuotaSettings, Settings
    from inqtrix.worker.loop import FencedRunHandle
    from tests._workflows import workflow_of

    store, engine, claim, actor, _, quota = shared
    store.budget_transitions = BUDGET_TRANSITIONS
    ledger = ledger_for(engine)
    rid = claim.run_id
    await ledger.open_root(rid, "standard", BudgetLimits(total_tokens=200))
    handle = FencedRunHandle(store, rid, CancelSignal(), claim.attempt, segment_id=claim.segment_id)
    principal = Principal(user_id=actor, tenant_id="default", kind="oidc_session")

    class Asking:
        async def run(self, request, *, runtime, context):
            guard = current_budget_guard()
            ticket = await reserve(guard, 17)
            guard.settle_call(ticket, sent=True, input_tokens=17, output_tokens=0)
            await store.acancel(rid, visible_to=UserContext(principal=principal))
            await context.park("waiting_for_input")
            raise AssertionError("A cancelled run cannot wait for an answer.")

    await execute_run_request(
        handle, workflow=workflow_of(Asking(), "agent_kernel"),
        run_request=SimpleNamespace(mode="agent_kernel", question="Question"),
        resolved=SimpleNamespace(providers=None, strategies=None, agent_settings=SimpleNamespace(reasoning_timeout=30)),
        runtime=SimpleNamespace(settings=Settings()), principal=principal,
        quota_service=QuotaService(store=quota, settings=QuotaSettings(enabled=True)),
        budget_store=store, segment=segment_binding(handle, AsyncMock()),
    )
    final = await ledger.snapshot(rid)
    summary = await store.aget(rid, visible_to=UserContext(principal=principal))
    assert summary["status"] == "cancelled", summary.get("error")
    charged = (await amounts(quota, actor, now=time.time()))[actor][QuotaDimension.LLM_TOKENS]
    assert (handle.terminal_landed, final.folded, final.unknown_leases, final.last_settlement.llm_tokens, charged) == (
        True, True, 0, 17, 17,
    )
