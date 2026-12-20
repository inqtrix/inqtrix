"""The end of exploration preserves a model turn for the answer."""

import pytest

pytest.importorskip("langchain")

from langchain.agents.middleware.types import ModelResponse
from langchain_core.messages import AIMessage

from inqtrix.agents.presets import TIER_PRESETS
from inqtrix.harness.budget import AccountGuard, InMemoryBudgetLedger
from inqtrix.harness.contracts.budget import (
    BudgetLimits, BudgetMeter, BudgetPurpose, bind_budget_guard, bind_budget_purpose, current_budget_purpose,
)
from inqtrix.harness.contracts.errors import BudgetExhausted
from inqtrix.harness.runtime.compaction import InqtrixCompactionMiddleware
from inqtrix.harness.runtime.middleware.tool_budget import KernelToolBudgetMiddleware
from tests.agents.test_kernel_walking_skeleton import (
    ScriptedToolLLM, _answer_turn, _ask_turn, make_kernel_client, run_events, wait_status,
)
from tests.contract._app import metered_llm
from tests.harness.runtime.test_compaction import _World, _messages, _request, _serve, _summary_turn


def _model_budget(monkeypatch, *, base, ceiling, reserve):
    preset = TIER_PRESETS["standard"]
    budget = preset.limits
    calls = BudgetMeter.MODEL_CALLS
    limits = BudgetLimits.model_validate({
        **dict(budget), "limits": {**budget.limits, calls: base},
        "ceilings": {**budget.ceilings, calls: ceiling}, "reserve": {calls: reserve},
    })
    monkeypatch.setitem(TIER_PRESETS, preset.tier, preset.model_copy(update={"limits": limits}))


def test_a_resumed_conversation_uses_its_last_model_turn_for_an_answer(monkeypatch):
    _model_budget(monkeypatch, base=2, ceiling=120, reserve=1)
    choices = []

    class Model(ScriptedToolLLM):
        def chat(self, messages, **kwargs):
            choices.append((current_budget_purpose(), kwargs.get("tool_choice")))
            return super().chat(messages, **kwargs)

    model = Model([_ask_turn(), _answer_turn()])
    with make_kernel_client(metered_llm(model)) as client:
        created = client.post("/v1/runs", json={"question": "Fasse das Ergebnis zusammen.", "mode": "agent_kernel"})
        assert created.status_code == 202
        rid = created.json()["run_id"]
        wait_status(client, rid, {"waiting_for_input"})
        question, = client.get(f"/v1/runs/{rid}/clarifications").json()["data"]
        result = client.post(f"/v1/runs/{rid}/clarifications/{question['clarification_id']}", json={"answer": "Kompakt."})
        assert result.status_code == 200
        final = wait_status(client, rid, {"completed", "failed"})
        assert final["status"] == "completed", final.get("error")
        answer = client.get(f"/v1/runs/{rid}/result").json()
        assert answer["answer"] == _answer_turn().text
        account = client.container.run_store.budget_accounts[rid]
        events = run_events(client, rid)
        updates = [e["data"] for e in events if e["type"] == "inqtrix.budget.updated"]
        assert updates and updates[0]["meters"]["model_calls"]["committed"] == 0
        assert updates[-1]["meters"]["model_calls"]["committed"] == 2
        assert final["snapshot"]["budget"] == updates[-1]
        assert final["snapshot"]["execution"]["limits"]["tool_calls"]["used"] == 1
        assert updates[-1]["meters"]["tool_calls"]["committed"] == 1
    assert account.committed[BudgetMeter.MODEL_CALLS] == 2
    assert len(choices) == 2 and choices[-1] == (BudgetPurpose.ANSWER, "none")
    first, last = model.chat_calls
    assert first["tools"] and last["tools"] == first["tools"]
    assert "Kompakt." in str(last["messages"])
    assert "without calling tools" in last["messages"][-1]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("purpose", "soft"), [("agent_kernel", False), ("agent_deep_review", True)])
async def test_hard_refusals_and_role_calls_never_switch_to_an_answer(purpose, soft):
    world = _World("role", [])
    _serve(world.deps, world.provider, purpose=purpose)
    request = _request(world, _messages("role"))
    refusal = BudgetExhausted(BudgetMeter.MODEL_CALLS, 2, 3, soft=soft)

    async def refuse(projected):
        assert projected is request
        raise refusal

    with pytest.raises(BudgetExhausted) as exc:
        await KernelToolBudgetMiddleware().awrap_model_call(request, refuse)
    assert exc.value is refusal


