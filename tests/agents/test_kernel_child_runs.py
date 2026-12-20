"""Kernel child-run tools: slot-free waits + origin_key idempotency.

``run_web_research`` submits a REAL child research run, parks the parent
``waiting_for_children`` (no control row — child run rows are the
truth), and the resumed tool re-execution finds its child via
``origin_key`` instead of spawning a second one.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("langchain")

from fastapi import FastAPI
from fastapi.testclient import TestClient

import inqtrix.research.web_research as web_research_module
from inqtrix.providers.base import ChatTurn, LLMProvider, ToolCallRequest
from inqtrix.server.routes import create_router, register_routes
from inqtrix.settings import (
    AgentPlatformSettings,
    AgentSettings,
    ModelSettings,
    ServerSettings,
    Settings,
    StorageSettings,
)
from tests._process_loop import run_on_configured_loop


class ScriptedToolLLM(LLMProvider):
    def __init__(self, turns: list[ChatTurn]) -> None:
        self.models = ModelSettings(
            reasoning_model="base-model",
            tier_high_model="high-model",
            tier_mid_model="mid-model",
            tier_fast_model="fast-model",
        )
        self._turns = list(turns)
        self.chat_calls: list[dict[str, Any]] = []

    def complete(self, prompt: str, **kwargs: Any) -> Any:
        raise AssertionError("kernel must use chat()")

    def is_available(self) -> bool:
        return True

    def supports_tool_calls(self, *, model: str | None = None) -> bool:
        return True

    def chat(self, messages: Any, *, tools: Any = None, **kwargs: Any) -> ChatTurn:
        self.chat_calls.append({"messages": list(messages), "tools": tools})
        if not self._turns:
            raise AssertionError("scripted provider ran out of turns")
        return self._turns.pop(0)


def delegated(children: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The children the model delegated; a Deep run also has its review role child."""
    return [child for child in children if not child.get("work_profile")]


def _tool_turn(call_id: str, name: str, arguments: dict) -> ChatTurn:
    return ChatTurn(
        text="",
        tool_calls=(
            ToolCallRequest(id=call_id, name=name, arguments=arguments),
        ),
        finish_reason="tool_calls",
        model="high-model",
        prompt_tokens=10,
        completion_tokens=5,
        raw=None,
    )


def _text_turn(text: str) -> ChatTurn:
    return ChatTurn(
        text=text,
        tool_calls=(),
        finish_reason="stop",
        model="high-model",
        prompt_tokens=10,
        completion_tokens=5,
        raw=None,
    )


def fake_child_graph(question: str, **kwargs: Any) -> dict[str, Any]:
    # The child owns a complete V2 evidence ledger. Its presentation answer
    # cites the child label, but only the independently bound claim may cross
    # into the parent report.
    claim_text = f"Kindbericht zu: {question}"
    source_url = "https://www.bafin.de/SharedDocs/Tests/quelle.html"
    child_run_id = str(kwargs.get("run_id") or f"run_{abs(hash(question))}")
    return {
        "answer": f"{claim_text} [E1]",
        "usage": {"prompt_tokens": 11, "completion_tokens": 7},
        "result_state": {
            "_run_id": child_run_id,
            "question": question,
            "answer": f"{claim_text} [E1]",
            "round": 1,
            "query_records": [
                {
                    "invocation_id": "invocation_1",
                    "query_id": "query_1",
                    "round": 0,
                    "query": question,
                    "provider": "StubSearch",
                }
            ],
            "source_records": {
                "source_1": {
                    "source_id": "source_1",
                    "url": source_url,
                    "canonical_url": source_url,
                    "domain": "bafin.de",
                    "tier": "primary",
                    "tier_reason": "test_regulator",
                }
            },
            "provider_citation_records": [
                {
                    "citation_id": "citation_1",
                    "query_id": "query_1",
                    "source_id": "source_1",
                    "canonical_url": source_url,
                    "title": "Primaerquelle",
                    "snippet": "",
                }
            ],
            "evidence_ledger": [
                {
                    "evidence_id": "evidence_1",
                    "source_id": "source_1",
                    "claims": [
                        {
                            "raw_claim_id": "raw_claim_1",
                            "claim_text": claim_text,
                            "evidence_snippet": claim_text,
                            "claim_type": "fact",
                            "needs_primary": True,
                            "source_ids": ["source_1"],
                            "source_urls": [source_url],
                        }
                    ],
                }
            ],
            "consolidated_claims_full": [
                {
                    "claim_id": "claim_1",
                    "claim_text": claim_text,
                    "claim_type": "fact",
                    "needs_primary": True,
                    "member_claim_ids": ["raw_claim_1"],
                    "status": "verified",
                }
            ],
            "required_aspects": ["Kindbericht"],
            "uncovered_aspects": [],
            "gaps": "",
            "_stop_reason": "confidence_reached",
            "report_references": [
                {
                    "label": "E1",
                    "url": source_url,
                    "title": "Primaerquelle",
                    "tier": "primary",
                }
            ],
        },
    }


def make_client(
    monkeypatch: pytest.MonkeyPatch,
    llm: ScriptedToolLLM,
) -> TestClient:
    monkeypatch.setattr(
        web_research_module, "run_web_graph", fake_child_graph
    )
    app = FastAPI()
    router = create_router()
    settings = Settings(
        agent=AgentSettings(),
        server=ServerSettings(),
        storage=StorageSettings(backend="memory", database_url=""),
    )
    platform_kwargs: dict[str, Any] = dict(
        INQTRIX_AGENT_ALLOW_VOLATILE=True,
        INQTRIX_AGENT_KERNEL_ENABLED=True,
    )
    settings.agent_platform = AgentPlatformSettings(**platform_kwargs)
    container = register_routes(
        router,
        providers=SimpleNamespace(llm=llm, search=None),
        strategies=SimpleNamespace(),
        settings=settings,
        semaphore_factory=lambda: __import__("asyncio").Semaphore(4),
    )
    app.include_router(router)
    client = TestClient(app)
    client.container = container  # type: ignore[attr-defined]
    return client


def wait_status(
    client: TestClient, run_id: str, statuses: set[str], *, timeout: float = 15.0
) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        summary = client.get(f"/v1/runs/{run_id}").json()
        if summary["status"] in statuses:
            return summary
        time.sleep(0.02)
    pytest.fail(f"run {run_id} never reached {statuses}")


@pytest.mark.parametrize(
    ("tool_name", "arguments"),
    [
        ("run_web_research", {"question": "Sachfrage."}),
        ("delegate_batch", {"assignments": [{"objective": "Sachfrage.", "mode": "research"}]}),
    ],
    ids=["research", "batch_research"],
)
def test_no_child_inherits_the_result_requirement(monkeypatch, tool_name, arguments):
    """The requirement the user attached shapes the run's own result. A
    research child delivers evidence, never the result, and gets nothing."""
    import asyncio

    llm = ScriptedToolLLM([
        _tool_turn("call_requirement_child", tool_name, arguments),
        _text_turn("Auftrag erledigt."),
    ])
    client = make_client(monkeypatch, llm)
    with client:
        rule = asyncio.run(client.container.prompt_template_service.create(
            {"title": "Briefing", "label": "briefing", "category": "instruction",
             "content_markdown": "Gliedere als Vorstandsbriefing.",
             "visibility": {"agent": True}},
            tenant_id="default", owner_user_id=None,
        ))
        response = client.post("/v1/runs", json={
            "question": "Erstelle das Briefing.",
            "mode": "agent_kernel", "autonomy": "autonomous",
            "agent_overrides": {"tier": "tief"},
            "report_rule_ids": [rule.id],
            "report_guidance": "Fuer den Vorstand.",
            "tool_directives": ["web_research"],
        })
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        summary = wait_status(client, run_id, {"completed", "failed"})
        assert summary["status"] == "completed", summary
        children = delegated(client.get(f"/v1/runs/{run_id}/children").json()["data"])
        assert len(children) == 1, "no child was started — proves nothing"
        store = client.container.run_store
        parent_body = store.execution_request_body(run_id)
        child_body = store.execution_request_body(children[0]["run_id"])
    parts = [{"template_id": rule.id, "label": "briefing", "title": "Briefing", "revision": 1}]
    assert parent_body["report_rules"] == parts
    assert "report_requirement" not in child_body
    assert "report_rules" not in child_body


