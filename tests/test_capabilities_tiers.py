"""The tier menu and request admission describe the same set of assignments."""

import pytest

from inqtrix.agents.presets import TIER_PRESETS
from inqtrix.harness.contracts.capacity import TierLane
from inqtrix.runs.admission import lane_for
from tests.agents.test_kernel_walking_skeleton import ScriptedToolLLM, _answer_turn, make_kernel_client


@pytest.mark.parametrize("maximum,offered", [
    ("standard", ["schnell", "standard"]),
    ("tief", ["schnell", "standard", "gruendlich", "tief"]),
    ("ultra", ["schnell", "standard", "gruendlich", "tief"]),
])
def test_offered_tiers_match_admission_and_effective_limits(monkeypatch, maximum, offered):
    monkeypatch.setenv("AGENT_MAX_TIER", maximum)
    with make_kernel_client(ScriptedToolLLM([]), max_tokens_per_run=10_000) as client:
        agent = client.get("/v1/capabilities").json()["agent"]
        assert agent["default_tier"] == "standard"
        assert not {"depth_modes", "default_depth"} & agent.keys()
        assert "kernel" not in agent["limits"]
        assert [row["id"] for row in agent["tiers"]] == list(TIER_PRESETS)
        assert [row["id"] for row in agent["tiers"] if row["available"]] == offered
        for row in agent["tiers"]:
            tier = row["id"]
            preset = TIER_PRESETS[tier]
            assert row["default_effort"] == preset.default_effort
            assert row["limits"]["run_token_ceiling"] == 10_000
            assert "token_extension_ceiling" not in row["limits"]
            assert row["limits"]["limits"]["tool_calls"] == preset.limits.limits["tool_calls"]
            if row["available"]:
                assert row["reason_code"] is None
                continue
            assert row["reason_code"]
            response = client.post("/v1/runs", json={
                "question": "Hallo", "mode": "agent_kernel", "agent_overrides": {"tier": tier},
            })
            assert response.status_code == 400
            assert response.json()["error"]["type"] == "tier_unavailable"
            assert response.json()["error"]["reason_code"] == row["reason_code"]
        assert client.get("/v1/runs").json()["data"] == []


@pytest.mark.parametrize("overrides", [{"depth": "deep"}, {"agent_tier": "schnell"}, {"tier": "max"}])
def test_invalid_or_retired_selection_never_starts_an_assignment(overrides):
    with make_kernel_client(ScriptedToolLLM([])) as client:
        response = client.post("/v1/runs", json={
            "question": "Hallo", "mode": "agent_kernel", "agent_overrides": overrides,
        })
        assert response.status_code == 400
        assert response.json()["error"]["type"] == "invalid_request_error"
        assert client.get("/v1/runs").json()["data"] == []


def test_new_assignment_stamps_the_offered_default(monkeypatch):
    monkeypatch.setenv("AGENT_TIER", "schnell")
    with make_kernel_client(ScriptedToolLLM([_answer_turn()])) as client:
        assert client.get("/v1/capabilities").json()["agent"]["default_tier"] == "schnell"
        response = client.post("/v1/runs", json={"question": "Hallo", "mode": "agent_kernel"})
        assert response.is_success
        saved = client.get("/v1/runs").json()["data"][0]["agent_overrides"]
        assert saved["tier"] == "schnell"
        assert not {"agent_tier", "depth"} & saved.keys()


def test_lane_follows_the_execution_tier_and_preserves_continuations():
    for tier, lane in zip(TIER_PRESETS, [
        TierLane.INTERACTIVE, TierLane.INTERACTIVE, TierLane.STANDARD,
        TierLane.STANDARD, TierLane.HEAVY, TierLane.HEAVY,
    ], strict=True):
        assert lane_for(tier, continuing=False) == lane
        assert lane_for(tier, continuing=True) == TierLane.CONTINUATION
    assert lane_for("direct_llm", continuing=False) == TierLane.INTERACTIVE


def test_the_deployment_limits_only_the_implicit_default(monkeypatch, caplog):
    monkeypatch.setenv("AGENT_MAX_TIER", "schnell")
    with make_kernel_client(ScriptedToolLLM([])) as client:
        agent = client.get("/v1/capabilities").json()["agent"]
        assert agent["default_tier"] == "schnell"
        assert "AGENT_MAX_TIER" in caplog.text and "AGENT_TIER" in caplog.text
        response = client.post("/v1/runs", json={
            "question": "Hallo", "mode": "agent_kernel", "agent_overrides": {"tier": "standard"},
        })
        assert response.status_code == 400
        assert response.json()["error"]["type"] == "tier_unavailable"


@pytest.mark.parametrize("streaming", [True, False])
def test_execution_reports_streaming_for_the_selected_model(streaming):
    class SelectiveModel(ScriptedToolLLM):
        def supports_streaming(self, *, model=None):
            return streaming if model == "chosen" else not streaming

    from tests.agents.test_kernel_walking_skeleton import wait_status
    with make_kernel_client(SelectiveModel([_answer_turn()])) as client:
        response = client.post("/v1/runs", json={
            "question": "Hallo", "mode": "agent_kernel", "agent_overrides": {"model": "chosen"},
        })
        rid = response.json()["run_id"]
        saved = wait_status(client, rid, {"completed", "failed"})
        assert saved["status"] == "completed"
        execution = saved["snapshot"]["execution"]
        assert execution["model"] == "chosen"
        assert execution["live_text"] is streaming


@pytest.mark.parametrize("price_cap,model", [(0, "gpt-5.4"), (200000, "unpriced-model")])
def test_unavailable_cost_checkpoint_does_not_start_or_charge_a_run(price_cap, model):
    llm = ScriptedToolLLM([])
    with make_kernel_client(llm, platform_overrides={"INQTRIX_BUDGET_MAX_COST_MICROS_PER_RUN": price_cap}) as client:
        response = client.post("/v1/runs", json={
            "question": "Hallo", "mode": "agent_kernel", "agent_overrides": {
                "model": model, "budget_checkpoint": {"meter": "cost_micros", "value": 2000},
            },
        })
        assert response.status_code == 400
        assert response.json()["error"]["type"] == "cost_checkpoint_unavailable"
        assert not llm.chat_calls
        assert client.get("/v1/runs").json()["data"] == []