@pytest.mark.asyncio
async def test_an_answer_cannot_dispatch_tools_even_if_the_provider_ignores_tool_choice():
    request = _request(_World("answer", []), _messages("answer"))
    refusal = BudgetExhausted(BudgetMeter.MODEL_CALLS, 2, 3, soft=True)
    seen = []

    async def answer(projected):
        seen.append(projected)
        if projected is request:
            raise refusal
        return ModelResponse(result=[AIMessage(content="", tool_calls=[
            {"id": "extra", "name": "search", "args": {"q": "x"}},
        ])])

    previous = current_budget_purpose()
    with pytest.raises(BudgetExhausted) as exc:
        await KernelToolBudgetMiddleware().awrap_model_call(request, answer)
    assert exc.value is refusal and current_budget_purpose() == previous
    assert len(seen) == 2 and seen[1].messages[:-1] == request.state["messages"]


@pytest.mark.asyncio
@pytest.mark.parametrize("remaining", [1, 2])
async def test_compaction_leaves_the_last_call_for_the_answer(remaining):
    world = _World("long", [_summary_turn("Summary.")])
    request = _request(world, _messages("long"))
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("long", "standard", BudgetLimits(limits={BudgetMeter.MODEL_CALLS: remaining}))
    guard = await AccountGuard.start(ledger, "long", "s", 1)
    sent = []

    async def answer(projected):
        sent.append(projected.messages)
        return ModelResponse(result=[AIMessage(content="Answer.")])

    with bind_budget_guard(guard, subject=None), bind_budget_purpose(BudgetPurpose.ANSWER):
        await InqtrixCompactionMiddleware(keep_messages=1).awrap_model_call(request, answer)
    assert len(sent) == 1
    assert len(world.provider.calls) == len(world.archives) == remaining - 1


def test_a_summary_retry_cannot_spend_the_reserved_answer(monkeypatch):
    from inqtrix.harness.runtime.model_bridge import build_tool_chat_model
    from inqtrix.providers import base
    from tests._process_loop import run_on_configured_loop
    from tests.providers.test_async_transport import Gateway, _completion, _error, _openai

    monkeypatch.setattr(base, "_retry_delay_seconds", lambda *_a, **_kw: 0.0)
    transport = Gateway(_error(503), _completion("Answer."))
    model = _openai(transport)
    world = _World("retry", [])
    world.model = build_tool_chat_model(model.achat)
    request = _request(world, _messages("retry"))

    async def finish():
        ledger = InMemoryBudgetLedger()
        await ledger.open_root("retry", "standard", BudgetLimits(limits={BudgetMeter.MODEL_CALLS: 2}))
        guard = await AccountGuard.start(ledger, "retry", "s", 1)

        async def answer(projected):
            reply = await model.acomplete("Finish.")
            return ModelResponse(result=[AIMessage(content=reply)])

        with bind_budget_guard(guard, subject=None), bind_budget_purpose(BudgetPurpose.ANSWER):
            response = await InqtrixCompactionMiddleware(keep_messages=1).awrap_model_call(request, answer)
        assert response.result[-1].content == "Answer."
        return await guard.fold()

    result = run_on_configured_loop(finish())
    assert len(transport.requests) == 2 and b"Finish." in transport.requests[-1].content
    assert result.known[BudgetMeter.MODEL_CALLS] == result.unknown_charge[BudgetMeter.MODEL_CALLS] == 1