@pytest.mark.parametrize("batched", [False, True])
def test_research_child_keeps_own_model_settings(monkeypatch, batched):
    tool_name = "delegate_batch" if batched else "run_web_research"
    arguments = (
        {"assignments": [{"objective": "Sachfrage.", "mode": "research"}]}
        if batched else {"question": "Sachfrage."}
    )
    llm = ScriptedToolLLM([
        _tool_turn("call_independent_research", tool_name, arguments),
        _text_turn("Recherche erhalten."),
    ])
    client = make_client(monkeypatch, llm)
    with client:
        response = client.post("/v1/runs", json={
            "question": "Recherche bitte.", "mode": "agent_kernel",
            "autonomy": "autonomous", "tool_directives": ["web_research"],
            "agent_overrides": {
                "tier": "tief", "model": "chosen-model",
                "model_tier": "fast", "effort": "none",
            },
        })
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        summary = wait_status(client, run_id, {"completed", "failed"})
        assert summary["status"] == "completed", summary
        children = delegated(client.get(f"/v1/runs/{run_id}/children").json()["data"])
        assert len(children) == 1
        assert children[0]["mode"] == "research"
        assert children[0]["status"] == "completed"
        assert all(not children[0]["agent_overrides"].get(key) for key in ("model", "model_tier", "effort"))


def test_a_research_child_stopped_inside_a_round_hands_the_parent_that_rounds_searches(monkeypatch):
    """The parent's figures of a research child are the counts of its projected phase rows.

    The child runs the research graph itself, each node passing the state on; its search runs one query, and
    then the run stops. The phase it stopped in ends ``stopped`` with that query counted, never ``failed``.
    """
    from inqtrix import graph as graph_module
    from inqtrix import nodes as nodes_module
    from inqtrix.harness.contracts.errors import AgentCancelled
    from inqtrix.harness.contracts.events import CHILD_PROGRESS_EVENT, PHASE_CHANGED_EVENT

    def passing(state: Any, **_: Any) -> Any:
        return state

    def stopped_searching(state: Any, **_: Any) -> Any:
        state["queries"] = [*state["queries"], "Marktlage 2026"]
        state["query_records"] = [*state["query_records"], {"query": "Marktlage 2026"}]
        raise AgentCancelled("Run stopped.")

    llm = ScriptedToolLLM(
        [
            _tool_turn("call_research1", "run_web_research", {"question": "Marktlage Klimaanlagen 2026"}),
            _text_turn("Die Recherche wurde gestoppt."),
        ]
    )
    client = make_client(monkeypatch, llm)
    monkeypatch.setattr(web_research_module, "run_web_graph", graph_module.run)
    for name in ("classify", "plan", "evaluate", "answer"):
        monkeypatch.setattr(nodes_module, name, passing)
    monkeypatch.setattr(nodes_module, "search", stopped_searching)
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Analysiere die Marktlage.",
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "session_id": "sess-child-stopped",
                "tool_directives": ["web_research"],
            },
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed", "failed"})
        events = client.get(f"/v1/runs/{run_id}/events", params={"format": "json"}).json()["data"]

    rows = [
        item["data"]
        for item in events
        if item["type"] == CHILD_PROGRESS_EVENT and item["data"].get("event_type") == PHASE_CHANGED_EVENT
    ]
    assert rows, "no phase row of the child reached the parent"
    assert (rows[-1]["phase_id"], rows[-1]["state"], rows[-1]["counts"]["queries"]) == ("search", "stopped", 1)
    assert "failed" not in [row["state"] for row in rows]


def test_run_web_research_parks_and_returns_child_report(monkeypatch):
    llm = ScriptedToolLLM(
        [
            _tool_turn(
                "call_research1",
                "run_web_research",
                {"question": "Marktlage Klimaanlagen 2026"},
            ),
            _text_turn("Antwort auf Basis des Kindberichts."),
        ]
    )
    client = make_client(monkeypatch, llm)
    with client:
        client.headers["x-inqtrix-workspace-id"] = "ws_kernel_contract"
        response = client.post(
            "/v1/runs",
            json={
                "question": "Analysiere die Marktlage.",
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "session_id": "sess-child",
                "tool_directives": ["web_research"],
            },
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]

        wait_status(client, run_id, {"completed"})
        children = client.get(f"/v1/runs/{run_id}/children").json()["data"]
        # Exactly ONE child despite the tool re-executing on resume —
        # the origin_key lookup found the submitted run.
        assert len(children) == 1
        child = children[0]
        assert child["kind"] == "agent_child"
        assert child["workspace_id"] == "ws_kernel_contract"
        assert child["origin_key"] == "call_research1"
        assert child["status"] == "completed"
        assert child["agent_overrides"]["report_profile"] == "schnell"
        replay = client.get(
            f"/v1/runs/{run_id}/events?format=json"
        ).json()["data"]
        projected = [
            event["data"]
            for event in replay
            if event["type"] == "inqtrix.agent.child.progress"
        ]
        assert projected
        assert {event["task_id"] for event in projected} == {
            "call_research1"
        }
        assert {event["attempt"] for event in projected} == {1}
        assert {event["child_run_id"] for event in projected} == {
            child["run_id"]
        }
        # The parent's transcript names the child that came back: one line
        # by its template, with the assignment's title and whether the child
        # read its evidence in full, about the call that started it. The
        # report is the child's prose and stays out of the line. The run has
        # no Stufe, so its next line says it leaves its review out.
        lines = [
            event["data"]
            for event in replay
            if event["type"] == "inqtrix.agent.narration"
        ]
        assert [line["template_key"] for line in lines] == ["kernel_child_finished", "kernel_review_waived"]
        assert lines[:1] == [{
            "narration_id": f"n-child-{child['run_id']}",
            "kind": "finding",
            "text": None,
            "template_key": "kernel_child_finished",
            "params": {"title": "Marktlage Klimaanlagen 2026", "coverage": "complete"},
            "language": "de",
            "phase_id": None,
            "related": [{"kind": "invocation", "key": "call_research1"}],
            "final": True,
        }]

        result = client.get(f"/v1/runs/{run_id}/result").json()
        assert result["answer"] == "Antwort auf Basis des Kindberichts."
        assert result["references"][0]["label"] == "W1"
        assert (
            result["references"][0]["url"]
            == "https://www.bafin.de/SharedDocs/Tests/quelle.html"
        )
        tool_replies = [
            m
            for m in llm.chat_calls[1]["messages"]
            if m.get("role") == "tool"
        ]
        assert "Kindbericht zu: Marktlage Klimaanlagen 2026" in (
            tool_replies[0]["content"]
        )
        assert "Primaerquelle" in tool_replies[0]["content"]
        # The merged child ref surfaces its citable parent label, the
        # renumbering is visible, and the child TEXT's citations are
        # translated IN THE TOOL (a verbatim-copied old label would
        # resolve to the wrong parent source — the model is never
        # trusted with the mapping).
        content = tool_replies[0]["content"]
        assert "Evidence [W1] — reference_id: ref_" in content
        assert "[E1] -> [W1]" in content
        assert "Marktlage Klimaanlagen 2026 [W1]" in content
        assert "2026 [E1]" not in content


def test_child_report_preserves_provider_result_for_parent_synthesis(
    monkeypatch,
):
    false_claim = "Input costs 0.90 USD per 1M tokens."
    source_url = "https://prices.azure.com/api/retail/prices"

    def false_numeric_child_graph(
        question: str, **kwargs: Any
    ) -> dict[str, Any]:
        child_run_id = str(kwargs.get("run_id") or "run_false_numeric")
        return {
            "answer": f"{false_claim} [E1]",
            "usage": {"prompt_tokens": 11, "completion_tokens": 7},
            "result_state": {
                "_run_id": child_run_id,
                "question": question,
                "answer": f"{false_claim} [E1]",
                "round": 1,
                "query_records": [
                    {
                        "invocation_id": "invocation_false",
                        "query_id": "query_false",
                        "round": 0,
                        "query": question,
                        "provider": "StubSearch",
                    }
                ],
                "source_records": {
                    "source_false": {
                        "source_id": "source_false",
                        "url": source_url,
                        "canonical_url": source_url,
                        "domain": "prices.azure.com",
                        "tier": "primary",
                        "tier_reason": "test_first_party",
                    }
                },
                "provider_citation_records": [
                    {
                        "citation_id": "citation_false",
                        "query_id": "query_false",
                        "source_id": "source_false",
                        "canonical_url": source_url,
                        "title": "Azure Retail Prices",
                        "snippet": false_claim,
                    }
                ],
                "evidence_ledger": [
                    {
                        "evidence_id": "evidence_false",
                        "source_id": "source_false",
                        "claims": [
                            {
                                "raw_claim_id": "raw_false",
                                "claim_text": false_claim,
                                "evidence_snippet": false_claim,
                                "claim_type": "fact",
                                "needs_primary": True,
                                "source_ids": ["source_false"],
                                "source_urls": [source_url],
                            }
                        ],
                    }
                ],
                "consolidated_claims_full": [
                    {
                        "claim_id": "claim_false",
                        "claim_text": false_claim,
                        "claim_type": "fact",
                        "needs_primary": True,
                        "member_claim_ids": ["raw_false"],
                        "status": "unverified",
                    }
                ],
                "required_aspects": ["Input price"],
                "uncovered_aspects": ["Input price"],
                "gaps": "Original price row missing",
                "_stop_reason": "max_rounds",
                "report_references": [
                    {
                        "label": "E1",
                        "url": source_url,
                        "title": "Azure Retail Prices",
                        "tier": "primary",
                    }
                ],
            },
        }

    llm = ScriptedToolLLM(
        [
            _tool_turn(
                "call_false_numeric",
                "run_web_research",
                {"question": "What is the exact model price?"},
            ),
            _text_turn("Die Recherche ist noch nicht ausreichend belegt."),
        ]
    )
    client = make_client(monkeypatch, llm)
    monkeypatch.setattr(
        web_research_module,
        "run_web_graph",
        false_numeric_child_graph,
    )
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Prüfe den exakten Modellpreis.",
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "tool_directives": ["web_research"],
            },
        )
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})
        tool_content = next(
            message["content"]
            for message in llm.chat_calls[1]["messages"]
            if message.get("role") == "tool"
        )
        result = client.get(f"/v1/runs/{run_id}/result").json()
        evidence = client.get(
            f"/v1/runs/{run_id}/artifacts/"
            f"art_{run_id[-12:]}_evidence"
        ).json()

    assert false_claim in tool_content
    assert '<untrusted_content source="subtask">' in tool_content
    assert "[W1]" in tool_content
    assert "Azure Retail Prices" in tool_content
    assert result["references"][0]["url"] == source_url
    assert result["references"][0]["query_id"] == "query_false"
    assert result["references"][0]["citation_id"] == "citation_false"
    ledger = evidence["payload"]["web_search_ledger"]
    search = ledger["searches"]["query_false"]
    assert search["query"] == "What is the exact model price?"
    assert search["provider"] == "StubSearch"
    assert search["citations"][0]["snippet"] == false_claim
    assert search["citations"][0]["url"] == source_url


