"""The provider boundary admits a physical request before any bytes go on the wire."""

import contextvars
import json

import httpx
import pytest

from inqtrix import aio
from inqtrix.harness import AccountGuard, InMemoryBudgetLedger
from inqtrix.harness.contracts.budget import (
    BudgetContextMissing, BudgetLimits, BudgetMeter as M, BudgetPurpose as P, bind_budget_guard, bind_budget_purpose,
)
from inqtrix.harness.contracts.errors import BudgetExhausted
from inqtrix.observability.context import bind_purpose
from inqtrix.providers import base
from inqtrix.providers.anthropic import AnthropicLLM
from inqtrix.providers.attempts import count_attempts
from inqtrix.search_result import SEARCH_TOOL_MICROS
from inqtrix.usage.models import attempt_price_micros
from tests.providers.test_async_transport import Gateway, _completion, _error, _foundry, _message, _openai, _search_answer


def account(limits):
    async def open_account():
        ledger = InMemoryBudgetLedger()
        await ledger.open_root("r", "standard", limits)
        return await AccountGuard.start(ledger, "r", "s", 1, price_fn=attempt_price_micros)

    return aio.call_from_thread(open_account())


def test_a_lost_context_prevents_transport():
    transport = Gateway(_completion())
    llm = _openai(transport)
    with bind_budget_guard(account(BudgetLimits()), subject=None):
        with pytest.raises(BudgetContextMissing):
            contextvars.Context().run(llm.complete, "question")
    assert transport.requests == []


def test_a_thinking_attempt_must_fit_the_budget_actually_sent():
    transport = Gateway(_message())
    llm = AnthropicLLM(api_key="test-key", default_model="claude-sonnet-4-6", thinking={"type": "adaptive"})
    llm._client_kwargs["transport"] = httpx.MockTransport(transport)
    with bind_purpose("agent_kernel"):
        with bind_budget_guard(account(BudgetLimits(limits={M.OUTPUT_TOKENS: 16383})), subject=None):
            with pytest.raises(BudgetExhausted) as exc:
                llm.complete_with_metadata("question", max_output_tokens=1000)
        assert exc.value.meter is M.OUTPUT_TOKENS and transport.requests == []
        guard = account(BudgetLimits(limits={M.OUTPUT_TOKENS: 16384}))
        with bind_budget_guard(guard, subject=None):
            llm.complete_with_metadata("question", max_output_tokens=1000)
    assert json.loads(transport.requests[0].content)["max_tokens"] == 16384
    result = aio.call_from_thread(guard.fold())
    assert result.known[M.OUTPUT_TOKENS] == 2 and result.known[M.MODEL_CALLS] == 1


def test_a_filtered_search_counts_tools_and_usage_even_without_an_answer():
    result = _search_answer().json()
    result.update(status="incomplete", incomplete_details={"reason": "content_filter"}, output=[
        {"type": "web_search_call", "id": "a", "status": "completed"},
        {"type": "web_search_call", "id": "b", "status": "completed"},
    ])
    transport = Gateway(httpx.Response(200, json=result))
    search = _foundry(transport)
    guard = account(BudgetLimits(limits={M.SEARCHES: 1}))
    with bind_budget_guard(guard, subject=None):
        reply = search.search("question")
        assert not reply.answer and reply.notices[0].code == "content_filter"
        with pytest.raises(BudgetExhausted) as exc:
            search.search("other")
    assert exc.value.meter is M.SEARCHES and len(transport.requests) == 1
    settled = aio.call_from_thread(guard.fold())
    assert settled.known == {
        M.INPUT_TOKENS: 3, M.OUTPUT_TOKENS: 2, M.SEARCHES: 1,
        M.COST_MICROS: 2 * SEARCH_TOOL_MICROS["bing_grounding"],
    }