@pytest.mark.parametrize(("choice", "expected"), [
    ("extend", "completed"), ("weiter", "completed"), ("partial", "completed"), ("cancel", "cancelled"),
])
def test_an_active_time_decision_resumes_only_the_saved_work(monkeypatch, choice, expected):
    from tests.agents.test_kernel_walking_skeleton import _two_read_calls_turn

    now = 0
    start = AccountGuard.start.__func__

    async def with_clock(cls, *args, **kwargs):
        return await start(cls, *args, clock=lambda: now, **kwargs)

    monkeypatch.setattr(AccountGuard, "start", classmethod(with_clock))

    class Model(ScriptedToolLLM):
        def chat(self, messages, **kwargs):
            nonlocal now
            now = 7200
            return super().chat(messages, **kwargs)

    model = Model([_two_read_calls_turn(), _answer_turn()])
    with make_kernel_client(metered_llm(model)) as client:
        rid = client.post("/v1/runs", json={
            "question": "Fasse das Ergebnis zusammen.", "mode": "agent_kernel",
        }).json()["run_id"]
        waiting = wait_status(client, rid, {"waiting_for_input", "failed", "completed"})
        assert waiting["status"] == "waiting_for_input", waiting.get("error")
        path = f"/v1/runs/{rid}/clarifications"
        question, = client.get(path).json()["data"]
        assert "Weitermachen?" in question["question"] and "2 h" in question["question"]
        assert "4 h" in question["options"][0]["label"]
        assert len(model.chat_calls) == 1
        decision = path + "/" + question["clarification_id"]
        assert client.post(decision, json={"answer": "Vielleicht später."}).status_code == 400
        assert client.get(f"/v1/runs/{rid}").json()["status"] == "waiting_for_input"
        selection = {"answer": "Weitermachen"} if choice == "weiter" else {"option_id": choice}
        assert client.post(decision, json=selection).status_code == 200
        final = wait_status(client, rid, {"completed", "failed", "cancelled", "waiting_for_input"})
        assert final["status"] == expected, final.get("error")
        account = client.container.run_store.budget_accounts[rid]
        if choice in {"extend", "weiter"}:
            assert account.limits.limits[BudgetMeter.WALL_SECONDS] == 14400
            assert len(model.chat_calls) == 2
            assert client.get(f"/v1/runs/{rid}/result").json()["answer"] == _answer_turn().text
        else:
            assert len(model.chat_calls) == 1
            assert account.limits.limits[BudgetMeter.WALL_SECONDS] == 7200
            if choice == "partial":
                assert "Teilstand" in client.get(f"/v1/runs/{rid}/result").json()["answer"]


def test_a_model_without_a_price_is_refused_before_dispatch_with_an_explanation():
    model = ScriptedToolLLM([_answer_turn()])
    with make_kernel_client(metered_llm(model), platform_overrides={
        "INQTRIX_BUDGET_MAX_COST_MICROS_PER_RUN": 200000,
    }) as client:
        rid = client.post("/v1/runs", json={
            "question": "Fasse das Ergebnis zusammen.", "mode": "agent_kernel",
        }).json()["run_id"]
        final = wait_status(client, rid, {"failed", "completed"})
        assert not model.chat_calls
        assert final["status"] == "failed"
        assert final["error"]["type"] == "budget_exhausted"
        assert final["error"]["meter"] == "cost_micros"
        assert final["error"]["code"] == "price_unknown"


def test_the_cost_limit_reaches_each_run_mode_and_warns_about_unknown_prices(caplog):
    from inqtrix.services.provider_budget import root_budget
    from inqtrix.settings import Settings

    with make_kernel_client(ScriptedToolLLM([]), platform_overrides={
        "INQTRIX_BUDGET_MAX_COST_MICROS_PER_RUN": 200000,
    }) as client:
        published = client.get("/v1/capabilities").json()["agent"]["budget"]
        assert published["max_cost_micros_per_run"] == 200000
        assert set(published["unpriced_exclusions"]) == {"search", "embedding", "rerank"}
        assert "no list price" in caplog.text
        settings = client.container.settings
        for mode in ("agent_kernel", "knowledge", "direct_llm", "research"):
            root = root_budget(mode, settings.agent, settings, token_limit=0, run_token_ceiling=0)
            assert root.limits.limits[BudgetMeter.COST_MICROS] == (30_000 if mode == "agent_kernel" else 200_000)
            assert root.limits.ceilings[BudgetMeter.COST_MICROS] == 200_000

    default = Settings()
    assert default.agent_platform.max_cost_micros_per_run == 0


def test_a_lower_operator_time_limit_is_published_and_never_promises_more_time():
    from inqtrix.services.provider_budget import root_budget
    from inqtrix.settings import Settings

    with make_kernel_client(ScriptedToolLLM([]), platform_overrides={
        "INQTRIX_BUDGET_MAX_WALL_SECONDS_PER_RUN": 600,
    }) as client:
        published = client.get("/v1/capabilities").json()["agent"]["budget"]
        assert published["max_wall_seconds_per_run"] == published["initial_wall_seconds"] == 600
        assert published["excludes_human_wait"] is True
    settings = Settings()
    for mode in ("agent_kernel", "knowledge", "direct_llm", "research"):
        limits = root_budget(mode, settings.agent, settings, token_limit=0, run_token_ceiling=0).limits
        assert limits.limits[BudgetMeter.WALL_SECONDS] == 7200
        assert limits.hard_wall_seconds == (14400 if mode == "agent_kernel" else 7200)