def test_legacy_child_report_reaches_parent_without_page_read_contract(
    monkeypatch,
):
    legacy_answer = "Legacy answer claims the price is 0.90 USD. [E1]"
    legacy_url = "https://example.com/legacy-price"

    def legacy_child_graph(
        question: str, **kwargs: Any
    ) -> dict[str, Any]:
        return {
            "answer": legacy_answer,
            "usage": {"prompt_tokens": 11, "completion_tokens": 7},
            "result_state": {
                "answer": legacy_answer,
                "round": 1,
                "report_references": [
                    {
                        "label": "E1",
                        "url": legacy_url,
                        "title": "Legacy price page",
                        "tier": "primary",
                    }
                ],
                "consolidated_claims": [
                    {
                        "claim_text": "The price is 0.90 USD.",
                        "status": "verified",
                    }
                ],
            },
        }

    llm = ScriptedToolLLM(
        [
            _tool_turn(
                "call_legacy",
                "run_web_research",
                {"question": "Legacy price lookup"},
            ),
            _text_turn("Für diese Recherche fehlt ein Evidenzvertrag."),
        ]
    )
    client = make_client(monkeypatch, llm)
    monkeypatch.setattr(
        web_research_module, "run_web_graph", legacy_child_graph
    )
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Prüfe den Legacy-Preis.",
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "tool_directives": ["web_research"],
            },
        )
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})
        tool_content = next(
            message["content"]
            for message in llm.chat_calls[1]["messages"]
            if message.get("role") == "tool"
        )
        result = client.get(f"/v1/runs/{run_id}/result").json()
        artifacts = client.get(
            f"/v1/runs/{run_id}/artifacts"
        ).json()["data"]

    assert "Legacy answer claims the price is 0.90 USD. [W1]" in tool_content
    assert "Legacy price page" in tool_content
    assert '<untrusted_content source="subtask">' in tool_content
    assert result["references"][0]["url"] == legacy_url
    assert result["references"][0]["title"] == "Legacy price page"
    assert any(
        artifact["kind"] == "evidence_bundle" for artifact in artifacts
    )


def test_run_web_research_gates_in_balanced(monkeypatch):
    llm = ScriptedToolLLM(
        [
            _tool_turn(
                "call_research2",
                "run_web_research",
                {"question": "Externe Recherche"},
            ),
            _text_turn("Fertig."),
        ]
    )
    client = make_client(monkeypatch, llm)
    with client:
        run_id = client.post(
            "/v1/runs",
            json={
                "question": "Recherchiere.",
                "mode": "agent_kernel",
                "autonomy": "balanced",
                "tool_directives": ["web_research"],
            },
        ).json()["run_id"]
        wait_status(client, run_id, {"waiting_for_approval"})
        # Nothing was submitted before consent.
        assert client.get(f"/v1/runs/{run_id}/children").json()["data"] == []
        approvals = client.get(f"/v1/runs/{run_id}/approvals").json()["data"]
        action = approvals[0]["payload"]["actions"][0]
        assert action["tool"] == "run_web_research"
        assert action["args"]["question"] == "Externe Recherche"

        client.post(
            f"/v1/runs/{run_id}/approvals/{approvals[0]['approval_id']}",
            json={"decision": "approve"},
        )
        wait_status(client, run_id, {"completed"})
        children = client.get(f"/v1/runs/{run_id}/children").json()["data"]
        assert len(children) == 1


class _HandoverLLM(ScriptedToolLLM):
    """A model that writes its second assignment from the first child's report.

    The mission ordered dependent tasks through its own graph. In the
    kernel the model orders them; what the platform owes is the first
    report in the turn that writes the second assignment.
    """

    REPORT = "Kindbericht zu: Marktlage Klimaanlagen 2026"

    def __init__(self) -> None:
        super().__init__([
            _tool_turn("call_first", "run_web_research", {"question": "Marktlage Klimaanlagen 2026"}),
            _text_turn("Antwort auf Basis beider Kindberichte."),
        ])

    def chat(self, messages: Any, *, tools: Any = None, **kwargs: Any) -> ChatTurn:
        if len(self.chat_calls) != 1:
            return super().chat(messages, tools=tools, **kwargs)
        self.chat_calls.append({"messages": list(messages), "tools": tools})
        replies = [str(message.get("content")) for message in messages if message.get("role") == "tool"]
        handed = next((self.REPORT for reply in replies if self.REPORT in reply), "ohne Bericht")
        return _tool_turn(
            "call_second", "run_web_research", {"question": f"Preise der Anbieter laut „{handed}“"},
        )


def test_a_follow_up_assignment_is_written_from_the_first_report(monkeypatch):
    """Dependent subtasks: the second assignment hands over what the first
    child reported, because the report stands in the turn that writes it."""
    llm = _HandoverLLM()
    client = make_client(monkeypatch, llm)
    researched: list[str] = []

    def recording_child_graph(question: str, **kwargs: Any) -> dict[str, Any]:
        researched.append(question)
        return fake_child_graph(question, **kwargs)

    monkeypatch.setattr(web_research_module, "run_web_graph", recording_child_graph)
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Erst die Marktlage, dann die Preise der genannten Anbieter.",
                "agent_overrides": {"tier": "gruendlich"},
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "tool_directives": ["web_research"],
            },
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})
        children = client.get(f"/v1/runs/{run_id}/children").json()["data"]

    assert {child["origin_key"] for child in children} == {"call_first", "call_second"}
    # In this order: the second question exists only once the first report did.
    assert researched == [
        "Marktlage Klimaanlagen 2026",
        f"Preise der Anbieter laut „{_HandoverLLM.REPORT}“",
    ]