def test_an_unknown_model_price_prevents_the_request_only_with_a_cost_limit():
    transport = Gateway(_completion())
    llm = _openai(transport)
    guard = account(BudgetLimits(limits={M.COST_MICROS: 500000}))
    with bind_budget_guard(guard, subject=None), bind_purpose("answer"):
        with pytest.raises(BudgetExhausted) as exc:
            llm.complete("question", model="not-listed")
        assert exc.value.meter is M.COST_MICROS and exc.value.detail_code == "price_unknown"
        assert not transport.requests
    with bind_budget_guard(account(BudgetLimits()), subject=None), bind_purpose("answer"):
        assert llm.complete("question", model="not-listed") == "ok"
    assert len(transport.requests) == 1


def test_an_unbounded_priced_search_cannot_start_under_a_money_limit():
    transport = Gateway(_search_answer())
    with bind_budget_guard(account(BudgetLimits(limits={M.COST_MICROS: 100000})), subject=None):
        with pytest.raises(BudgetExhausted) as exc:
            _foundry(transport).search("question")
    assert exc.value.detail_code == "price_unknown"
    assert not transport.requests


def test_retry_charges_each_attempt_and_protects_the_answer_slot(monkeypatch):
    monkeypatch.setattr(base, "_retry_delay_seconds", lambda *_a, **_kw: 0.0)
    transport = Gateway(_error(429), _error(503), _completion())
    llm = _openai(transport)
    guard = account(BudgetLimits(limits={M.MODEL_CALLS: 2}, reserve={M.MODEL_CALLS: 1}))
    with bind_budget_guard(guard, subject=None), count_attempts() as attempts:
        with bind_purpose("plan"), pytest.raises(BudgetExhausted) as exc:
            llm.complete("question")
        assert exc.value.soft and attempts.value == len(transport.requests) == 2
        with bind_budget_purpose(P.ANSWER):
            assert llm.complete("finish") == "ok"
    result = aio.call_from_thread(guard.fold())
    assert attempts.value == len(transport.requests) == 3
    assert result.known[M.MODEL_CALLS] == result.unknown_charge[M.MODEL_CALLS] == 1
    assert result.llm_tokens == 5


@pytest.mark.parametrize(("limited", "effort", "expected"), [
    (True, "none", 7020), (True, "medium", 16384), (True, "", 16384), (False, "medium", None),
])
def test_a_limited_model_route_sends_and_reserves_one_output_ceiling(limited, effort, expected):
    from inqtrix.harness.contracts.model import ModelRequest
    from inqtrix.providers.gateway import ModelGateway
    from inqtrix.settings import AgentPlatformSettings, ModelSettings
    from tests.providers.test_openai_responses import _FakeClient, _azure, _text_response

    client = _FakeClient(responses=[_text_response("ok")])
    llm = _azure(client)
    guard = account(BudgetLimits(total_tokens=40000 if limited else None))
    gateway = ModelGateway(llm, models=ModelSettings(reasoning_model="gpt-6.1-terra"),
                           platform=AgentPlatformSettings(), timeout_seconds=30, requested_model="gpt-6.1-terra")
    with bind_budget_guard(guard, subject=None), bind_purpose("agent_kernel"), count_attempts() as seen:
        route = gateway.route("agent_kernel", effort=effort)
        assert route.max_output_tokens == (7020 if limited else None)
        aio.call_from_thread(gateway.invoke(ModelRequest(route=route, messages=[{"role": "user", "content": "Hi"}])))
    sent = client.responses_calls[0]["max_output_tokens"]
    assert seen.max_output_tokens == sent == (expected or llm._default_max_tokens)
    assert aio.call_from_thread(guard.fold()).known[M.MODEL_CALLS] == 1


def test_a_missing_purpose_warns_once_and_only_uses_exploration_capacity(caplog):
    guard = account(BudgetLimits(limits={M.MODEL_CALLS: 3}, reserve={M.MODEL_CALLS: 1}))
    transport = Gateway(_completion(), _completion())
    llm = _openai(transport)
    with bind_budget_guard(guard, subject=None):
        for _ in range(2):
            assert llm.complete("question") == "ok"
        with pytest.raises(BudgetExhausted) as exc:
            llm.complete("third")
    assert exc.value.soft
    assert sum("unattributed" in entry.getMessage() for entry in caplog.records) == 1


