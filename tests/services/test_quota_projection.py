"""A monthly charge belongs to the actor that started the segment."""

from functools import partial
from uuid import uuid4

import pytest

from inqtrix.harness.budget import AccountGuard, InMemoryBudgetLedger
from inqtrix.harness.contracts.budget import BudgetLimits, BudgetPurpose as P, SettlementStatus
from inqtrix.quota.memory import MemoryQuotaStore
from inqtrix.quota.models import QuotaAdjustmentConflict, QuotaDimension as Q, QuotaSubject


async def spend(guard, purpose, tokens):
    item = await guard.reserve_call(
        purpose=purpose, provider="local", model="model", est_input_tokens=tokens, max_output_tokens=0,
    )
    guard.settle_call(item, sent=True, input_tokens=tokens, output_tokens=0)


async def usage(store, actors, now):
    return await store.read_usage(
        tenant_id="default", subject_user_ids=[actor.user_id for actor in actors],
        dimensions=[Q.LLM_TOKENS, Q.EMBEDDING_TOKENS], now=now,
    )


@pytest.mark.asyncio
async def test_actor_switch_and_month_rollover_do_not_transfer_the_previous_charge():
    ledger, quota = InMemoryBudgetLedger(), MemoryQuotaStore()
    await ledger.open_root("r", "standard", BudgetLimits(total_tokens=200))
    a, b = [QuotaSubject("default", uuid4()) for _ in range(2)]
    now = 0
    for attempt, actor, tokens in ((1, a, 17), (2, b, 13), (3, a, 5)):
        bound = ledger.for_segment(partial(quota.charge_segment, actor))
        guard = await AccountGuard.start(bound, "r", f"s{attempt}", attempt, clock=lambda: now)
        await spend(guard, P.ANSWER, tokens)
        await spend(guard, P.EMBEDDING, 3)
        receipt = await guard.fold()
        now = 32 * 86400
        assert await guard.fold() == receipt
    first = await usage(quota, (a, b), 0)
    second = await usage(quota, (a, b), now)
    assert first[a.user_id] == {Q.LLM_TOKENS: 17, Q.EMBEDDING_TOKENS: 3}
    assert first[b.user_id] == {Q.LLM_TOKENS: 0, Q.EMBEDDING_TOKENS: 0}
    assert second[a.user_id] == {Q.LLM_TOKENS: 5, Q.EMBEDDING_TOKENS: 3}
    assert second[b.user_id] == {Q.LLM_TOKENS: 13, Q.EMBEDDING_TOKENS: 3}


@pytest.mark.asyncio
async def test_conflict_on_the_second_dimension_leaves_the_first_and_the_account_unchanged():
    ledger, quota = InMemoryBudgetLedger(), MemoryQuotaStore()
    actor = QuotaSubject("default", uuid4())
    await ledger.open_root("r", "standard", BudgetLimits(total_tokens=100))
    bound = ledger.for_segment(partial(quota.charge_segment, actor))
    guard = await AccountGuard.start(bound, "r", "s", 1, clock=lambda: 0)
    await spend(guard, P.ANSWER, 11)
    await spend(guard, P.EMBEDDING, 7)
    await quota.add_usage_once(adjustment_id="run:r:s:1:embedding", tenant_id="default",
                               subject_user_id=actor.user_id, dimension=Q.EMBEDDING_TOKENS, period_start=0, amount=9)
    with pytest.raises(QuotaAdjustmentConflict):
        await guard.fold()
    assert (await usage(quota, (actor,), 0))[actor.user_id] == {Q.LLM_TOKENS: 0, Q.EMBEDDING_TOKENS: 9}
    assert (await ledger.snapshot("r")).lease == guard.lease
    await AccountGuard.start(bound, "r", "s", 2)
    assert (await ledger.snapshot("r")).last_settlement.status == SettlementStatus.CHARGED_UNKNOWN
    assert (await usage(quota, (actor,), 0))[actor.user_id][Q.LLM_TOKENS] == 0


@pytest.mark.asyncio
async def test_resume_caps_the_remainder_without_subtracting_previous_work_twice():
    from inqtrix.harness.contracts.budget import BudgetMeter as M

    ledger = InMemoryBudgetLedger()
    await ledger.open_root("r", "standard", BudgetLimits(total_tokens=100, run_token_ceiling=100))
    initial = await AccountGuard.start(ledger, "r", "first", 1)
    await spend(initial, P.ANSWER, 20)
    await initial.fold()
    resumed = await AccountGuard.start(ledger, "r", "second", 2, remaining_tokens=30)
    assert resumed.headroom(M.INPUT_TOKENS) == 30
    await spend(resumed, P.ANSWER, 10)
    await resumed.fold()
    last = await AccountGuard.start(ledger, "r", "third", 3, remaining_tokens=90)
    assert resumed.view().run_token_ceiling == last.view().run_token_ceiling == 100
    assert last.headroom(M.OUTPUT_TOKENS) == 20


def test_parked_roots_recheck_the_balance_after_eight_concurrent_runs(tmp_path, monkeypatch):
    from threading import Barrier, Event

    pytest.importorskip("langchain")
    from tests.agents.test_kernel_walking_skeleton import ScriptedToolLLM, _two_read_calls_turn, wait_status
    from tests.contract._app import metered_llm, minimal_agent_result, record_model_attempt
    from tests.test_quota_enforcement import SUB_HEADER, USER_A, QuotaSettings, _user_id, make_quota_client, used

    monkeypatch.setenv("INQTRIX_AGENT_ALLOW_VOLATILE", "true")
    from tests._catalog import set_tool_allowance
    set_tool_allowance(monkeypatch, 1)
    model = ScriptedToolLLM([_two_read_calls_turn() for _ in range(8)])
    total = 1000000
    client, container = make_quota_client(
        tmp_path, QuotaSettings(enabled=True, llm_tokens_default=total), llm=metered_llm(model),
    )
    client.headers[SUB_HEADER] = USER_A
    started, release = Barrier(9, timeout=15), Event()

    def research(*args, **kwargs):
        started.wait()
        assert release.wait(15)
        record_model_attempt()
        return minimal_agent_result()

    def submit(mode):
        response = client.post("/v1/runs", json={"question": "Prüfe den Auftrag.", "mode": mode})
        assert response.status_code == 202, response.text
        return response.json()["run_id"]

    monkeypatch.setattr("inqtrix.research.web_research.run_web_graph", research)
    with client:
        parked = [submit("agent_kernel") for _ in range(8)]
        for rid in parked:
            wait_status(client, rid, {"waiting_for_input"})
        try:
            active = [submit("research") for _ in range(8)]
            started.wait()
            for rid in active:
                assert client.get(f"/v1/runs/{rid}").json()["status"] == "running"
            before = used(container, USER_A, Q.LLM_TOKENS)
        finally:
            release.set()
        for rid in active:
            wait_status(client, rid, {"completed"})
        assert used(container, USER_A, Q.LLM_TOKENS) == before + 8 * 18
        client.portal.call(container.quota_service.record_subject, QuotaSubject("default", _user_id(USER_A)),
                           Q.LLM_TOKENS, total - before - 8 * 18)
        for rid in parked:
            path = f"/v1/runs/{rid}/clarifications"
            question, = client.get(path).json()["data"]
            assert client.post(f"{path}/{question['clarification_id']}", json={"option_id": "extend"}).status_code == 200
            assert wait_status(client, rid, {"failed"})["error"]["type"] == "quota_exceeded"
        assert len(model.chat_calls) == 8