def test_failed_child_is_a_visible_tool_result(monkeypatch):
    def broken_child_graph(question: str, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("Recherche-Backend nicht erreichbar")

    llm = ScriptedToolLLM(
        [
            _tool_turn(
                "call_research3",
                "run_web_research",
                {"question": "kaputt"},
            ),
            _text_turn("Ohne Kindbericht beantwortet."),
        ]
    )
    client = make_client(monkeypatch, llm)
    monkeypatch.setattr(
        web_research_module, "run_web_graph", broken_child_graph
    )
    with client:
        run_id = client.post(
            "/v1/runs",
            json={
                "question": "Recherchiere.",
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "tool_directives": ["web_research"],
            },
        ).json()["run_id"]
        wait_status(client, run_id, {"completed"})
        result = client.get(f"/v1/runs/{run_id}/result").json()
        assert result["answer"] == "Ohne Kindbericht beantwortet."
        tool_replies = [
            m
            for m in llm.chat_calls[1]["messages"]
            if m.get("role") == "tool"
        ]
        assert "The subtask (research) failed" in tool_replies[0]["content"]
        # The child's own words stay on its run: the parent reads the type of its failure, never its message.
        assert "Recherche-Backend nicht erreichbar" not in tool_replies[0]["content"]


def test_normal_kernel_can_adaptively_run_shared_research_child(monkeypatch):
    llm = ScriptedToolLLM(
        [
            _tool_turn(
                "call_unrequested",
                "run_web_research",
                {"question": "Ungefragter Recherchelauf"},
            ),
            _text_turn("Die Recherche wurde genutzt."),
        ]
    )
    client = make_client(monkeypatch, llm)
    with client:
        run_id = client.post(
            "/v1/runs",
            json={
                "question": "Beantworte eine einzelne Frage.",
                "mode": "agent_kernel",
                "autonomy": "autonomous",
            },
        ).json()["run_id"]
        wait_status(client, run_id, {"completed"})
        children = client.get(f"/v1/runs/{run_id}/children").json()["data"]
        assert len(children) == 1
        tool_replies = [
            message
            for message in llm.chat_calls[1]["messages"]
            if message.get("role") == "tool"
        ]
        assert "Tool blocked" not in tool_replies[0]["content"]


# -- delegate_batch (parallel fan-out) -------------------------------------- #


def test_delegate_batch_submits_all_before_single_park(monkeypatch):
    """Both children exist BEFORE the one park; results come back in
    assignment order as condensed (<=300-word) summaries with sources."""
    llm = ScriptedToolLLM(
        [
            _tool_turn(
                "call_batch1",
                "delegate_batch",
                {
                    "assignments": [
                        {"objective": "Strang A untersuchen", "mode": "research"},
                        {"objective": "Strang B untersuchen", "mode": "research"},
                    ]
                },
            ),
            _text_turn("Antwort auf Basis beider Unterauftraege."),
        ]
    )
    client = make_client(monkeypatch, llm)
    with client:
        client.headers["x-inqtrix-workspace-id"] = "ws_batch"
        response = client.post(
            "/v1/runs",
            json={
                "question": "Analysiere beide Straenge.",
                "agent_overrides": {"tier": "gruendlich"},
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "session_id": "sess-batch",
                "tool_directives": ["web_research"],
            },
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]

        wait_status(client, run_id, {"completed"})
        children = client.get(f"/v1/runs/{run_id}/children").json()["data"]
        assert len(children) == 2
        by_origin = {child["origin_key"]: child for child in children}
        from inqtrix.harness.contracts.budget import BudgetMeter

        accounts = client.container.run_store.budget_accounts
        first_child = accounts[by_origin["call_batch1:0"]["run_id"]]
        assert first_child.limits.limits[BudgetMeter.MODEL_CALLS] == 18
        assert all(accounts[child["run_id"]].folded for child in children)
        assert all(accounts[child["run_id"]].last_settlement is not None for child in children)
        assert accounts[run_id].children_started == 2 and accounts[run_id].children_active == 0
        assert set(by_origin) == {"call_batch1:0", "call_batch1:1"}
        # (Autonomy inheritance is a submit-side contract shared with the
        # single-child tools; the summary does not expose the field.)

        tool_replies = [
            m
            for m in llm.chat_calls[1]["messages"]
            if m.get("role") == "tool"
        ]
        content = tool_replies[0]["content"]
        # Assignment order, one block per child, condensed summary text.
        first = content.find("## Subtask 1")
        second = content.find("## Subtask 2")
        assert 0 <= first < second, content[:300]
        assert "Kindbericht zu: Strang A untersuchen" in content
        assert "Kindbericht zu: Strang B untersuchen" in content


def _batch_with_preparation_turns() -> list[ChatTurn]:
    """A realistic single-segment batch trajectory: the model plans and
    refines todos, then fans out — all BEFORE the one park. This is the
    live failure class of the recursion recalibration: preparation turns
    plus the fan-out turn in one segment."""
    plan = [
        {"content": "Straenge identifizieren", "status": "in_progress"},
        {"content": "Fan-out starten", "status": "pending"},
        {"content": "Synthese schreiben", "status": "pending"},
    ]
    refined = [dict(plan[0], status="completed"), plan[1], plan[2]]
    started = [refined[0], dict(plan[1], status="in_progress"), plan[2]]
    return [
        _tool_turn("call_prep1", "write_todos", {"todos": plan}),
        _tool_turn("call_prep2", "write_todos", {"todos": refined}),
        _tool_turn("call_prep3", "write_todos", {"todos": started}),
        _tool_turn(
            "call_batch3",
            "delegate_batch",
            {
                "assignments": [
                    {"objective": "Strang A untersuchen", "mode": "research"},
                    {"objective": "Strang B untersuchen", "mode": "research"},
                ]
            },
        ),
        _text_turn("Synthese aus beiden Unterauftraegen."),
    ]


def test_delegate_batch_two_children_plus_synthesis_completes(monkeypatch):
    """Prepared parallel work leaves the parent enough room for synthesis."""
    llm = ScriptedToolLLM(_batch_with_preparation_turns())
    client = make_client(monkeypatch, llm)
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Analysiere beide Straenge gruendlich.",
                "agent_overrides": {"tier": "gruendlich"},
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "tool_directives": ["web_research"],
            },
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        summary = wait_status(client, run_id, {"completed", "failed"})
        assert summary["status"] == "completed", (
            "batch trajectory died under the DEFAULT recursion ceiling "
            f"— the recalibration regressed: {summary}"
        )

        children = client.get(
            f"/v1/runs/{run_id}/children"
        ).json()["data"]
        assert {child["origin_key"] for child in children} == {
            "call_batch3:0",
            "call_batch3:1",
        }
        assert {child["status"] for child in children} == {"completed"}
        result = client.get(f"/v1/runs/{run_id}/result").json()
        assert result["answer"] == "Synthese aus beiden Unterauftraegen."

        assert "steps" not in result["execution"]["limits"]


def test_delegate_batch_reports_partial_failure_per_assignment(monkeypatch):
    """One failed child yields a visible per-assignment failure line while
    the sibling's result survives (all-wait join, no batch abort)."""
    calls = {"count": 0}

    def flaky_child_graph(question: str, **kwargs: Any) -> dict[str, Any]:
        calls["count"] += 1
        if "B" in question:
            raise RuntimeError("Provider explodierte")
        return fake_child_graph(question, **kwargs)

    llm = ScriptedToolLLM(
        [
            _tool_turn(
                "call_batch2",
                "delegate_batch",
                {
                    "assignments": [
                        {"objective": "Strang A", "mode": "research"},
                        {"objective": "Strang B", "mode": "research"},
                    ]
                },
            ),
            _text_turn("Antwort mit benannter Luecke."),
        ]
    )
    client = make_client(monkeypatch, llm)
    # AFTER make_client: it patches run_web_graph itself and would
    # otherwise overwrite the flaky variant.
    monkeypatch.setattr(
        web_research_module, "run_web_graph", flaky_child_graph
    )
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Beide Straenge.",
                "agent_overrides": {"tier": "gruendlich"},
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "tool_directives": ["web_research"],
            },
        )
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})
        tool_replies = [
            m
            for m in llm.chat_calls[1]["messages"]
            if m.get("role") == "tool"
        ]
        content = tool_replies[0]["content"]
        assert "Kindbericht zu: Strang A" in content
        assert "The subtask (research) failed" in content


def test_child_batch_guard_voids_child_next_to_ask_user():
    """The guard voids a child next to ``ask_user`` before dispatch.

    Without the guard, the child would submit and then both bodies would
    interrupt, leaving the child without a responsible parent path.
    """
    from langchain_core.messages import AIMessage

    from inqtrix.harness.runtime.middleware.child_batch import KernelChildBatchGuardMiddleware

    turn = AIMessage(
        content="",
        tool_calls=[
            {
                "id": "call_ask_mix",
                "name": "ask_user",
                "args": {"question": "Welcher Markt?"},
            },
            {
                "id": "call_child_mix",
                "name": "run_web_research",
                "args": {"question": "Marktlage"},
            },
        ],
    )
    from langgraph.runtime import Runtime

    from tests._catalog import declared_catalog
    from tests._process_loop import test_segment

    update = run_on_configured_loop(KernelChildBatchGuardMiddleware(catalog=declared_catalog()).aafter_model(
        {"messages": [turn]}, Runtime(context=test_segment().segment_context())
    ))
    assert update is not None
    # Return shape: the AIMessage stays first, corrective answers follow.
    corrective = update["messages"][1:]
    assert [message.tool_call_id for message in corrective] == [
        "call_child_mix"
    ]
    assert "clarifying question" in corrective[0].content
    # The approval rules ask nothing about the call the guard voids (single
    # answering authority — HITL must not park an approval the guard
    # voids). The middleware asks about each call of the turn by name.
    from types import SimpleNamespace

    from tests._catalog import gate_table
    from tests.agents.gate_raster import gate_runtime

    request = SimpleNamespace(tool_call=turn.tool_calls[1], state={"messages": [turn]}, runtime=gate_runtime())
    assert gate_table("strict")["run_web_research"]["when"](request) is False