def test_unknown_measurements_are_held_but_do_not_inflate_reported_usage(monkeypatch):
    monkeypatch.setattr(base, "_retry_delay_seconds", lambda *_a, **_kw: 0.0)
    guard = account(BudgetLimits())
    with bind_budget_guard(guard, subject=None), bind_purpose("answer"):
        _openai(Gateway(_error(503), _completion())).complete("question", max_output_tokens=50)
    snapshot = aio.call_from_thread(guard.fold_snapshot())
    assert snapshot.unknown_calls == 1
    assert snapshot.committed[M.OUTPUT_TOKENS] == 52
    assert snapshot.measured_usage == {"prompt_tokens": 3, "completion_tokens": 2}


@pytest.mark.parametrize("structured", [False, True])
def test_reported_ceiling_matches_the_reasoning_request(structured):
    from tests.providers.test_openai_responses import _FakeClient, _azure, _text_response

    client = _FakeClient(responses=[_text_response('{"answer":"ok"}')])
    llm = _azure(client)
    guard = account(BudgetLimits(total_tokens=40000))
    with bind_budget_guard(guard, subject=None), bind_purpose("classify"):
        if structured:
            result = llm.complete_structured(
                "Hi", schema={"type": "object", "properties": {"answer": {"type": "string"}}},
                schema_name="verdict", max_output_tokens=370, reasoning_effort="medium",
            )
        else:
            result = llm.complete_with_metadata("Hi", max_output_tokens=370, reasoning_effort="medium")
    assert result.request_max_tokens == client.responses_calls[0]["max_output_tokens"] == 16384


@pytest.mark.asyncio
async def test_a_tree_deadline_bounds_the_in_flight_provider_without_repeating_the_request():
    import asyncio
    import time

    from inqtrix.exceptions import AgentTimeout
    from inqtrix.providers.attempts import AttemptInfo, provider_attempt

    now = 0.0
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("tree", "standard", BudgetLimits(hard_wall_seconds=1))
    guard = await AccountGuard.start(ledger, "tree", "s", 1, clock=lambda: now)
    now = 0.99
    info = AttemptInfo("answer", "local", "m", "chat", 1, 1, 5)
    with bind_budget_guard(guard, subject=None), pytest.raises(AgentTimeout, match="Agent time limit"):
        async with provider_attempt(info, label="chat", deadline=time.monotonic() + 10) as attempt:
            await attempt.wait(asyncio.sleep(0.2))
    result = await guard.fold()
    assert result.unknown_charge[M.MODEL_CALLS] == 1 and not result.known


@pytest.mark.parametrize("purpose", [P.SEARCH, P.EMBEDDING, P.RERANK])
def test_an_unrouted_model_call_in_a_support_operation_spends_model_capacity(purpose):
    guard = account(BudgetLimits(limits={M.MODEL_CALLS: 1}))
    transport = Gateway(_completion(), _completion())
    llm = _openai(transport)
    with bind_budget_guard(guard, subject=None), bind_budget_purpose(purpose):
        assert llm.complete("first") == "ok"
        with pytest.raises(BudgetExhausted) as exc:
            llm.complete("second")
        assert exc.value.meter is M.MODEL_CALLS
    assert aio.call_from_thread(guard.fold()).known[M.MODEL_CALLS] == 1


def test_optional_memory_inside_the_answer_phase_cannot_use_the_final_slot():
    guard = account(BudgetLimits(limits={M.MODEL_CALLS: 1}, reserve={M.MODEL_CALLS: 1}))
    transport = Gateway(_completion())
    llm = _openai(transport)
    with bind_budget_guard(guard, subject=None), bind_budget_purpose(P.ANSWER):
        with bind_purpose("agent_memory_reflection"), pytest.raises(BudgetExhausted) as exc:
            llm.complete("optional reflection")
        assert exc.value.soft and not transport.requests
        with bind_purpose("agent_kernel"):
            assert llm.complete("finish") == "ok"
    assert aio.call_from_thread(guard.fold()).known[M.MODEL_CALLS] == 1
