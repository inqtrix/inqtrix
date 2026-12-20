"""A tool allowance belongs to the segment, never to the compiled graph."""

from unittest.mock import patch

import pytest

pytest.importorskip("langchain")

from inqtrix.harness.runtime import graph_build
from tests.agents.test_kernel_walking_skeleton import ScriptedToolLLM, _answer_turn, make_kernel_client, wait_status


def test_fifty_distinct_tool_budgets_share_one_graph(monkeypatch):
    from tests._catalog import set_tool_allowance
    budgets = range(1, 51)
    model = ScriptedToolLLM([_answer_turn() for _ in budgets])
    with patch.object(graph_build, "build_kernel_agent", wraps=graph_build.build_kernel_agent) as build:
        with make_kernel_client(model) as client:
            for limit in budgets:
                set_tool_allowance(monkeypatch, limit)
                created = client.post("/v1/runs", json={"question": "Auftrag.", "mode": "agent_kernel"})
                assert created.status_code == 202
                rid = created.json()["run_id"]
                wait_status(client, rid, {"completed"})
                result = client.get(f"/v1/runs/{rid}/result").json()
                assert result["execution"]["limits"]["tool_calls"]["limit"] == limit
        assert build.call_count == 1