def test_child_batch_guard_blocks_parallel_single_child_calls(monkeypatch):
    """Two single-child tool calls in ONE turn dispatch nothing: zero
    submissions, corrective ToolMessages, the next turn proceeds."""
    llm = ScriptedToolLLM(
        [
            ChatTurn(
                text="",
                tool_calls=(
                    ToolCallRequest(
                        id="call_par1",
                        name="run_web_research",
                        arguments={"question": "A"},
                    ),
                    ToolCallRequest(
                        id="call_par2",
                        name="run_web_research",
                        arguments={"question": "B"},
                    ),
                ),
                finish_reason="tool_calls",
                model="high-model",
                prompt_tokens=10,
                completion_tokens=5,
                raw=None,
            ),
            _text_turn("Verstanden — ich nutze delegate_batch."),
        ]
    )
    client = make_client(monkeypatch, llm)
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Zwei parallele Auftraege.",
                "mode": "agent_kernel",
                "autonomy": "autonomous",
            },
        )
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})
        # NOTHING was submitted (pre-dispatch guard).
        children = client.get(f"/v1/runs/{run_id}/children").json()["data"]
        assert children == []
        corrective = [
            m
            for m in llm.chat_calls[1]["messages"]
            if m.get("role") == "tool"
        ]
        assert len(corrective) == 2
        assert all(
            "delegate_batch" in str(m.get("content", ""))
            for m in corrective
        )
        events = client.get(
            f"/v1/runs/{run_id}/events?format=json"
        ).json()["data"]
        assert any(
            e["type"] == "inqtrix.agent.child_batch.guarded"
            for e in events
        )
        # The interception is VISIBLE (No Silent Fallbacks): a narration
        # tells the user why nothing dispatched, about the calls it answered.
        # The run started both calls before the guard answered them, so it
        # knows them.
        [guarded] = [
            e["data"]
            for e in events
            if e["type"] == "inqtrix.agent.narration"
            and str(e["data"].get("narration_id", "")).startswith("batchguard_")
        ]
        assert (guarded["kind"], guarded["template_key"], guarded["related"]) == (
            "decision",
            "kernel_batchguard_bundled",
            [{"kind": "invocation", "key": call} for call in ("call_par1", "call_par2")],
        )


def test_parent_failure_cancels_running_children(monkeypatch):
    """A failed parent cancels its live children (orphan cleanup)."""
    import threading

    release = threading.Event()

    def hanging_child_graph(question: str, **kwargs: Any) -> dict[str, Any]:
        release.wait(timeout=10)
        return fake_child_graph(question, **kwargs)

    llm = ScriptedToolLLM(
        [
            _tool_turn(
                "call_orph1",
                "run_web_research",
                {"question": "Haengender Auftrag"},
            ),
        ]
    )
    client = make_client(monkeypatch, llm)
    monkeypatch.setattr(
        web_research_module, "run_web_graph", hanging_child_graph
    )
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Starte den Auftrag.",
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "tool_directives": ["web_research"],
            },
        )
        run_id = response.json()["run_id"]
        # Parent parks on the child; the child hangs in its worker.
        wait_status(client, run_id, {"waiting_for_children"})
        children = client.get(f"/v1/runs/{run_id}/children").json()["data"]
        assert len(children) == 1

        # Force the parent into FAILED via the store seam.
        store = client.container.run_store  # type: ignore[attr-defined]
        store.fail(run_id, "Simulierter Elternfehler")
        release.set()

        summary = wait_status(client, run_id, {"failed"})
        assert summary["status"] == "failed"
        child_row = wait_status(
            client,
            children[0]["run_id"],
            {"cancelled", "failed", "completed"},
        )
        assert child_row["status"] == "cancelled"


def test_delegate_batch_gates_in_balanced_with_verbatim_assignments(
    monkeypatch,
):
    """Standard mode parks ONE kind='tool' approval whose single action
    carries every assignment verbatim; approve submits and resumes."""
    llm = ScriptedToolLLM(
        [
            _tool_turn(
                "call_batch3",
                "delegate_batch",
                {
                    "assignments": [
                        {"objective": "Strang A", "mode": "research"},
                        {"objective": "Strang B", "mode": "research"},
                    ]
                },
            ),
            _text_turn("Antwort nach Freigabe."),
        ]
    )
    client = make_client(monkeypatch, llm)
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Beide Straenge.",
                "agent_overrides": {"tier": "gruendlich"},
                "mode": "agent_kernel",
                "autonomy": "balanced",
                "tool_directives": ["web_research"],
            },
        )
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"waiting_for_approval"})
        # Gate BEFORE dispatch: nothing was submitted yet.
        assert client.get(
            f"/v1/runs/{run_id}/children"
        ).json()["data"] == []
        approvals = client.get(
            f"/v1/runs/{run_id}/approvals"
        ).json()["data"]
        pending = [a for a in approvals if a["status"] == "pending"]
        assert len(pending) == 1 and pending[0]["kind"] == "tool"
        action = pending[0]["payload"]["actions"][0]
        assert action["tool"] == "delegate_batch"
        assert action["args"]["assignments"] == [
            {"objective": "Strang A", "mode": "research"},
            {"objective": "Strang B", "mode": "research"},
        ]

        decided = client.post(
            f"/v1/runs/{run_id}/approvals/{pending[0]['approval_id']}",
            json={"decision": "approve"},
        )
        assert decided.status_code == 200, decided.text
        wait_status(client, run_id, {"completed"})
        children = client.get(f"/v1/runs/{run_id}/children").json()["data"]
        assert len(children) == 2


def test_balanced_parallel_child_calls_void_without_gate(monkeypatch):
    """Two child-tool calls in ONE balanced turn are voided by the guard
    WITHOUT parking a gate.

    The gate policy's ``when`` predicate skips a multi-child turn, so the
    approve-then-void bug is gone (an approval whose actions the guard
    then refuses) and so is the reject double-answer. Discriminator: with
    the OLD unconditional gate, HITL would batch both calls into one
    interrupt and the run would hang at ``waiting_for_approval`` — this
    test would time out at ``completed``.
    """
    llm = ScriptedToolLLM(
        [
            ChatTurn(
                text="",
                tool_calls=(
                    ToolCallRequest(
                        id="call_bp1",
                        name="run_web_research",
                        arguments={"question": "A"},
                    ),
                    ToolCallRequest(
                        id="call_bp2",
                        name="run_web_research",
                        arguments={"question": "B"},
                    ),
                ),
                finish_reason="tool_calls",
                model="high-model",
                prompt_tokens=10,
                completion_tokens=5,
                raw=None,
            ),
            _text_turn("Verstanden — ich nutze delegate_batch."),
        ]
    )
    client = make_client(monkeypatch, llm)
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Zwei parallele Auftraege.",
                "mode": "agent_kernel",
                "autonomy": "balanced",
            },
        )
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})
        # No gate was EVER parked (the predicate skipped it).
        assert client.get(
            f"/v1/runs/{run_id}/approvals"
        ).json()["data"] == []
        # Nothing submitted; both calls answered by the guard.
        assert client.get(
            f"/v1/runs/{run_id}/children"
        ).json()["data"] == []
        corrective = [
            m
            for m in llm.chat_calls[1]["messages"]
            if m.get("role") == "tool"
        ]
        assert len(corrective) == 2
        events = client.get(
            f"/v1/runs/{run_id}/events?format=json"
        ).json()["data"]
        assert any(
            e["type"] == "inqtrix.agent.child_batch.guarded"
            for e in events
        )


def test_child_submissions_inherit_parent_autonomy(monkeypatch):
    """Children inherit the PARENT's autonomy at submit time.

    Closes the plan's ``run_web_research`` gap where children defaulted
    to no autonomy. Stack inheritance rides the same resolve payload but
    needs a multi-stack env (single-stack test mode resolves to ``""``),
    so it is asserted in the live PG E2E, not here.
    """
    llm = ScriptedToolLLM(
        [
            _tool_turn(
                "call_inh1", "run_web_research", {"question": "Frage"}
            ),
            _text_turn("Fertig."),
        ]
    )
    client = make_client(monkeypatch, llm)
    captured: list[dict[str, Any]] = []
    real_submit = client.container.run_service.asubmit

    async def spy(**kwargs: Any) -> Any:
        if kwargs.get("kind") == "agent_child":
            captured.append(kwargs)
        return await real_submit(**kwargs)

    client.container.run_service.asubmit = spy  # type: ignore[attr-defined]
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Recherche bitte.",
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "tool_directives": ["web_research"],
            },
        )
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})
    assert captured, "no child submission was captured"
    assert all(call["autonomy"] == "autonomous" for call in captured)
    assert captured[0]["origin_key"] == "call_inh1"
    assert captured[0]["parent_run_id"] == run_id