@pytest.mark.asyncio
async def test_budget_notice_reaches_only_the_next_model_view_and_never_the_checkpoint():
    from inqtrix.services.provider_budget import SegmentBudgetReport

    ledger = InMemoryBudgetLedger()
    await ledger.open_root("agent", "tief", BudgetLimits(limits={BudgetMeter.MODEL_CALLS: 10}))
    guard = await AccountGuard.start(ledger, "agent", "s1", 1)
    report = SegmentBudgetReport(guard, lambda *_: None)
    report.tools(8, 10)
    request = _request(_World("next", []), _messages("next"))
    original = list(request.messages)
    seen = []

    async def answer(projected):
        seen.append(projected.messages)
        return ModelResponse(result=[AIMessage(content="done")])

    middleware = KernelToolBudgetMiddleware()
    with bind_budget_guard(guard, subject=None, report=report):
        await middleware.awrap_model_call(request, answer)
        await middleware.awrap_model_call(request, answer)
    assert "80%" in seen[0][-1].content
    assert "tool_calls=2" in seen[0][-1].content
    assert seen[0][:-1] == original == seen[1] == request.messages


def test_model_limit_extension_resumes_the_request_without_repeating_the_first_turn(monkeypatch):
    from tests.agents.test_kernel_walking_skeleton import MeteredToolLLM

    _model_budget(monkeypatch, base=1, ceiling=2, reserve=0)
    llm = MeteredToolLLM([_ask_turn(), _answer_turn()])
    with make_kernel_client(llm) as client:
        created = client.post("/v1/runs", json={"question": "Fasse das Ergebnis zusammen.", "mode": "agent_kernel"})
        assert created.status_code == 202
        rid = created.json()["run_id"]
        endpoint = f"/v1/runs/{rid}/clarifications"
        wait_status(client, rid, {"waiting_for_input"})
        question, = client.get(endpoint).json()["data"]
        assert client.post(f"{endpoint}/{question['clarification_id']}", json={"answer": "Kurz."}).status_code == 200
        parked = wait_status(client, rid, {"waiting_for_input", "failed", "completed"})
        assert parked["status"] == "waiting_for_input", parked.get("error")
        decision, = [item for item in client.get(endpoint).json()["data"] if item["status"] == "pending"]
        assert "_limit_model_calls_" in decision["clarification_id"]
        assert len(llm.chat_calls) == 1
        assert client.post(f"{endpoint}/{decision['clarification_id']}", json={"option_id": "extend"}).status_code == 200
        final = wait_status(client, rid, {"completed", "failed", "waiting_for_input"})
        assert final["status"] == "completed", final.get("error")
        assert client.get(f"/v1/runs/{rid}/result").json()["answer"] == _answer_turn().text
        account = client.container.run_store.budget_accounts[rid]
        assert account.committed[BudgetMeter.MODEL_CALLS] == account.limits.limits[BudgetMeter.MODEL_CALLS] == 2
        assert account.limits.limits[BudgetMeter.WALL_SECONDS] == 7200
        assert len(llm.chat_calls) == 2


def test_measured_work_is_settled_when_a_stop_reaches_the_store_as_the_run_parks(monkeypatch):
    from tests.agents.test_kernel_walking_skeleton import MeteredToolLLM

    model = MeteredToolLLM([_ask_turn()])
    with make_kernel_client(model) as client:
        store = client.container.run_store
        wait = store.amark_waiting

        async def stop_then_park(run_id, **kwargs):
            await store.acancel(run_id)
            return await wait(run_id, **kwargs)

        monkeypatch.setattr(store, "amark_waiting", stop_then_park)
        created = client.post("/v1/runs", json={"question": "Auftrag.", "mode": "agent_kernel"})
        assert created.status_code == 202
        rid = created.json()["run_id"]
        result = wait_status(client, rid, {"cancelled", "failed", "waiting_for_input"})
        assert result["status"] == "cancelled", result.get("error")
        assert len(model.chat_calls) == 1
        final = store.budget_accounts[rid]
        events = run_events(client, rid)
        kinds = [entry["type"] for entry in events]
        assert kinds[-1] == "inqtrix.run.cancelled" and kinds.count("inqtrix.run.cancelled") == 1
        assert "inqtrix.run.waiting" not in kinds
        assert events[-1]["data"]["snapshot"]["budget"]["meters"]["input_tokens"]["committed"] == 40
    assert final.folded and final.last_settlement is not None
    assert (final.unknown_leases, final.last_settlement.llm_tokens) == (0, 52)