def test_child_submissions_inherit_parent_stufe(monkeypatch):
    """Explicit and default tiers reach the child request and replay summary."""
    llm = ScriptedToolLLM(
        [
            _tool_turn(
                "call_stufe1", "run_web_research", {"question": "Frage"}
            ),
            _text_turn("Fertig."),
        ]
    )
    client = make_client(monkeypatch, llm)
    captured: list[dict[str, Any]] = []
    real_submit = client.container.run_service.asubmit

    async def spy(**kwargs: Any) -> Any:
        if kwargs.get("kind") == "agent_child":
            captured.append(kwargs)
        return await real_submit(**kwargs)

    client.container.run_service.asubmit = spy  # type: ignore[attr-defined]
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Recherche bitte.",
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "agent_overrides": {"tier": "tief"},
            },
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})
        children = delegated(client.get(f"/v1/runs/{run_id}/children").json()["data"])
    assert captured, "no child submission was captured"
    assert captured[0]["resolved"].agent_overrides == {
        "report_profile": "deep",
        "tier": "tief",
    }
    assert len(children) == 1
    assert children[0]["agent_overrides"]["tier"] == "tief"
    assert "depth" not in children[0]["agent_overrides"]
    assert children[0]["agent_overrides"]["report_profile"] == "deep"


def test_child_submissions_inherit_the_default_tier(monkeypatch):
    llm = ScriptedToolLLM(
        [
            _tool_turn(
                "call_depth1", "run_web_research", {"question": "Frage"}
            ),
            _text_turn("Fertig."),
        ]
    )
    client = make_client(monkeypatch, llm)
    captured: list[dict[str, Any]] = []
    real_submit = client.container.run_service.asubmit

    async def spy(**kwargs: Any) -> Any:
        if kwargs.get("kind") == "agent_child":
            captured.append(kwargs)
        return await real_submit(**kwargs)

    client.container.run_service.asubmit = spy  # type: ignore[attr-defined]
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Recherche bitte.",
                "mode": "agent_kernel",
                "autonomy": "autonomous",
            },
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})
    assert captured, "no child submission was captured"
    assert captured[0]["resolved"].agent_overrides == {
        "report_profile": "schnell",
        "tier": "standard",
    }


@pytest.mark.parametrize(
    ("bulk", "status", "capped"),
    [
        (False, "needs_review", True),
        (True, "needs_review", True),
        (False, "clean", False),
        (False, "clean", True),
    ],
)
def test_child_report_names_a_capped_evidence_contract(monkeypatch, bulk, status, capped):
    """A research child whose evidence audit capped its confidence tells
    the kernel so in its report — as an open point to name, not a source
    to cite — instead of arriving as a confident-sounding text. The report
    names the cause, the reason of the ceiling and what the child's cited
    sources could be checked against; a clean child is not silent either,
    and a clean child the depth gap capped names its ceiling."""

    def capped_child_graph(question: str, **kwargs: Any) -> dict[str, Any]:
        result = fake_child_graph(question, **kwargs)
        if bulk:
            result["answer"] += "\n\n" + "Unveraenderter Detailkontext. " * 500
            result["result_state"]["answer"] = result["answer"]
        result["result_state"].update(
            {
                "final_confidence": 6,
                "evidence_contract_status": status,
                **(
                    {
                        "evidence_contract_causes": (
                            ["evidence_depth_gap"] if status == "needs_review" else []
                        ),
                        "confidence_cap": 6,
                        "confidence_cap_reasons": ["no_cross_checked_claims"],
                        "evidence_depth_gap": {
                            "active": True, "single_source_ratio": 0.93,
                            "reason": "no_cross_checked_claims",
                        },
                    }
                    if capped
                    else {
                        "evidence_contract_causes": [],
                        "confidence_cap": None,
                        "confidence_cap_reasons": [],
                        "evidence_depth_gap": {"active": False},
                    }
                ),
            }
        )
        return result

    llm = ScriptedToolLLM(
        [
            _tool_turn("call_capped", "run_web_research", {"question": "Frage"}),
            _text_turn("Antwort mit offenem Punkt."),
        ]
    )
    client = make_client(monkeypatch, llm)
    monkeypatch.setattr(web_research_module, "run_web_graph", capped_child_graph)
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Recherche bitte.",
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "tool_directives": ["web_research"],
            },
        )
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})
    # The tool result of the child report is what the model reads next.
    final_turn = [
        message for message in llm.chat_calls[-1]["messages"]
        if isinstance(message, dict) and message.get("role") == "tool"
    ]
    if bulk:
        assert any("The complete tool result is above. Retained original:" in str(message) for message in final_turn)
    basis = (
        "Basis: what the search provider returned for the cited sources; the "
        "pages themselves were not read."
    )
    clean_means = (
        "'clean' says that the cited sources carry recorded statements and a "
        "cited sentence restates one, not that a statement was checked."
    )
    expected = {
        ("needs_review", True): (
            "Evidence state of the subtask: needs_review (the evidence-depth check "
            "of the supported statements is not met), confidence 6/10 (ceiling 6: "
            f"none of the supported statements counts as cross-checked). {basis} "
            "Name it as an open point, do not cite it as evidence."
        ),
        ("clean", False): (
            f"Evidence state of the subtask: clean, confidence 6/10. {basis} {clean_means}"
        ),
        ("clean", True): (
            "Evidence state of the subtask: clean, confidence 6/10 (ceiling 6: "
            "none of the supported statements counts as cross-checked). "
            f"{basis} {clean_means}"
        ),
    }[(status, capped)]
    assert any(
        expected in str(message.get("content")) for message in final_turn
    ), [str(message)[-700:] for message in final_turn]


def test_a_follow_up_turn_keeps_the_citations_of_the_previous_answer(
    monkeypatch,
):
    """A follow-up in the same session answered from the history cites
    the previous answer's sources; a citation check that knows only this
    run's own ledger marks every such label "[unbelegt: W…]". The
    session's retained references are therefore registered as known
    evidence before the first turn, labels preserved.

    Mutation: dropping the registration marks [W1] unsupported again.
    """
    import asyncio

    llm = ScriptedToolLLM(
        [
            _text_turn("Der Markt waechst."),
            _text_turn("Kurz: Der Markt waechst weiter [W1]."),
        ]
    )
    client = make_client(monkeypatch, llm)
    store = client.container.agent_control_service.store  # type: ignore[attr-defined]

    def submit(question: str) -> str:
        response = client.post(
            "/v1/runs",
            json={
                "question": question,
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "session_id": "sess-follow",
            },
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})
        return run_id

    with client:
        previous = submit("Wie entwickelt sich der Markt?")
        # The earlier turn's deliverable retained one cited source.
        asyncio.run(
            store.upsert_artifact(
                run_id=previous,
                kind="deliverable",
                session_id="sess-follow",
                title="Marktnotiz",
                status="ready",
                content_markdown="Der Markt waechst [W1].",
                payload={},
                refs=[
                    {
                        "label": "W1",
                        "url": "https://example.org/markt",
                        "title": "Marktbericht",
                    }
                ],
                updated_by="agent",
                artifact_id="art_prev_note",
            )
        )
        run_id = submit("Und wie geht es weiter?")
        result = client.get(f"/v1/runs/{run_id}/result").json()
        assert "[W1]" in result["answer"]
        assert "unbelegt" not in result["answer"]
        assert [r["url"] for r in result["references"]] == ["https://example.org/markt"]
        assert result["references"][0]["label"] == "W1"


def test_an_uncited_follow_up_lists_only_what_its_own_run_gathered(monkeypatch):
    """Turn 2 of a session researches and answers without a citation label.

    The run knows the session's earlier references, so their labels stay
    citable; they are not its sources. The regression: the uncited answer
    listed the whole ledger, the earlier turn's references included. A
    reference the earlier turn left counts once this run finds it again.
    """
    import asyncio

    found_again = "https://www.bafin.de/SharedDocs/Tests/quelle.html"
    llm = ScriptedToolLLM(
        [
            _text_turn("Der Markt waechst."),
            _tool_turn(
                "call_research2",
                "run_web_research",
                {"question": "Marktlage Klimaanlagen 2026"},
            ),
            _text_turn("Kurz: weiter so."),
        ]
    )
    client = make_client(monkeypatch, llm)
    store = client.container.agent_control_service.store  # type: ignore[attr-defined]

    def submit(question: str) -> str:
        response = client.post(
            "/v1/runs",
            json={
                "question": question,
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "session_id": "sess-uncited",
                "tool_directives": ["web_research"],
            },
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})
        return run_id

    with client:
        previous = submit("Wie entwickelt sich der Markt?")
        # What the earlier turn retained: two references in its ledger.
        asyncio.run(
            store.upsert_artifact(
                run_id=previous,
                kind="evidence_bundle",
                session_id=None,
                title="Kernel evidence",
                status="ready",
                content_markdown="",
                payload={"schema_version": 1, "web_search_ledger": {}},
                refs=[
                    {"label": "W1", "url": found_again, "title": "Primaerquelle"},
                    {
                        "label": "W2",
                        "url": "https://example.org/nur-im-ersten-zug",
                        "title": "Nur im ersten Zug",
                    },
                ],
                updated_by="agent",
                artifact_id=f"art_{previous[-12:]}_evidence",
            )
        )
        run_id = submit("Und wie geht es weiter?")
        result = client.get(f"/v1/runs/{run_id}/result").json()
        ledger, _ = asyncio.run(
            store.get_artifact(run_id, f"art_{run_id[-12:]}_evidence")
        )

    assert result["answer"] == "Kurz: weiter so."
    # The probe sees the earlier reference in this run's ledger: an empty
    # list below would otherwise prove nothing.
    assert "https://example.org/nur-im-ersten-zug" in [
        reference.get("url") for reference in ledger.refs
    ]
    assert [reference["url"] for reference in result["references"]] == [found_again]


def test_gruendlich_kernel_delegates_research_and_no_mission(
    monkeypatch,
):
    """The middle rung delegates research children that inherit its Stufe.
    The retired mission is neither a tool nor a batch mode: a call of the
    tool is a visible error, and a batch with a ``deep_mission``
    assignment is refused as a whole (fail-closed, nothing dispatched)."""
    llm = ScriptedToolLLM(
        [
            _tool_turn(
                "call_mission",
                "run_deep_mission",
                {"assignment": "Alles zu KI dieser Woche"},
            ),
            _tool_turn(
                "call_batch_mixed",
                "delegate_batch",
                {
                    "assignments": [
                        {"objective": "Strang A untersuchen", "mode": "research"},
                        {"objective": "Strang B als Mission", "mode": "deep_mission"},
                    ]
                },
            ),
            _tool_turn(
                "call_batch_research",
                "delegate_batch",
                {
                    "assignments": [
                        {"objective": "Strang A untersuchen", "mode": "research"},
                    ]
                },
            ),
            _text_turn("Antwort aus dem Recherche-Kind."),
        ]
    )
    client = make_client(monkeypatch, llm)
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Welche Neuigkeiten gibt es zu KI?",
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "session_id": "sess-ladder",
                "agent_overrides": {"tier": "gruendlich"},
            },
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})

        children = client.get(f"/v1/runs/{run_id}/children").json()["data"]
        assert [(c["mode"], c["origin_key"], c["status"]) for c in children] == [
            ("research", "call_batch_research:0", "completed")
        ]
        assert children[0]["agent_overrides"]["tier"] == "gruendlich"

        def tool_reply(call_index: int) -> str:
            replies = [
                m
                for m in llm.chat_calls[call_index]["messages"]
                if m.get("role") == "tool"
            ]
            return str(replies[-1]["content"])

        assert "run_deep_mission is not a valid tool" in tool_reply(1)
        mixed = tool_reply(2)
        assert mixed.startswith("Tool error (subtask.assignment_invalid): assignment 2: ")
        assert "(research | knowledge)" in mixed
        assert "Kindbericht zu: Strang A untersuchen" in tool_reply(3)


def test_schnell_kernel_writes_a_canvas_when_the_user_asks_for_a_file(
    monkeypatch,
):
    """``write_canvas`` is never tier-blocked: the fastest Stufe still
    produces a document when the user asks for one."""
    llm = ScriptedToolLLM(
        [
            _tool_turn(
                "call_canvas",
                "write_canvas",
                {
                    "title": "Kurznotiz",
                    "content_markdown": "# Kurznotiz\n\nDrei Punkte.",
                    "deliverable_kind": "email",
                },
            ),
            _text_turn("Die Datei 'Kurznotiz' liegt im Canvas."),
        ]
    )
    client = make_client(monkeypatch, llm)
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Schreib mir das als Datei in den Canvas.",
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "session_id": "sess-schnell-file",
                "agent_overrides": {"tier": "schnell"},
            },
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})
        reply = str(
            [
                m
                for m in llm.chat_calls[1]["messages"]
                if m.get("role") == "tool"
            ][0]["content"]
        )
        assert "Tool blocked" not in reply
        assert "artifact_id" in reply
        events = client.get(f"/v1/runs/{run_id}/events?format=json").json()["data"]
        created = [
            e for e in events if e["type"] == "inqtrix.agent.artifact.created"
        ]
        deliverables = [
            e["data"].get("title")
            for e in created
            if e["data"].get("kind") == "deliverable"
        ]
        assert deliverables == ["Kurznotiz"]


@pytest.mark.parametrize("bulk", [False, True])
def test_child_report_names_a_partial_evidence_coverage(monkeypatch, bulk):
    """A research child whose evidence budget left sources unevaluated tells
    the kernel so in its report and on the transcript line — as a gap to
    name, never as 'no sources found' that would justify a second child."""

    def partial_child_graph(question: str, **kwargs: Any) -> dict[str, Any]:
        result = fake_child_graph(question, **kwargs)
        if bulk:
            result["answer"] += "\n\n" + "Unveraenderter Detailkontext. " * 500
            result["result_state"]["answer"] = result["answer"]
        result["result_state"].update(
            {
                "final_confidence": 7,
                "evidence_contract_status": "clean",
                "rendered_evidence_record_count": 16,
                "omitted_evidence_record_count": 21,
                "omitted_evidence_by_query": [
                    {"query_id": "q1", "query": "A", "omitted": 12, "rendered": 0},
                    {"query_id": "q2", "query": "B", "omitted": 5, "rendered": 4},
                    {"query_id": "q3", "query": "C", "omitted": 4, "rendered": 6},
                ],
            }
        )
        return result

    llm = ScriptedToolLLM(
        [
            _tool_turn("call_partial", "run_web_research", {"question": "Frage"}),
            _text_turn("Antwort mit benannter Luecke."),
        ]
    )
    client = make_client(monkeypatch, llm)
    monkeypatch.setattr(web_research_module, "run_web_graph", partial_child_graph)
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Recherche bitte.",
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "tool_directives": ["web_research"],
            },
        )
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})
        events = client.get(f"/v1/runs/{run_id}/events?format=json").json()
    final_turn = llm.chat_calls[-1]["messages"]
    contents = [
        str(message.get("content", ""))
        for message in final_turn
        if isinstance(message, dict) and message.get("role") == "tool"
    ]
    if bulk:
        assert any("The complete tool result is above. Retained original:" in content for content in contents)
    assert any(
        "Coverage of the subtask: partially evaluated (21 citable sources from 3 searches not evaluated)"
        in content
        and "do not read it as 'no sources found'" in content
        for content in contents
    ), [content for content in contents if "subtask" in content]
    narration = [
        e for e in (events.get("data") or events if isinstance(events, dict) else events)
        if isinstance(e, dict) and str(e.get("type", "")).endswith("narration")
        and str((e.get("payload") or e.get("data") or {}).get("narration_id", "")).startswith("n-child-")
    ]
    assert narration, "the kernel narrates every finished child"
    lines = [e.get("payload") or e.get("data") or {} for e in narration]
    # The transcript line names the gap by its code; the desk words it in
    # the line's language, while the model's note above carries the counts.
    assert [(line["template_key"], line["params"]["coverage"]) for line in lines] == [
        ("kernel_child_finished", "partial")
    ]


def test_child_report_merges_only_the_references_the_child_cited(monkeypatch):
    """A source the child examined but did not cite (``cited: False``) stays
    in the child's report; it must not reach the parent as grounded
    evidence."""

    def examined_child_graph(question: str, **kwargs: Any) -> dict[str, Any]:
        result = fake_child_graph(question, **kwargs)
        cited = dict(result["result_state"]["report_references"][0], cited=True)
        result["result_state"]["report_references"] = [
            cited,
            {
                "label": "E2",
                "url": "https://example.org/examined",
                "title": "Nur gesichtet",
                "tier": "mainstream",
                "cited": False,
            },
        ]
        return result

    llm = ScriptedToolLLM(
        [
            _tool_turn("call_cited", "run_web_research", {"question": "Frage"}),
            _text_turn("Antwort."),
        ]
    )
    client = make_client(monkeypatch, llm)
    monkeypatch.setattr(web_research_module, "run_web_graph", examined_child_graph)
    with client:
        response = client.post(
            "/v1/runs",
            json={
                "question": "Recherche bitte.",
                "mode": "agent_kernel",
                "autonomy": "autonomous",
                "tool_directives": ["web_research"],
            },
        )
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})
        result = client.get(f"/v1/runs/{run_id}/result").json()
    assert [reference["url"] for reference in result["references"]] == [
        "https://www.bafin.de/SharedDocs/Tests/quelle.html"
    ]
    tool_replies = [
        m for m in llm.chat_calls[1]["messages"] if m.get("role") == "tool"
    ]
    assert "example.org/examined" not in tool_replies[0]["content"]


def _child_store() -> Any:
    from inqtrix.runs.memory_store import RunStore

    return RunStore(max_concurrent=1, max_queue_size=4, completed_ttl_seconds=30, event_buffer_size=20)