@pytest.mark.parametrize(("kind", "charge"), [
    ("tokens", 0), ("cost_micros", 1_000_000), ("cost_micros", 1_100_000),
    ("cost_micros", 4_000_000), ("cost_micros", 11_000_000),
])
def test_a_budget_question_preserves_the_answer_and_never_replays_paid_work(monkeypatch, kind, charge):
    from inqtrix.services import run_service
    from tests.agents.test_kernel_walking_skeleton import MeteredToolLLM

    # A priced main route and a deterministic list price avoid a network call.
    overrides = {"tier": "gruendlich", "model": "gpt-5.4"}
    if kind == "cost_micros":
        overrides["budget_checkpoint"] = {"meter": "cost_micros", "value": 2_000_000}
    # The next turn can need more than the first, even before a transport retry.
    charge_for_turn = min(1_100_000, charge)

    def price(usage):
        return charge_for_turn

    monkeypatch.setattr(run_service, "attempt_price_micros", price)
    model = MeteredToolLLM([_ask_turn(), _answer_turn()])
    with make_kernel_client(
        model, max_tokens_per_run=300 if kind == "tokens" else 0,
        platform_overrides={"INQTRIX_BUDGET_MAX_COST_MICROS_PER_RUN": 10_000_000 if kind == "cost_micros" else 0},
    ) as client:
        rid = client.post("/v1/runs", json={
            "question": "Fasse das Ergebnis zusammen.", "mode": "agent_kernel", "agent_overrides": overrides,
        }).json()["run_id"]
        path = f"/v1/runs/{rid}/clarifications"
        wait_status(client, rid, {"waiting_for_input"})
        question, = client.get(path).json()["data"]
        if kind == "tokens":
            # Resume a stored account with a lower initial allowance and an explicit extension.
            accounts = client.container.run_store.budget_accounts
            account = accounts[rid]
            limits = account.limits.model_copy(update={
                "total_tokens": 90, "run_token_ceiling": 90, "token_extension_ceiling": 300,
            })
            accounts[rid] = account.model_copy(update={"limits": limits})
        charge_for_turn = charge
        assert client.post(f"{path}/{question['clarification_id']}", json={"answer": "Kurz."}).status_code == 200
        parked = wait_status(client, rid, {"waiting_for_input", "failed", "completed"})
        if charge == 1_000_000:
            # Both calls together fit exactly. No extra question after producing the answer.
            assert parked["status"] == "completed", parked.get("error")
            assert len(model.chat_calls) == 2
            assert client.get(f"/v1/runs/{rid}/result").json()["answer"] == _answer_turn().text
            assert not any(row["status"] == "pending" for row in client.get(path).json()["data"])
            assert client.container.run_store.budget_accounts[rid].committed[BudgetMeter.COST_MICROS] == 2_000_000
            return
        assert parked["status"] == "waiting_for_input", parked.get("error")
        point, = [item for item in client.get(path).json()["data"] if item["status"] == "pending"]
        assert f"_limit_{kind}_" in point["clarification_id"]
        assert ("2 USD" if kind == "cost_micros" else "90 Token") in point["question"]
        rows = client.get(f"/v1/runs/{rid}/events?format=json").json()["data"]
        event, = [row["data"] for row in rows if row["type"] == "inqtrix.agent.limit.reached"]
        assert event["used"] == (52 if kind == "tokens" else 1_100_000)
        assert len(model.chat_calls) == 1
        decision = f"{path}/{point['clarification_id']}"
        if charge > 10_000_000:
            assert event["extendable"] is False
            assert [option["id"] for option in point["options"]] == ["partial", "cancel"]
            assert "10 USD" in point["question"]
            assert client.post(decision, json={"option_id": "partial"}).status_code == 200
            assert wait_status(client, rid, {"completed", "failed"})["status"] == "completed"
            assert len(model.chat_calls) == 1
            return
        expected = "180 Token" if kind == "tokens" else "5,1 USD" if charge == 4_000_000 else "4 USD"
        assert expected in point["options"][0]["label"]
        assert client.post(decision, json={"answer": "Vielleicht später."}).status_code == 400
        assert client.post(decision, json={"option_id": "extend"}).status_code == 200
        final = wait_status(client, rid, {"completed", "failed", "waiting_for_input"})
        assert final["status"] == "completed", final.get("error")
        assert client.get(f"/v1/runs/{rid}/result").json()["answer"] == _answer_turn().text
        account = client.container.run_store.budget_accounts[rid]
        assert len(model.chat_calls) == account.committed[BudgetMeter.MODEL_CALLS] == 2
        if kind == "tokens":
            assert account.limits.total_tokens == account.limits.run_token_ceiling == 180
        else:
            assert account.limits.limits[BudgetMeter.COST_MICROS] == max(4_000_000, 1_100_000 + charge)
            assert account.committed[BudgetMeter.COST_MICROS] == 1_100_000 + charge