def _submit_child(store: Any, body: Any) -> str:
    from tests._run_bodies import on_lane

    return store.submit(
        mode="research", workflow_contract=1, question="Marktlage", stack_name="default", work=on_lane(body)
    )["run_id"]


def _wait_row(store: Any, run_id: str, status: str) -> None:
    deadline = time.time() + 10
    while store.get(run_id)["status"] != status:
        assert time.time() < deadline, f"run {run_id} never reached {status}"
        time.sleep(0.02)


def _cancel_reasons(store: Any, run_id: str) -> list[str]:
    """The reasons on the run's cancelled event: the case reads the end it names."""
    from inqtrix.harness.contracts.events import RUN_CANCELLED_EVENT

    return [event["data"]["reason"] for event in store.events_snapshot(run_id) if event["type"] == RUN_CANCELLED_EVENT]


def _report_on(store: Any, child_id: str, *, batched: bool = False) -> str:
    """The kernel's tool reply on the child: of ``run_web_research``, or of the one slot of ``delegate_batch``."""
    from inqtrix.agents.control_memory import MemoryAgentControlStore
    from inqtrix.agents.kernel.deps import KernelDeps
    from inqtrix.agents.kernel.projections.children import delegate_text, web_research_text
    from inqtrix.harness.builtins import DelegateOutput, DelegateSlot, WebResearchOutput

    deps = KernelDeps(
        run_id="run_parent", control=MemoryAgentControlStore(), platform=None, llm=None, model="m",
        reasoning_effort=None, timeout=1, run_service=SimpleNamespace(run_store=store),
    )
    if batched:
        slot = DelegateSlot(workflow_id="research", child_run_id=child_id)
        text, _ = run_on_configured_loop(delegate_text(deps, DelegateOutput(slots=[slot])))
        return text.removeprefix("## Subtask 1\n")
    text, _ = run_on_configured_loop(web_research_text(deps, WebResearchOutput(child_run_id=child_id)))
    return text


def _stopped_while_running(store: Any) -> str:
    def until_stopped(handle: Any) -> None:
        assert handle.cancel_event.wait(timeout=10)
        handle.cancel("client_requested_cancel")

    child_id = _submit_child(store, until_stopped)
    _wait_row(store, child_id, "running")
    store.cancel_tree(child_id)
    return child_id


def _stopped_while_queued(store: Any) -> str:
    import threading

    release = threading.Event()
    _wait_row(store, _submit_child(store, lambda handle: release.wait(10)), "running")
    child_id = _submit_child(store, lambda handle: None)
    try:
        store.cancel_tree(child_id)
    finally:
        release.set()
    return child_id


def _stopped_while_waiting(store: Any) -> str:
    from inqtrix.runs.records import RunStatus

    child_id = _submit_child(store, lambda handle: handle.wait(RunStatus.WAITING_FOR_INPUT))
    _wait_row(store, child_id, "waiting_for_input")
    store.cancel_tree(child_id)
    return child_id


@pytest.mark.parametrize("batched", [False, True], ids=["run_web_research", "delegate_batch"])
@pytest.mark.parametrize(
    ("stop", "reason"),
    [
        (_stopped_while_running, "client_requested_cancel"),
        (_stopped_while_queued, "cancelled_before_start"),
        (_stopped_while_waiting, "cancelled_while_waiting"),
    ],
    ids=["running", "queued", "waiting"],
)
def test_a_child_the_user_stopped_is_researched_again_only_on_request(stop, reason, batched):
    """The user stopped the child on its row (the run's own cancel, whatever state it found the child in).

    The reply says so and leaves a new research to the user, as the reply of ``run_web_research`` and as the
    slot of ``delegate_batch``: the stop is the user's answer, not a gap to close on the agent's own.
    """
    store = _child_store()
    child_id = stop(store)
    _wait_row(store, child_id, "cancelled")

    assert _cancel_reasons(store, child_id) == [reason]
    assert _report_on(store, child_id, batched=batched) == (
        "The user stopped the subtask (research). No partial result is available. Do not research its "
        "topic again unless the user asks for it: answer with the gap and offer to research it."
    )


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        ("cancelled", "cancelled_by_admin"),
        ("cancelled", "parent_cancelled"),
        ("cancelled", "parent_failed"),
        ("cancelled", "session_deleting"),
        ("cancelled", "children_timeout"),
        ("cancelled", "approval_timeout"),
        ("cancelled", "workflow_contract_changed"),
        ("failed", "token_budget_exceeded"),
        ("failed", "run_timeout"),
    ],
)
def test_every_other_end_of_a_child_keeps_its_reply(status, reason):
    """An end the system made (an admin, the parent run, a deleted session, an expired wait, a changed contract,
    the budget, the time limit) is no stop of the user: the reply keeps its words; the run's end names its reason."""
    store = _child_store()

    def end(handle: Any) -> None:
        if status == "failed":
            handle.fail("The child ended.", error_type=reason)
        else:
            handle.cancel(reason)

    child_id = _submit_child(store, end)
    _wait_row(store, child_id, status)

    assert _cancel_reasons(store, child_id) == ([reason] if status == "cancelled" else [])
    ended = "was cancelled: cancelled" if status == "cancelled" else f"failed: {reason}"
    assert _report_on(store, child_id) == (
        f"The subtask (research) {ended}. No partial result is available. Take the gap into account in the answer."
    )


def test_research_can_finish_within_the_shared_token_ceiling(monkeypatch):
    from tests.contract._app import metered_llm, record_model_attempt

    monkeypatch.setenv("INQTRIX_QUOTA_MAX_TOKENS_PER_RUN", "900000")
    llm = ScriptedToolLLM([
        _tool_turn("study", "run_web_research", {"question": "Marktlage?"}),
        _text_turn("Antwort nach der Recherche."),
    ])
    client = make_client(monkeypatch, metered_llm(llm))

    def research(question, **kwargs):
        for _ in range(6):
            record_model_attempt(25_000, 500, purpose="claim_extract")
        record_model_attempt(10_000, 2_000)
        return fake_child_graph(question, **kwargs)

    monkeypatch.setattr(web_research_module, "run_web_graph", research)
    with client:
        response = client.post("/v1/runs", json={
            "question": "Analysiere die Marktlage.", "mode": "agent_kernel", "autonomy": "autonomous",
            "agent_overrides": {"tier": "gruendlich"}, "tool_directives": ["web_research"],
        })
        assert response.status_code == 202
        rid = response.json()["run_id"]
        wait_status(client, rid, {"completed"})
        child, = client.get(f"/v1/runs/{rid}/children").json()["data"]
        assert child["status"] == "completed", child.get("error")
        assert child["agent_overrides"]["report_profile"] == "compact"
        assert "Kindbericht" in str(llm.chat_calls[-1]["messages"])
        account = client.container.run_store.budget_accounts[rid]
        assert account.limits.run_token_ceiling == 900_000
        assert account.measured_usage == {"prompt_tokens": 160_020, "completion_tokens": 5_010}


def test_run_trace_and_export_count_the_child_once_after_resume(monkeypatch, recording):
    from inqtrix.observability import semconv
    from tests.contract._app import metered_llm, record_model_attempt

    llm = ScriptedToolLLM([
        _tool_turn("call_one", "run_web_research", {"question": "Marktlage?"}),
        _text_turn("Antwort nach der Recherche."),
    ])
    client = make_client(monkeypatch, metered_llm(llm))

    def research(question, **kwargs):
        record_model_attempt(11, 7)
        return fake_child_graph(question, **kwargs)

    monkeypatch.setattr(web_research_module, "run_web_graph", research)
    with client:
        response = client.post("/v1/runs", json={
            "question": "Analysiere die Marktlage.", "mode": "agent_kernel", "autonomy": "autonomous",
            "session_id": "sess-budget", "tool_directives": ["web_research"],
        })
        assert response.status_code == 202
        rid = response.json()["run_id"]
        wait_status(client, rid, {"completed"})
        result = client.get(f"/v1/runs/{rid}/result").json()
        account = client.container.run_store.budget_accounts[rid]
    assert account.children_started == 1 and account.last_settlement.llm_tokens == 15
    assert account.measured_usage == {"prompt_tokens": 31, "completion_tokens": 17}
    assert result["usage"] == {**account.measured_usage, "total_tokens": 48, "scope": "run"}
    spans = [s for s in recording.get_finished_spans() if s.name == "inqtrix.run"]
    roots = [s for s in spans if s.attributes[semconv.INQTRIX_RUN_ID] == rid]
    assert len(roots) == 2
    assert roots[-1].attributes["langfuse.trace.metadata.usage_prompt_tokens"] == 31
    assert roots[-1].attributes["langfuse.trace.metadata.usage_completion_tokens"] == 17
    assert all("langfuse.trace.metadata.usage_prompt_tokens" not in s.attributes for s in spans if s not in roots)
