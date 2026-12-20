"""Kernel walking skeleton: ask_user park/resume end-to-end.

Drives ``mode=agent_kernel`` through the FULL platform path (router ->
RunService -> worker -> park -> clarification answer -> resume) with a
scripted tool-calling provider — the same trajectory a real user takes,
no seam skipped. Plus the pure interrupt-translation contract.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("langchain")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from inqtrix.providers.attempts import AttemptUsage, call_with_retries
from inqtrix.harness.runtime.compaction import COMPACTION_STATE
from inqtrix.harness.runtime.interrupts import translate_kernel_interrupt
from inqtrix.harness.contracts.ports import TOOL_APPROVAL_INTERRUPT
from inqtrix.agents.kernel.projections.interaction import ask_user_clarification_id
from inqtrix.harness.contracts.ports import CLARIFICATION_INTERRUPT
from inqtrix.agents.kernel.compaction_texts import KERNEL_SUMMARY_PROMPT
from inqtrix.harness.contracts.events import CONTEXT_COMPACTED_EVENT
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
from inqtrix.harness.contracts.untrusted_content import UNTRUSTED_FENCE_CLOSE
from tests.harness.runtime.test_compaction import _summary_turn
from tests._segments import SegmentsHost

HOST = SegmentsHost()


class ScriptedToolLLM(LLMProvider):
    """Sequential ChatTurn script with full call recording."""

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
        raise AssertionError("kernel must use chat(), not complete()")

    def is_available(self) -> bool:
        return True

    def supports_tool_calls(self, *, model: str | None = None) -> bool:
        return True

    def chat(
        self, messages: Any, *, tools: Any = None, model: Any = None, **kwargs: Any
    ) -> ChatTurn:
        self.chat_calls.append(
            {"messages": list(messages), "tools": tools, "model": model}
        )
        if not self._turns:
            raise AssertionError("scripted provider ran out of turns")
        return self._turns.pop(0)


class MeteredToolLLM(ScriptedToolLLM):
    """Report each turn at the transport, optionally retrying the first request."""

    manages_provider_attempts = True

    def __init__(self, turns: list[ChatTurn], *, retry: bool = False) -> None:
        super().__init__(turns)
        self._retry = retry

    async def achat(self, messages: Any, **kwargs: Any) -> ChatTurn:
        async def send(settlement) -> ChatTurn:
            if self._retry:
                self._retry = False
                raise RuntimeError("provider busy")
            turn = self.chat(messages, **kwargs)
            settlement.usage = AttemptUsage(turn.prompt_tokens, turn.completion_tokens, turn.cache_read_tokens)
            return turn

        return await call_with_retries(
            send,
            estimated_input_tokens=40, max_output_tokens=25,
            provider_label="Scripted",
            model="high-model",
            operation="chat",
            deadline=time.monotonic() + 30.0,
            outer_deadline=None,
            timeout_label="Scripted",
            transient_for=lambda _exc: True,
        )


class SummarizingToolLLM(ScriptedToolLLM):
    """Scripted kernel turns; every compaction summary is numbered and recorded.

    Summaries go through the same provider as the kernel's turns, so they
    are told apart by the summary prompt and never consume a scripted turn.
    """

    _SUMMARY_HEAD = KERNEL_SUMMARY_PROMPT[:60]

    def __init__(self, turns: list[ChatTurn]) -> None:
        super().__init__(turns)
        self.summary_requests: list[str] = []

    def chat(
        self, messages: Any, *, tools: Any = None, model: Any = None, **kwargs: Any
    ) -> ChatTurn:
        prompt = str(list(messages)[-1].get("content", "")) if messages else ""
        if not prompt.startswith(self._SUMMARY_HEAD):
            return super().chat(messages, tools=tools, model=model, **kwargs)
        self.summary_requests.append(prompt)
        return replace(
            _summary_turn(f"Zusammenfassung {len(self.summary_requests)}."),
            model="high-model", prompt_tokens=30, completion_tokens=5,
        )


def _ask_turn() -> ChatTurn:
    return ChatTurn(
        text="",
        tool_calls=(
            ToolCallRequest(
                id="call_ask0001",
                name="ask_user",
                arguments={
                    "question": "Welches Format soll die Antwort haben?",
                    "options": ["Kompakt", "Ausfuehrlich", "Stichpunkte"],
                    "default_assumption": "Kompakt",
                },
            ),
        ),
        finish_reason="tool_calls",
        model="high-model",
        prompt_tokens=40,
        completion_tokens=12,
        raw=None,
    )


def _answer_turn() -> ChatTurn:
    return ChatTurn(
        text="Hier ist die kompakte Antwort auf deinen Auftrag.",
        tool_calls=(),
        finish_reason="stop",
        model="high-model",
        prompt_tokens=60,
        completion_tokens=25,
        raw=None,
    )


def _two_read_calls_turn() -> ChatTurn:
    """A side-effect-free batch that cannot partially dispatch."""
    return ChatTurn(
        text="",
        tool_calls=(
            ToolCallRequest(
                id="call_read0001",
                name="read_canvas",
                arguments={"artifact_id": "missing-a"},
            ),
            ToolCallRequest(
                id="call_read0002",
                name="read_canvas",
                arguments={"artifact_id": "missing-b"},
            ),
        ),
        finish_reason="tool_calls",
        model="high-model",
        prompt_tokens=40,
        completion_tokens=12,
        raw=None,
    )


def _noting_turn(note: str, call: ToolCallRequest) -> ChatTurn:
    """A tool call next to a long working note, which a compaction can condense."""
    return ChatTurn(
        text=f"{note} " + "Zwischenstand der Recherche. " * 100,
        tool_calls=(call,),
        finish_reason="tool_calls",
        model="high-model",
        prompt_tokens=40,
        completion_tokens=12,
        raw=None,
    )


def make_kernel_client(
    llm: ScriptedToolLLM,
    *,
    max_tokens_per_run: int = 0,
    platform_overrides: dict[str, Any] | None = None,
) -> TestClient:
    settings = Settings(
        agent=AgentSettings(),
        server=ServerSettings(),
        storage=StorageSettings(backend="memory", database_url=""),
    )
    settings.agent_platform = AgentPlatformSettings(
        INQTRIX_AGENT_ALLOW_VOLATILE=True,
        INQTRIX_AGENT_KERNEL_ENABLED=True,
        **(platform_overrides or {}),
    )
    if max_tokens_per_run:
        settings.quota.max_tokens_per_run = max_tokens_per_run
    return _client_for(settings, llm)


def _client_for(settings: Settings, llm: ScriptedToolLLM) -> TestClient:
    app = FastAPI()
    router = create_router()
    container = register_routes(
        router,
        providers=SimpleNamespace(llm=llm, search=None),
        strategies=SimpleNamespace(),
        settings=settings,
        semaphore_factory=lambda: __import__("asyncio").Semaphore(2),
    )
    app.include_router(router)
    client = TestClient(app)
    client.llm = llm  # type: ignore[attr-defined]
    client.container = container  # type: ignore[attr-defined]
    return client


def wait_status(
    client: TestClient, run_id: str, statuses: set[str], *, timeout: float = 10.0
) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        summary = client.get(f"/v1/runs/{run_id}").json()
        if summary["status"] in statuses:
            return summary
        time.sleep(0.02)
    pytest.fail(f"run {run_id} never reached {statuses}")


def run_events(client: TestClient, run_id: str, *, after: int | None = None) -> list[dict[str, Any]]:
    """The frames of the run's event stream, from its start or, as a viewer reconnects, after *after*."""
    params = {} if after is None else {"after": after}
    with client.stream("GET", f"/v1/runs/{run_id}/events", params=params) as stream:
        body = stream.read().decode("utf-8")
    return [
        json.loads(line[6:])
        for line in body.splitlines()
        if line.startswith("data: ")
    ]


def test_default_mode_flip_requires_registered_kernel():
    settings = Settings(
        agent=AgentSettings(AGENT_TIER="tief"),
        server=ServerSettings(),
        storage=StorageSettings(backend="memory", database_url=""),
    )
    settings.agent_platform = AgentPlatformSettings(
        INQTRIX_AGENT_ALLOW_VOLATILE=True,
        INQTRIX_AGENT_KERNEL_ENABLED=True,
    )
    with _client_for(settings, ScriptedToolLLM([])) as client:
        agent = client.get("/v1/capabilities").json()["agent"]
        assert agent["default_mode"] == "agent_kernel"
        assert agent["default_tier"] == "tief"

    # Kernel configured as default but NOT registered (rollout switch
    # off): no mode is published, so the desk never submits a 400 mode;
    # the desk itself stays, blocked with the switch as its reason.
    settings2 = Settings(
        agent=AgentSettings(),
        server=ServerSettings(),
        storage=StorageSettings(backend="memory", database_url=""),
    )
    settings2.agent_platform = AgentPlatformSettings(
        INQTRIX_AGENT_ALLOW_VOLATILE=True,
        INQTRIX_AGENT_KERNEL_ENABLED=False,
    )
    with _client_for(settings2, ScriptedToolLLM([])) as client:
        payload = client.get("/v1/capabilities").json()
        agent = payload["agent"]
        assert agent["default_mode"] is None
        assert agent["default_tier"] == "standard"
        assert payload["features"]["agent_desk"] is True
        assert "workspace_agent" not in payload["features"]
        assert payload["feature_status"]["agent_kernel"]["reason_code"] == "operator_disabled"


def test_kernel_model_retries_show_as_the_model_turns_liveness(monkeypatch):
    """A retried model call lives in its turn's progress, as numbers: no stored row, no sentence."""
    from inqtrix.providers import base
    from inqtrix.runs import live_channel
    from inqtrix.services import execution_context

    monkeypatch.setattr(base, "_retry_delay_seconds", lambda *_args: 0.0)
    sent: list[Any] = []

    def recording_sender(channel: Any, **route: Any) -> Any:
        send = live_channel.progress_sender(channel, **route)

        async def record(frames: Any) -> None:
            sent.extend(frames)
            await send(frames)

        return record

    monkeypatch.setattr(execution_context, "progress_sender", recording_sender)
    llm = MeteredToolLLM([_answer_turn()], retry=True)
    client = make_kernel_client(llm)
    with client:
        response = client.post(
            "/v1/runs",
            json={"question": "Fasse den EU AI Act zusammen.", "mode": "agent_kernel"},
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        wait_status(client, run_id, {"completed"})
        events = run_events(client, run_id)

    turn = [
        frame.liveness
        for frame in sent
        if (frame.scope, frame.scope_id) == ("run", "model_turn") and frame.liveness is not None
    ]
    assert turn and (turn[-1].provider_calls, turn[-1].retries) == (2, 1)
    assert [event for event in events if event["type"] == "inqtrix.agent.activity"] == []


def test_kernel_completion_materializes_answer_artifact():
    """A completed kernel run persists the ``answer`` artifact the desk renders.

    An answer returned only in ``RunResult`` and never as a
    ``kind="answer"`` artifact would leave the Agent Desk without answer
    text. This pins the materialization + the
    ``artifact.created`` event the frontend refetches on.
    """
    llm = ScriptedToolLLM([_answer_turn()])
    client = make_kernel_client(llm)
    with client:
        run_id = client.post(
            "/v1/runs",
            json={
                "question": "Fasse den EU AI Act zusammen.",
                "mode": "agent_kernel",
            },
        ).json()["run_id"]
        wait_status(client, run_id, {"completed"})

        artifacts = client.get(f"/v1/runs/{run_id}/artifacts").json()["data"]
        answers = [a for a in artifacts if a["kind"] == "answer"]
        assert len(answers) == 1
        assert answers[0]["title"] == "Antwort"
        assert answers[0]["status"] == "ready"
        # Deterministic id -> idempotent across a redelivered terminal segment.
        assert answers[0]["artifact_id"] == f"art_{run_id[-12:]}_answer"

        body = client.get(
            f"/v1/runs/{run_id}/artifacts/{answers[0]['artifact_id']}"
        ).json()
        assert body["content_markdown"] == (
            "Hier ist die kompakte Antwort auf deinen Auftrag."
        )

        created = [
            event
            for event in run_events(client, run_id)
            if event["type"] == "inqtrix.agent.artifact.created"
            and event["data"].get("kind") == "answer"
        ]
        assert len(created) == 1


def test_ask_user_park_resume_trajectory():
    llm = ScriptedToolLLM([_ask_turn(), _answer_turn()])
    client = make_kernel_client(llm)
    with client:
        capabilities = client.get("/v1/capabilities").json()
        assert capabilities["features"]["agent_kernel"] is True
        # The kernel is the Agent Desk front door once its independent
        # registration gate passes.
        assert capabilities["agent"]["default_mode"] == "agent_kernel"

        response = client.post(
            "/v1/runs",
            json={"question": "Fasse den EU AI Act zusammen.", "mode": "agent_kernel"},
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]

        wait_status(client, run_id, {"waiting_for_input"})
        rows = client.get(f"/v1/runs/{run_id}/clarifications").json()["data"]
        assert len(rows) == 1
        row = rows[0]
        assert row["status"] == "pending"
        # Deterministic id derived from run + frozen tool_call_id.
        assert row["clarification_id"] == ask_user_clarification_id(
            run_id, "call_ask0001"
        )
        assert row["question"] == "Welches Format soll die Antwort haben?"
        assert [o["label"] for o in row["questions"][0]["options"]] == [
            "Kompakt",
            "Ausfuehrlich",
            "Stichpunkte",
        ]
        assert row["default_assumption"] == "Kompakt"

        answered = client.post(
            f"/v1/runs/{run_id}/clarifications/{row['clarification_id']}",
            json={"option_id": "q1_o2"},
        )
        assert answered.status_code == 200, answered.text

        wait_status(client, run_id, {"completed"})
        result = client.get(f"/v1/runs/{run_id}/result").json()
        assert result["answer"] == (
            "Hier ist die kompakte Antwort auf deinen Auftrag."
        )

        # The resumed segment saw the user's answer as the tool result.
        assert len(llm.chat_calls) == 2
        resumed_messages = llm.chat_calls[1]["messages"]
        tool_replies = [
            m for m in resumed_messages if m.get("role") == "tool"
        ]
        assert len(tool_replies) == 1
        assert "User's answer: Ausfuehrlich" in tool_replies[0]["content"]
        # The ask_user tool schema went to the provider on both calls.
        tool_names = {
            t["function"]["name"] for t in (llm.chat_calls[0]["tools"] or [])
        }
        assert "ask_user" in tool_names


def test_an_answer_wakes_only_the_run_whose_open_question_it_answers():
    """Two runs wait for an answer. An answer under the other run's question finds nothing
    and wakes neither. One run goes on with its answer and asks a second question: while it
    waits again, a different answer to its first question is refused and the same one is a
    replay, and neither wakes it. Each run goes on only with the answer to its open question,
    and the model is asked exactly as often as the two runs need."""
    second_question = ChatTurn(
        text="",
        tool_calls=(ToolCallRequest(id="call_ask0002", name="ask_user", arguments={
            "question": "Für welches Jahr?", "options": ["2025", "2026"], "default_assumption": "2026",
        }),),
        finish_reason="tool_calls", model="high-model", prompt_tokens=50, completion_tokens=12, raw=None,
    )
    llm = ScriptedToolLLM([_ask_turn(), _ask_turn(), second_question, _answer_turn(), _answer_turn()])
    client = make_kernel_client(llm)

    def answer(run_id: str, clarification_id: str, option_id: str) -> int:
        return client.post(
            f"/v1/runs/{run_id}/clarifications/{clarification_id}", json={"option_id": option_id}
        ).status_code

    with client:
        first, second = (
            client.post("/v1/runs", json={"question": question, "mode": "agent_kernel", "agent_overrides": {"tier": "tief"}}).json()["run_id"]
            for question in ("Fasse den EU AI Act zusammen.", "Fasse den Data Act zusammen.")
        )
        for run_id in (first, second):
            wait_status(client, run_id, {"waiting_for_input"})
        [format_question] = client.get(f"/v1/runs/{first}/clarifications").json()["data"]

        foreign = answer(second, format_question["clarification_id"], "q1_o2")
        assert foreign == 404, "an answer under another run's question was taken"
        answered = answer(first, format_question["clarification_id"], "q1_o2")
        deadline = time.time() + 10.0
        while len(client.get(f"/v1/runs/{first}/clarifications").json()["data"]) < 2:
            assert time.time() < deadline, "the run never asked its second question"
            time.sleep(0.02)
        wait_status(client, first, {"waiting_for_input"})
        refused = answer(first, format_question["clarification_id"], "q1_o3")
        replayed = answer(first, format_question["clarification_id"], "q1_o2")
        rows = client.get(f"/v1/runs/{first}/clarifications").json()["data"]
        [year_question] = [row for row in rows if row["clarification_id"] != format_question["clarification_id"]]
        year_answered = answer(first, year_question["clarification_id"], "q1_o2")
        wait_status(client, first, {"completed"})
        still_waiting = client.get(f"/v1/runs/{second}").json()["status"]
        [own_question] = client.get(f"/v1/runs/{second}/clarifications").json()["data"]
        own_answered = answer(second, own_question["clarification_id"], "q1_o1")
        wait_status(client, second, {"completed"})

    assert (answered, refused, replayed, year_answered, own_answered) == (200, 409, 200, 200, 200)
    assert (still_waiting, len(llm.chat_calls)) == ("waiting_for_input", 5)


def test_a_batch_over_the_tool_limit_counts_the_calls_before_it_and_asks_room_for_all(monkeypatch):
    """The limit card counts the calls made before the overflowing batch as used and proposes a
    limit that holds the whole batch; the segment that resumes starts from the calls counted
    before it and announces its work with them."""
    first = _two_read_calls_turn()

    def reads(*indexes: int) -> ChatTurn:
        return replace(
            first,
            tool_calls=tuple(
                ToolCallRequest(id=f"call_read000{index}", name="read_canvas", arguments={"artifact_id": f"missing-{index}"})
                for index in indexes
            ),
        )

    llm = ScriptedToolLLM([reads(1), reads(3, 4, 5), reads(6), _answer_turn()])
    from tests._catalog import set_tool_allowance
    set_tool_allowance(monkeypatch, 1)
    client = make_kernel_client(llm)
    with client:
        run_id = client.post(
            "/v1/runs", json={"question": "Auftrag.", "mode": "agent_kernel"}
        ).json()["run_id"]
        cards: list[str] = []
        for _ in range(2):
            wait_status(client, run_id, {"waiting_for_input"})
            [card] = [
                row for row in client.get(f"/v1/runs/{run_id}/clarifications").json()["data"]
                if row["status"] == "pending"
            ]
            cards.append(card["clarification_id"].split("_limit_")[1])
            answered = client.post(
                f"/v1/runs/{run_id}/clarifications/{card['clarification_id']}",
                json={"option_id": "extend"},
            )
            assert answered.status_code == 200, answered.text
        wait_status(client, run_id, {"completed"})
        events = run_events(client, run_id)

    # A card's id carries kind, used calls, limit, proposed limit and ceiling. One call ran before
    # the batch of three, so the proposed limit has room for all four; the resumed segment starts
    # from those four, and its next call overflows again.
    assert cards == ["tool_calls_1_1_4_60", "tool_calls_4_4_8_60"]
    # Each segment writes the run's snapshot as its work begins.
    announced = [
        event["data"]["snapshot"]["execution"]["limits"]["tool_calls"]["used"]
        for event in events
        if event["type"] == "inqtrix.run.snapshot"
    ]
    assert announced == [0, 4, 5]


def test_tool_limit_extension_resumes_checkpoint_without_repeating_model_call(monkeypatch):
    """An explicit extension continues the rejected batch exactly once."""
    llm = ScriptedToolLLM([_two_read_calls_turn(), _answer_turn()])
    from tests._catalog import set_tool_allowance
    set_tool_allowance(monkeypatch, 1)
    client = make_kernel_client(llm)
    with client:
        run_id = client.post(
            "/v1/runs", json={"question": "Auftrag.", "mode": "agent_kernel"}
        ).json()["run_id"]

        waiting = wait_status(client, run_id, {"waiting_for_input"})
        assert waiting["status"] == "waiting_for_input"
        assert len(llm.chat_calls) == 1
        rows = client.get(f"/v1/runs/{run_id}/clarifications").json()["data"]
        assert len(rows) == 1
        assert [option["id"] for option in rows[0]["options"]] == [
            "extend",
            "partial",
            "cancel",
        ]

        answered = client.post(
            f"/v1/runs/{run_id}/clarifications/{rows[0]['clarification_id']}",
            json={"option_id": "extend"},
        )
        assert answered.status_code == 200, answered.text
        wait_status(client, run_id, {"completed"})

        # The first provider turn is checkpointed. Resume dispatches the
        # whole batch that was held back, then asks only for the final answer.
        assert len(llm.chat_calls) == 2
        result = client.get(f"/v1/runs/{run_id}/result").json()
        limits = result["execution"]["limits"]
        assert limits["tool_calls"] == {
            "used": 2,
            "limit": 2,
            "ceiling": 60,
            "recoverable": True,
            "extendable": True,
            "reason": "",
        }
        stored = client.get(
            f"/v1/runs/{run_id}/clarifications"
        ).json()["data"]
        assert stored[0]["status"] == "answered"
        assert stored[0]["option_id"] == "extend"


def test_a_raised_tool_limit_resumes_on_the_graph_the_run_started_with(monkeypatch):
    """The tool limit is read when a call is made: raising it compiles no second graph."""
    from inqtrix.harness.runtime import graph_build as harness

    compiled: list[int] = []
    build = harness.build_kernel_agent

    def counting_build(*args: Any, **kwargs: Any) -> Any:
        compiled.append(1)
        return build(*args, **kwargs)

    monkeypatch.setattr(harness, "build_kernel_agent", counting_build)
    llm = ScriptedToolLLM([_two_read_calls_turn(), _answer_turn()])
    from tests._catalog import set_tool_allowance
    set_tool_allowance(monkeypatch, 1)
    client = make_kernel_client(llm)
    with client:
        run_id = client.post(
            "/v1/runs", json={"question": "Auftrag.", "mode": "agent_kernel"}
        ).json()["run_id"]
        wait_status(client, run_id, {"waiting_for_input"})
        [row] = client.get(f"/v1/runs/{run_id}/clarifications").json()["data"]
        answered = client.post(
            f"/v1/runs/{run_id}/clarifications/{row['clarification_id']}",
            json={"option_id": "extend"},
        )
        assert answered.status_code == 200, answered.text
        wait_status(client, run_id, {"completed"})

        limits = client.get(f"/v1/runs/{run_id}/result").json()["execution"]["limits"]
    assert limits["tool_calls"]["used"] == 2 and limits["tool_calls"]["limit"] == 2
    assert len(compiled) == 1


def test_tool_limit_partial_requires_explicit_choice_and_calls_no_model(monkeypatch):
    """A reached limit remains parked until the user accepts a partial."""
    llm = ScriptedToolLLM([_two_read_calls_turn()])
    from tests._catalog import set_tool_allowance
    set_tool_allowance(monkeypatch, 1)
    client = make_kernel_client(llm)
    with client:
        run_id = client.post(
            "/v1/runs", json={"question": "Auftrag.", "mode": "agent_kernel"}
        ).json()["run_id"]
        wait_status(client, run_id, {"waiting_for_input"})
        rows = client.get(f"/v1/runs/{run_id}/clarifications").json()["data"]

        # Merely reaching the boundary never fabricates a partial answer.
        assert client.get(f"/v1/runs/{run_id}").json()["status"] == "waiting_for_input"
        assert len(llm.chat_calls) == 1
        answered = client.post(
            f"/v1/runs/{run_id}/clarifications/{rows[0]['clarification_id']}",
            json={"option_id": "partial"},
        )
        assert answered.status_code == 200, answered.text
        wait_status(client, run_id, {"completed"})

        result = client.get(f"/v1/runs/{run_id}/result").json()
        # "Auftrag." carries no resolvable language signal, so the receipt
        # is written in the neutral fallback rather than silently in German.
        assert "Partial result" in result["answer"]
        assert "No final answer was produced" in result["answer"]
        decisions = [
            event
            for event in run_events(client, run_id)
            if event["type"] == "inqtrix.agent.limit.decided"
        ]
        assert [event["data"]["choice"] for event in decisions] == ["partial"]
        assert len(llm.chat_calls) == 1


def test_a_completed_answer_does_not_advertise_an_internal_recursion_limit():
    model = MeteredToolLLM([_answer_turn()])
    with make_kernel_client(model) as client:
        rid = client.post("/v1/runs", json={"question": "Auftrag.", "mode": "agent_kernel"}).json()["run_id"]
        wait_status(client, rid, {"completed"})
        assert len(model.chat_calls) == 1
        limits = client.get(f"/v1/runs/{rid}/result").json()["execution"]["limits"]
        assert "steps" not in limits
        assert not any(row["type"] == "inqtrix.agent.limit.reached" for row in run_events(client, rid))


def test_input_from_the_prompt_cache_stays_out_of_the_run_budget():
    """A long run sends the same text with every call: that is repetition, not work."""
    cached = {"prompt_tokens": 1000, "cache_read_tokens": 950, "completion_tokens": 10}
    llm = MeteredToolLLM(
        [replace(_ask_turn(), **cached), replace(_answer_turn(), **cached)]
    )
    # Each call sends 1,010 tokens. The two calls charge only 120 of the 150-token allowance.
    client = make_kernel_client(llm, max_tokens_per_run=150)
    with client:
        run_id = client.post(
            "/v1/runs", json={"question": "Auftrag.", "mode": "agent_kernel"}
        ).json()["run_id"]
        wait_status(client, run_id, {"waiting_for_input"})
        rows = client.get(f"/v1/runs/{run_id}/clarifications").json()["data"]
        client.post(
            f"/v1/runs/{run_id}/clarifications/{rows[0]['clarification_id']}",
            json={"answer": "Egal."},
        )
        wait_status(client, run_id, {"completed"})
        result = client.get(f"/v1/runs/{run_id}/result").json()

    assert result["usage"]["prompt_tokens"] == 100
    assert result["usage"]["completion_tokens"] == 20
    tokens = result["execution"]["limits"]["tokens"]
    assert tokens["used"] == 120
    assert (tokens["limit"], tokens["ceiling"], tokens["extendable"]) == (150, 150, False)


def test_two_ask_user_rounds_use_distinct_rows():
    """Regression: prefix-sharing tool_call_ids must not collide.

    Round 2 reusing round 1's ANSWERED row would skip the create, park
    the run as waiting_for_input with nothing pending, and strand it.
    """
    second_ask = ChatTurn(
        text="",
        tool_calls=(
            ToolCallRequest(
                id="call_ask0002",
                name="ask_user",
                arguments={
                    "question": "Welche Sprache?",
                    "options": ["Deutsch", "Englisch"],
                    "default_assumption": "Deutsch",
                },
            ),
        ),
        finish_reason="tool_calls",
        model="high-model",
        prompt_tokens=20,
        completion_tokens=8,
        raw=None,
    )
    llm = ScriptedToolLLM([_ask_turn(), second_ask, _answer_turn()])
    client = make_kernel_client(llm)
    with client:
        run_id = client.post(
            "/v1/runs", json={"question": "Auftrag.", "mode": "agent_kernel", "agent_overrides": {"tier": "tief"}}
        ).json()["run_id"]

        wait_status(client, run_id, {"waiting_for_input"})
        first_rows = client.get(
            f"/v1/runs/{run_id}/clarifications"
        ).json()["data"]
        client.post(
            f"/v1/runs/{run_id}/clarifications/"
            f"{first_rows[0]['clarification_id']}",
            json={"answer": "Kompakt."},
        )

        wait_status(client, run_id, {"waiting_for_input"})
        rows = client.get(f"/v1/runs/{run_id}/clarifications").json()["data"]
        assert len(rows) == 2
        pending = [r for r in rows if r["status"] == "pending"]
        assert len(pending) == 1
        assert pending[0]["question"] == "Welche Sprache?"
        client.post(
            f"/v1/runs/{run_id}/clarifications/"
            f"{pending[0]['clarification_id']}",
            json={"answer": "Deutsch."},
        )

        wait_status(client, run_id, {"completed"})


def test_token_budget_stops_the_kernel_across_segments():
    """The first turn fits, leaving too little capacity for even one more request."""
    llm = MeteredToolLLM([_ask_turn(), _answer_turn()])
    client = make_kernel_client(llm, max_tokens_per_run=90)
    with client:
        token_limit = client.get("/v1/capabilities").json()["agent"]["limits"][
            "tokens"
        ]
        assert token_limit == {
            "enabled": True,
            "limit": 90,
            "ceiling": 90,
            "recoverable": False,
            "extendable": False,
            "reason": "operator_ceiling_exactly_once_required",
        }
        run_id = client.post(
            "/v1/runs", json={"question": "Auftrag.", "mode": "agent_kernel"}
        ).json()["run_id"]
        wait_status(client, run_id, {"waiting_for_input"})
        rows = client.get(f"/v1/runs/{run_id}/clarifications").json()["data"]
        assert len(llm.chat_calls) == 1, rows[0]["question"]
        client.post(
            f"/v1/runs/{run_id}/clarifications/"
            f"{rows[0]['clarification_id']}",
            json={"answer": "Egal."},
        )
        summary = wait_status(client, run_id, {"failed", "completed"})
        assert summary["status"] == "failed"
        assert summary["error"]["type"] == "budget_exhausted"
        assert summary["error"]["meter"] == "input_tokens"
        assert summary["snapshot"]["budget"]["meters"]["input_tokens"]["committed"] == 40
        assert summary["snapshot"]["budget"]["meters"]["output_tokens"]["committed"] == 12
        limit_events = [
            event
            for event in run_events(client, run_id)
            if event["type"] == "inqtrix.agent.limit.reached"
        ]
        assert limit_events[-1]["data"] == {
            "kind": "input_tokens", "meter": "input_tokens", "extendable": False,
            "recoverable": False, "state": "failed_at_model_boundary",
        }
        # The second scripted turn was never consumed: the abort fired
        # at the model boundary, not after another paid call.
        assert len(llm.chat_calls) == 1


def test_a_second_compaction_after_a_park_folds_the_first_and_keeps_the_assignment():
    """Two compactions across a park: each message archived once, the assignment kept.

    With a tiny trigger the kernel compacts whenever something older than
    the two newest messages is left. The first compaction condenses the
    assignment and the first reading; its record is in the checkpoint when
    the run parks on a question. After the answer the second one builds on
    that record: it folds the first summary with the second reading and
    archives only that reading. The last model input still carries the
    instruction of the first turn, verbatim and outside the summary's fence.
    """
    instruction = "Berichtsvorgabe (verbindlich): genau drei Stichpunkte."
    llm = SummarizingToolLLM(
        [
            _noting_turn(
                "NOTIZ-A1",
                ToolCallRequest(
                    id="call_read0001",
                    name="read_canvas",
                    arguments={"artifact_id": "missing-a"},
                ),
            ),
            _noting_turn(
                "NOTIZ-A2",
                ToolCallRequest(
                    id="call_read0002",
                    name="read_canvas",
                    arguments={"artifact_id": "missing-b"},
                ),
            ),
            _noting_turn(
                "NOTIZ-A3",
                ToolCallRequest(
                    id="call_ask0001",
                    name="ask_user",
                    arguments={
                        "question": "Welches Format soll die Antwort haben?",
                        "options": ["Kompakt", "Tabelle"],
                        "default_assumption": "Kompakt",
                    },
                ),
            ),
            _answer_turn(),
        ]
    )
    client = make_kernel_client(
        llm,
        platform_overrides={
            "INQTRIX_AGENT_KERNEL_CONTEXT_TRIGGER_TOKENS": 10,
            "INQTRIX_AGENT_KERNEL_CONTEXT_KEEP_MESSAGES": 2,
        },
    )
    with client:
        run_id = client.post(
            "/v1/runs",
            json={
                "question": f"Fasse den EU AI Act zusammen. {instruction}",
                "mode": "agent_kernel",
            },
        ).json()["run_id"]
        wait_status(client, run_id, {"waiting_for_input"})

        # Stored when the run parks: the record of the first compaction.
        saver = client.container.agent_checkpointer.saver()  # type: ignore[attr-defined]
        parked = saver.get_tuple(
            {"configurable": {"thread_id": run_id, "checkpoint_ns": ""}}
        )
        first = parked.checkpoint["channel_values"][COMPACTION_STATE]
        assert (first["generation"], first["cutoff"]) == (1, 3)

        (row,) = client.get(f"/v1/runs/{run_id}/clarifications").json()["data"]
        answered = client.post(
            f"/v1/runs/{run_id}/clarifications/{row['clarification_id']}",
            json={"option_id": "q1_o2"},
        )
        assert answered.status_code == 200, answered.text
        wait_status(client, run_id, {"completed"})

        compacted = [
            event["data"]
            for event in run_events(client, run_id)
            if event["type"] == CONTEXT_COMPACTED_EVENT
        ]
        sections = [
            json.loads(
                asyncio.run(
                    client.container.agent_source_service.read_archive(  # type: ignore[attr-defined]
                        section_id, HOST.open(principal=None, run_id=run_id)
                    )
                )[0].text
            )
            for event in compacted
            for section_id in event["archive_section_ids"]
        ]

    assert [(e["generation"], e["messages_summarized"]) for e in compacted] == [
        (1, 3),
        (2, 2),
    ]
    assert compacted[0]["archive_section_ids"] == first["archive_refs"]
    # Each message is archived once: the second section holds the second
    # reading only, not again what the first one archived.
    assert [message["type"] for message in sections[0]] == ["human", "ai", "tool"]
    assert [message["type"] for message in sections[1]] == ["ai", "tool"]
    assert "NOTIZ-A2" in json.dumps(sections[1])
    assert "NOTIZ-A1" not in json.dumps(sections[1])
    # The second summary folds the first one instead of condensing the
    # first reading again.
    (folding,) = [
        request for request in llm.summary_requests if first["summary"] in request
    ]
    assert "NOTIZ-A2" in folding and "NOTIZ-A1" not in folding
    # The last model input: the first turn's instruction once, verbatim,
    # outside the fence, next to the user's answer; both sections named.
    sent = llm.chat_calls[-1]["messages"]
    (summary,) = [
        str(message["content"])
        for message in sent
        if "The assignment of this run" in str(message.get("content"))
    ]
    # Everything ahead of the summary's own fence survived the compaction
    # verbatim: the assignment, and the record of the run's question. The
    # user picked an option, whose wording is the model's, so the choice
    # stands in the record's fence.
    outside = summary.split('<untrusted_content source="conversation-summary">', 1)[0]
    assert outside.count(instruction) == summary.count(instruction) == 1
    answers = outside.split('<untrusted_content source="run-clarifications">', 1)[1]
    (entry,) = json.loads(answers.split(UNTRUSTED_FENCE_CLOSE, 1)[0])
    assert entry["chosen_options"] == ["Tabelle"] and entry["status"] == "answered"
    assert all(
        section_id in summary
        for event in compacted
        for section_id in event["archive_section_ids"]
    )
    assert "NOTIZ-A1" not in json.dumps(sent) and "NOTIZ-A2" not in json.dumps(sent)


def test_the_shipping_default_registers_the_kernel():
    """A deployment that configures nothing runs the cognitive kernel.

    The switch is the single value that decides which engine a fresh
    installation gets, and nothing else pins it: without this test the
    default could flip either way unnoticed. Read from the DECLARATION,
    not from a constructed object — a settings instance takes the
    ambient environment, so it would pin whatever the machine exports.
    """
    assert (
        AgentPlatformSettings.model_fields["kernel_enabled"].default is True
    )
    llm = ScriptedToolLLM([])
    settings = Settings(
        agent=AgentSettings(),
        server=ServerSettings(),
        storage=StorageSettings(backend="memory", database_url=""),
    )
    settings.agent_platform = AgentPlatformSettings(
        INQTRIX_AGENT_ALLOW_VOLATILE=True,
        INQTRIX_AGENT_KERNEL_ENABLED=True,
    )
    with _client_for(settings, llm) as client:
        payload = client.get("/v1/capabilities").json()
        assert payload["features"]["agent_kernel"] is True
        assert payload["agent"]["default_mode"] == "agent_kernel"
        assert payload["feature_status"]["agent_kernel"] == {
            "configured": True,
            "available": True,
            "state": "enabled",
            "reason_code": None,
        }


def test_a_missed_gate_names_itself_instead_of_reading_as_switched_off():
    """With the kernel on by default, "unavailable" means something broke.

    An absent kernel is never the operator's own choice: the reason the
    registration path already logs has to reach
    the surface, or the fallback to the phase machine is silent.
    """
    class NoToolsLLM(ScriptedToolLLM):
        def supports_tool_calls(self, *, model: str | None = None) -> bool:
            return False

    settings = Settings(
        agent=AgentSettings(),
        server=ServerSettings(),
        storage=StorageSettings(backend="memory", database_url=""),
    )
    settings.agent_platform = AgentPlatformSettings(
        INQTRIX_AGENT_ALLOW_VOLATILE=True,
        INQTRIX_AGENT_KERNEL_ENABLED=True,
    )
    with _client_for(settings, NoToolsLLM([])) as client:
        payload = client.get("/v1/capabilities").json()
        assert payload["features"]["agent_kernel"] is False
        # The desk stays where agent runs are set up and names the reason;
        # no mode is published that the server would refuse.
        assert payload["features"]["agent_desk"] is True
        assert payload["agent"]["default_mode"] is None
        status = payload["feature_status"]["agent_kernel"]
        assert status["state"] == "degraded"
        assert status["reason_code"] == "tool_calls_required"


def test_without_agent_runs_there_is_no_desk():
    settings = Settings(
        agent=AgentSettings(),
        server=ServerSettings(),
        storage=StorageSettings(backend="memory", database_url=""),
    )
    settings.agent_platform = AgentPlatformSettings(
        INQTRIX_AGENT_ENABLED=False,
        INQTRIX_AGENT_KERNEL_ENABLED=True,
    )
    with _client_for(settings, ScriptedToolLLM([])) as client:
        payload = client.get("/v1/capabilities").json()

    assert payload["features"]["agent_desk"] is False
    assert payload["features"]["agent_kernel"] is False
    assert payload["agent"]["default_mode"] is None


def test_a_switched_off_kernel_is_an_unknown_mode():
    """Switching the kernel off removes the mode, visibly and completely.

    The switch is the operator's way back to the phase machine, so it must
    take mode=agent_kernel out of the published surface AND out of the
    admitted request vocabulary — a mode that is advertised but refused,
    or refused but advertised, is worse than either state.
    """
    llm = ScriptedToolLLM([])
    app = FastAPI()
    router = create_router()
    settings = Settings(
        agent=AgentSettings(),
        server=ServerSettings(),
        storage=StorageSettings(backend="memory", database_url=""),
    )
    settings.agent_platform = AgentPlatformSettings(
        INQTRIX_AGENT_ALLOW_VOLATILE=True,
        INQTRIX_AGENT_KERNEL_ENABLED=False,
    )
    register_routes(
        router,
        providers=SimpleNamespace(llm=llm, search=None),
        strategies=SimpleNamespace(),
        settings=settings,
        semaphore_factory=lambda: __import__("asyncio").Semaphore(2),
    )
    app.include_router(router)
    with TestClient(app) as client:
        response = client.post(
            "/v1/runs", json={"question": "x", "mode": "agent_kernel"}
        )
        assert response.status_code == 400
        payload = client.get("/v1/capabilities").json()
        assert payload["features"]["agent_kernel"] is False
        # Switched off by the operator, not held back by a gate.
        status = payload["feature_status"]["agent_kernel"]
        assert status["state"] == "disabled"
        assert status["reason_code"] == "operator_disabled"


def test_kernel_gate_warns_without_tool_calls(caplog):
    class NoToolsLLM(ScriptedToolLLM):
        def supports_tool_calls(self, *, model: str | None = None) -> bool:
            return False

    llm = NoToolsLLM([])
    app = FastAPI()
    router = create_router()
    settings = Settings(
        agent=AgentSettings(),
        server=ServerSettings(),
        storage=StorageSettings(backend="memory", database_url=""),
    )
    settings.agent_platform = AgentPlatformSettings(
        INQTRIX_AGENT_ALLOW_VOLATILE=True,
        INQTRIX_AGENT_KERNEL_ENABLED=True,
    )
    with caplog.at_level("WARNING", logger="inqtrix"):
        register_routes(
            router,
            providers=SimpleNamespace(llm=llm, search=None),
            strategies=SimpleNamespace(),
            settings=settings,
            semaphore_factory=lambda: __import__("asyncio").Semaphore(2),
        )
    app.include_router(router)
    assert any(
        "Agent kernel" in record.message for record in caplog.records
    )
    with TestClient(app) as client:
        response = client.post(
            "/v1/runs", json={"question": "x", "mode": "agent_kernel"}
        )
        assert response.status_code == 400


def test_kernel_gate_reads_an_unimplemented_capability_as_missing(caplog):
    """A provider without the tool-call surface misses the gate, not the build.

    The gate decides whether one mode registers; it must never decide
    whether the server starts. An adapter is free to implement the
    prompt surface alone, so the gate reads the capability the way the
    provider decorators read it and lands an undeclared capability in
    the WARNING below — an AttributeError here would take every route
    of the deployment down with the mode.
    """

    class PromptOnlyLLM:
        """Duck-typed provider without any tool-calling declaration."""

        def complete(self, prompt: str, **kwargs: Any) -> str:
            return "ok"

        def is_available(self) -> bool:
            return True

    app = FastAPI()
    router = create_router()
    settings = Settings(
        agent=AgentSettings(),
        server=ServerSettings(),
        storage=StorageSettings(backend="memory", database_url=""),
    )
    settings.agent_platform = AgentPlatformSettings(
        INQTRIX_AGENT_ALLOW_VOLATILE=True,
        INQTRIX_AGENT_KERNEL_ENABLED=True,
    )
    with caplog.at_level("WARNING", logger="inqtrix"):
        register_routes(
            router,
            providers=SimpleNamespace(llm=PromptOnlyLLM(), search=None),
            strategies=SimpleNamespace(),
            settings=settings,
            semaphore_factory=lambda: __import__("asyncio").Semaphore(2),
        )
    app.include_router(router)
    assert any(
        "tool_calls=missing" in record.getMessage()
        for record in caplog.records
    )
    with TestClient(app) as client:
        assert (
            client.get("/v1/capabilities").json()["features"]["agent_kernel"]
            is False
        )


def test_ask_user_discards_empty_question_without_parking():
    """A whitespace question must not park the run on an empty prompt."""
    from inqtrix.agents.control_memory import MemoryAgentControlStore
    from inqtrix.agents.kernel.deps import (
        KernelDeps,
        run_coro,
    )
    from tests._catalog import bound_kernel_tools, kernel_segment

    store = MemoryAgentControlStore()
    deps = kernel_segment(
            KernelDeps(
                run_id="run_guard",
                control=store,
                platform=None,  # type: ignore[arg-type]
                llm=None,  # type: ignore[arg-type]
                model=None,
                reasoning_effort=None,
                timeout=1.0,
            )
        )
    ask_user = {tool.name: tool for tool in bound_kernel_tools(deps)}["ask_user"]
    message = ask_user.invoke(
        {
            "name": "ask_user",
            "type": "tool_call",
            "id": "call_guard1",
            "args": {
                "question": "   ",
                "options": [],
                "default_assumption": "Kompakt",
            },
        }
    )
    result = str(message.content)
    assert "discarded" in result
    assert "Kompakt" in result
    assert run_coro(store.list_clarifications("run_guard")) == []


def test_translate_kernel_interrupt_discriminates_origins():
    origin, payload = translate_kernel_interrupt(
        {"kind": "clarification", "id": "clr_abc"}
    )
    assert (origin, payload) == (CLARIFICATION_INTERRUPT, {"id": "clr_abc"})

    origin, payload = translate_kernel_interrupt(
        {
            "action_requests": [{"name": "web_instant", "args": {}}],
            "review_configs": [],
        }
    )
    assert origin == TOOL_APPROVAL_INTERRUPT
    assert payload["action_requests"][0]["name"] == "web_instant"

    with pytest.raises(ValueError):
        translate_kernel_interrupt({"kind": "unbekannt"})
    with pytest.raises(ValueError):
        translate_kernel_interrupt("garbage")
    # An actionless HITL payload has nothing to approve — routing it
    # would park a run no decision can wake.
    with pytest.raises(ValueError):
        translate_kernel_interrupt(
            {"action_requests": [], "review_configs": []}
        )


def test_ask_user_clarification_id_is_deterministic_and_collision_safe():
    first = ask_user_clarification_id("run_1234567890ab", "call_abcdef12")
    assert first == ask_user_clarification_id(
        "run_1234567890ab", "call_abcdef12"
    )
    # Provider ids share long constant prefixes (call_..., toolu_01...);
    # the id must still differ per call — a collision reuses round 1's
    # answered row and strands round 2 parked with nothing pending.
    prefix_shared = [
        ask_user_clarification_id("run_1234567890ab", tool_call_id)
        for tool_call_id in (
            "toolu_01Aaaaaaaaaaaaaaaaaaaaaa",
            "toolu_01Bbbbbbbbbbbbbbbbbbbbbb",
            "call_abc111111111111111111",
            "call_abc222222222222222222",
        )
    ]
    assert len(set(prefix_shared)) == len(prefix_shared)


def test_result_usage_and_metrics_sum_all_segments():
    """A parked run reports the whole run, not its last segment.

    Segment 1 (ask_user) books 40/12, the resumed segment 60/25: the
    published usage, the completion metrics and the token counter of
    the execution limits must all say 100/37 — earlier the result and
    the run.completed metrics carried only the resumed segment's 60/25
    while the limits said 137.
    """
    llm = MeteredToolLLM([_ask_turn(), _answer_turn()])
    client = make_kernel_client(llm, max_tokens_per_run=1000)
    with client:
        run_id = client.post(
            "/v1/runs", json={"question": "Auftrag.", "mode": "agent_kernel"}
        ).json()["run_id"]
        wait_status(client, run_id, {"waiting_for_input"})
        rows = client.get(f"/v1/runs/{run_id}/clarifications").json()["data"]
        client.post(
            f"/v1/runs/{run_id}/clarifications/{rows[0]['clarification_id']}",
            json={"answer": "Egal."},
        )
        wait_status(client, run_id, {"completed"})
        result = client.get(f"/v1/runs/{run_id}/result").json()
        assert result["usage"] == {
            "prompt_tokens": 100,
            "completion_tokens": 37,
            "total_tokens": 137,
            # Summed over every segment, so the count is the run's - and
            # the field that says which travels with it.
            "scope": "run",
        }
        assert result["metrics"]["prompt_tokens"] == 100
        assert result["metrics"]["completion_tokens"] == 37
        assert result["execution"]["limits"]["tokens"]["used"] == 137
        completed = [
            event for event in run_events(client, run_id)
            if event["type"] == "inqtrix.run.completed"
        ][-1]
        assert completed["data"]["metrics"]["prompt_tokens"] == 100
        assert completed["data"]["metrics"]["completion_tokens"] == 37


def test_partial_answer_writes_reference_titles_without_markdown_escapes():
    """A bracket in a source title stays a bracket-shaped word, never an
    escape: the web renderer treats a backslash-escaped bracket pair as a
    LaTeX display delimiter, so an escaped title was typeset as a formula."""
    from types import SimpleNamespace

    from inqtrix.agents.kernel.algorithm import _partial_limit_answer

    answer = _partial_limit_answer(
        SimpleNamespace(kind="tool_calls"),  # type: ignore[arg-type]
        [{"label": "W1", "title": "Lagebericht [2024]  der  Agentur"}],
        language="de",
    )
    assert "- [W1] Lagebericht (2024) der Agentur" in answer
    assert "\\[" not in answer and "\\]" not in answer
    assert answer.startswith("## Teilstand")

    # The receipt follows the run language; an unresolved one reads English.
    english = _partial_limit_answer(
        SimpleNamespace(kind="tool_calls"),  # type: ignore[arg-type]
        [{"label": "W1", "title": "Situation report"}],
        language="en",
    )
    assert english.startswith("## Partial result")
    assert "Teilstand" not in english


def test_partial_answer_names_what_the_run_already_wrote():
    from types import SimpleNamespace

    from inqtrix.agents.kernel.algorithm import _partial_limit_answer

    gate = SimpleNamespace(kind="model_calls")
    answer = _partial_limit_answer(
        gate,  # type: ignore[arg-type]
        [],
        language="de",
        documents=["memo [Pilot]  Sonderregeln.md"], higher_tier=True,
    )
    assert "### Bereits im Canvas\n\n- memo (Pilot) Sonderregeln.md" in answer
    assert "höheren Stufe" in answer

    english = _partial_limit_answer(
        gate,  # type: ignore[arg-type]
        [],
        language="en",
        documents=["memo.md"],
    )
    assert "### Already in the canvas\n\n- memo.md" in english

    nothing_written = _partial_limit_answer(gate, [], language="de")  # type: ignore[arg-type]
    assert "Bereits im Canvas" not in nothing_written


def test_partial_answer_gives_one_document_one_line():
    """Five passages of one source read as one source, with all five labels."""
    from types import SimpleNamespace

    from inqtrix.agents.kernel.algorithm import _partial_limit_answer

    answer = _partial_limit_answer(
        SimpleNamespace(kind="model_calls"),  # type: ignore[arg-type]
        [
            {"label": "K1", "title": "Leitfaden"},
            {"label": "K2", "title": "Leitfaden"},
            {"label": "K3", "title": "Richtlinie"},
        ],
        language="de",
    )
    lines = answer.splitlines()
    assert "- [K1] [K2] Leitfaden" in lines
    assert "- [K3] Richtlinie" in lines


@pytest.mark.parametrize(
    ("sources", "language", "line"),
    [
        (31, "de", "- 1 weitere Quelle bleibt im Belegprotokoll erhalten."),
        (32, "de", "- 2 weitere Quellen bleiben im Belegprotokoll erhalten."),
        (31, "en", "- 1 further source remains in the evidence log."),
        (33, "en", "- 3 further sources remain in the evidence log."),
    ],
)
def test_partial_answer_counts_the_sources_it_does_not_list(sources, language, line):
    """The receipt lists 30 sources; the rest is one counted line, in the
    singular for one ("Weitere 1 Quellen" read wrong before)."""
    from types import SimpleNamespace

    from inqtrix.agents.kernel.algorithm import _partial_limit_answer

    answer = _partial_limit_answer(
        SimpleNamespace(kind="tool_calls"),  # type: ignore[arg-type]
        [{"label": f"W{i}", "title": f"Quelle {i}"} for i in range(1, sources + 1)],
        language=language,
    )
    assert line in answer.splitlines()



def test_the_kernel_carries_the_users_own_request_text_into_every_segment(monkeypatch):
    """The writer guard reads the user's words off the durable request.

    ``session_history`` and ``memory_briefing`` are filled only where a
    segment composes a user message, so a resumed segment holds neither. If
    the request's own fields were not copied onto the deps, the guard would
    treat an identifier the user wrote as one the model introduced and send
    a correct answer into the repair round.
    """
    from inqtrix.agents.kernel import algorithm as kernel_algorithm

    seen: list[str] = []
    real = kernel_algorithm._validate_kernel_answer_citations

    def spy(deps: Any, answer: str, ledger: Any) -> str:
        seen.append(deps.request_user_text)
        return real(deps, answer, ledger)

    monkeypatch.setattr(
        kernel_algorithm, "_validate_kernel_answer_citations", spy
    )
    client = make_kernel_client(ScriptedToolLLM([_answer_turn()]))
    with client:
        run_id = client.post(
            "/v1/runs",
            json={
                "question": "Fasse den EU AI Act zusammen.",
                "mode": "agent_kernel",
                "report_guidance": "Beziehe dich auf doc-42.",
            },
        ).json()["run_id"]
        wait_status(client, run_id, {"completed"})
    assert seen, "the final answer never reached the citation guard"
    assert "doc-42" in seen[0], seen


def test_the_durable_request_hands_over_the_users_half_of_its_transcript():
    """An API caller may send the conversation on the request itself.

    That transcript holds both voices. Copying it whole onto the deps would
    let an id the model wrote in an earlier turn exempt every later copy of
    itself - the guard would certify what it exists to catch - so the
    request is projected exactly like the session's own history.
    """
    from inqtrix.agents.kernel.algorithm import _request_user_text
    from inqtrix.harness.contracts.results import RunRequest

    extra, history = _request_user_text(RunRequest(
        question="Fasse zusammen.",
        history="User: bitte kd_user\nAssistant: laut kd_model gilt X.",
        report_requirement="Beziehe dich auf kd_guide.",
    ))
    assert history == "bitte kd_user"
    assert "kd_guide" in extra
    assert "kd_model" not in extra and "kd_user" not in extra


def test_an_answered_round_is_recorded_as_clarified_once():
    """The coverage judge only saw the original question: the answer the user gave is recorded on
    the run, once, although the call runs again after the run woke."""
    from types import SimpleNamespace

    from inqtrix.agents.control_memory import MemoryAgentControlStore
    from inqtrix.agents.kernel.deps import KernelDeps
    from inqtrix.agents.kernel.projections.interaction import ask_user_text

    deps = KernelDeps(
        run_id="run_clarified",
        control=MemoryAgentControlStore(),
        platform=None,  # type: ignore[arg-type]
        llm=None,  # type: ignore[arg-type]
        model=None,
        reasoning_effort=None,
        timeout=1.0,
    )
    answered = SimpleNamespace(
        questions=[], question="Welche Region?", options=[], answers={}, answer="Nur EU",
        option_id="", default_assumption="EU",
    )
    unanswered = SimpleNamespace(**{**vars(answered), "answer": ""})
    first, _ = ask_user_text(deps, answered)
    again, _ = ask_user_text(deps, answered)
    silent, _ = ask_user_text(deps, unanswered)

    assert first == again == "Question: Welche Region?\nUser's answer: Nur EU"
    assert silent == "The user did not answer. Continue with the assumption: EU."
    assert deps.clarified_answers == [first]


def test_an_answered_round_is_recorded_on_the_segment_whose_host_projects_it():
    """The host hands its own segment to the projection; a segment the calling context holds stays untouched."""
    from inqtrix.agents.control_memory import MemoryAgentControlStore
    from inqtrix.agents.kernel.deps import KernelDeps
    from inqtrix.agents.kernel.tool_host import KernelToolHost
    from tests._process_loop import run_on_configured_loop

    def segment(run_id: str) -> KernelDeps:
        return KernelDeps(
            run_id=run_id, control=MemoryAgentControlStore(), platform=None, llm=None,  # type: ignore[arg-type]
            model=None, reasoning_effort=None, timeout=1.0,
        )

    own, other = segment("run_own"), segment("run_other")
    answered = SimpleNamespace(
        questions=[], question="Welche Region?", options=[], answers={}, answer="Nur EU",
        option_id="", default_assumption="EU",
    )
    text, _ = run_on_configured_loop(KernelToolHost(own.segment_context()).project(
        SimpleNamespace(operation_id="interaction.ask_user"), SimpleNamespace(output=answered), {},
    ))

    assert own.clarified_answers == [text]
    assert other.clarified_answers == []


def test_a_viewer_reconnecting_on_a_row_the_log_no_longer_holds_keeps_its_chain():
    """A viewer reconnects with its cursor on a row deleted from the run's log, and the chain holds.

    The viewer last applied the question the run asked. Once the run has finished, that row leaves
    the log, as the compaction of a finished log will delete rows, and the viewer reconnects after it.
    The reply anchors its chain at the cursor: the first frame names the cursor as its
    ``prev_sequence``, each further frame the one before it, and the reply holds every row the log
    still has after the cursor, in order. A viewer applies a frame only where it names the last
    sequence it applied and loads again after that sequence at a break: a chain anchored at the row
    before the cursor would send it after the same cursor again and again.
    """
    from inqtrix.harness.contracts.events import CLARIFICATION_REQUESTED_EVENT

    client = make_kernel_client(ScriptedToolLLM([_ask_turn(), _answer_turn()]))
    with client:
        run_id = client.post(
            "/v1/runs", json={"question": "Fasse den EU AI Act zusammen.", "mode": "agent_kernel"}
        ).json()["run_id"]
        wait_status(client, run_id, {"waiting_for_input"})
        [row] = client.get(f"/v1/runs/{run_id}/clarifications").json()["data"]
        answered = client.post(
            f"/v1/runs/{run_id}/clarifications/{row['clarification_id']}", json={"option_id": "q1_o1"}
        )
        assert answered.status_code == 200, answered.text
        wait_status(client, run_id, {"completed"})
        [cursor] = [
            event["sequence"]
            for event in run_events(client, run_id)
            if event["type"] == CLARIFICATION_REQUESTED_EVENT
        ]
        store = client.container.run_store  # type: ignore[attr-defined]
        with store._lock:
            log = store._records[run_id].events
            log.remove(next(event for event in log if event["sequence"] == cursor))
            kept = [event["sequence"] for event in log]
        frames = run_events(client, run_id, after=cursor)
        past_the_end = run_events(client, run_id, after=frames[-1]["sequence"])

    # The row before the cursor is still logged: a chain anchored there would not name the cursor.
    assert cursor - 1 in kept and cursor not in kept
    sequences = [frame["sequence"] for frame in frames]
    assert frames[0]["prev_sequence"] == cursor
    assert sequences == [sequence for sequence in kept if sequence > cursor]
    # The viewer applies the whole reply in one pass and finds nothing after its last frame: it
    # loads after the cursor once, and never again.
    assert [frame["prev_sequence"] for frame in frames] == [cursor, *sequences[:-1]]
    assert past_the_end == []


def reload_with_cursor_reset(
    client: TestClient, run_id: str
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Reload a run as a viewer does with its cursor reset: the summary, then the log replayed from 0.

    The replay takes the viewer's way for a run that is not over, the JSON page of its events. It
    comes whole and chained from 0: the sequences run without a gap, each row names the one before
    it, and the summary's ``last_event_sequence`` names the last row, so summary and log tell one
    state.
    """
    summary = client.get(f"/v1/runs/{run_id}").json()
    page = client.get(f"/v1/runs/{run_id}/events", params={"format": "json", "after": 0}).json()
    sequences = [event["sequence"] for event in page["data"]]
    assert sequences == list(range(1, len(sequences) + 1)), sequences
    assert [event["prev_sequence"] for event in page["data"]] == [0, *sequences[:-1]]
    assert (page["has_more"], page["next_after"]) == (False, sequences[-1])
    assert summary["last_event_sequence"] == sequences[-1]
    return summary, page["data"]


def test_two_parallel_children_hold_their_parent_through_a_reload_and_wake_it_once(monkeypatch):
    """Two children of one delegation work at the same time; a reload finds the waiting tree as stored.

    A child opens no interaction of its own: a role asks nobody, and research and knowledge never
    park. So the tree waits on work alone: the parent waits for its children, and no run of it holds
    a question or an approval. A viewer that reloads with its cursor reset finds that state in the
    stored rows and in the parent's log, with a line for each child. The children then end one
    after the other: the first end leaves the parent waiting, the last one wakes it, once.
    """
    import threading

    import inqtrix.research.web_research as web_research_module
    from inqtrix.harness.contracts.events import CHILD_PROGRESS_EVENT, RUN_COMPLETED_EVENT
    from tests.contract._app import minimal_agent_result

    strands = ("Strang A", "Strang B")
    entered = {strand: threading.Event() for strand in strands}
    released = {strand: threading.Event() for strand in strands}

    def held_child_graph(question: str, **kwargs: Any) -> dict[str, Any]:
        # Each child works until the test releases it.
        [strand] = [strand for strand in strands if strand in question]
        entered[strand].set()
        released[strand].wait(timeout=10)
        return minimal_agent_result(answer=f"Bericht zu {strand}.")

    monkeypatch.setattr(web_research_module, "run_web_graph", held_child_graph)
    batch = replace(
        _ask_turn(),
        tool_calls=(
            ToolCallRequest(
                id="call_batch0001",
                name="delegate_batch",
                arguments={"assignments": [{"objective": strand, "mode": "research"} for strand in strands]},
            ),
        ),
    )
    llm = ScriptedToolLLM([batch, _answer_turn()])
    client = make_kernel_client(llm)
    with client:
        try:
            parent = client.post(
                "/v1/runs",
                json={
                    "question": "Vergleiche beide Stränge.",
                    "agent_overrides": {"tier": "gruendlich"},
                    "mode": "agent_kernel",
                    "autonomy": "autonomous",
                    "tool_directives": ["web_research"],
                },
            ).json()["run_id"]
            wait_status(client, parent, {"waiting_for_children"})
            assert all(entered[strand].wait(timeout=10) for strand in strands), "the children never ran together"
            children = {
                child["origin_key"]: child
                for child in client.get(f"/v1/runs/{parent}/children").json()["data"]
            }
            summary, events = reload_with_cursor_reset(client, parent)
            interactions = [
                client.get(f"/v1/runs/{run_id}/{rows}").json()["data"]
                for run_id in (parent, *(child["run_id"] for child in children.values()))
                for rows in ("clarifications", "approvals")
            ]
            first, last = (children[f"call_batch0001:{index}"]["run_id"] for index in (0, 1))
            released["Strang A"].set()
            wait_status(client, first, {"completed"})
            between = client.get(f"/v1/runs/{parent}").json()
            released["Strang B"].set()
            done = wait_status(client, parent, {"completed"})
            log = run_events(client, parent)
        finally:
            for event in released.values():
                event.set()

    assert {key: (child["status"], child["parent_run_id"]) for key, child in children.items()} == {
        "call_batch0001:0": ("running", parent),
        "call_batch0001:1": ("running", parent),
    }
    assert summary["status"] == "waiting_for_children"
    assert {event["data"]["child_run_id"] for event in events if event["type"] == CHILD_PROGRESS_EVENT} == {
        first,
        last,
    }
    assert interactions == [[]] * 6
    # The first child's end leaves the parent waiting; the last one wakes it, once.
    assert (between["status"], between["timing"]["resume_count"]) == ("waiting_for_children", 0)
    assert done["timing"]["resume_count"] == 1
    # Each child ends once, as its parent's log records it.
    assert sorted(
        event["data"]["child_run_id"]
        for event in log
        if event["type"] == CHILD_PROGRESS_EVENT and event["data"]["event_type"] == RUN_COMPLETED_EVENT
    ) == sorted([first, last])
    assert len(llm.chat_calls) == 2


def test_two_runs_waiting_on_their_questions_survive_a_reload_and_an_answer_wakes_its_own():
    """Two runs wait at the same time, each on its own question; a reload finds both as stored.

    A viewer that reloads both runs with its cursor reset finds two pending rows under two ids,
    both runs waiting for input, and each run's log naming its own row. The answer to one question
    then wakes only its run: the other keeps waiting on its unchanged row until its own answer
    comes, and each run wakes once.
    """
    from inqtrix.harness.contracts.events import CLARIFICATION_REQUESTED_EVENT

    llm = ScriptedToolLLM([_ask_turn(), _ask_turn(), _answer_turn(), _answer_turn()])
    client = make_kernel_client(llm)
    with client:
        runs = [
            client.post("/v1/runs", json={"question": question, "mode": "agent_kernel"}).json()["run_id"]
            for question in ("Fasse den EU AI Act zusammen.", "Fasse den Data Act zusammen.")
        ]
        parked = [
            wait_status(client, run_id, {"waiting_for_input", "completed", "failed"})["status"]
            for run_id in runs
        ]
        assert parked == ["waiting_for_input"] * 2, "a run did not wait on its own question"
        reloaded = [reload_with_cursor_reset(client, run_id) for run_id in runs]
        rows = [client.get(f"/v1/runs/{run_id}/clarifications").json()["data"] for run_id in runs]
        approvals = [client.get(f"/v1/runs/{run_id}/approvals").json()["data"] for run_id in runs]
        first, second = runs
        answered = client.post(
            f"/v1/runs/{first}/clarifications/{rows[0][0]['clarification_id']}", json={"option_id": "q1_o1"}
        )
        wait_status(client, first, {"completed"})
        left = client.get(f"/v1/runs/{second}").json()
        left_rows = client.get(f"/v1/runs/{second}/clarifications").json()["data"]
        calls_for_one_answer = len(llm.chat_calls)
        own = client.post(
            f"/v1/runs/{second}/clarifications/{rows[1][0]['clarification_id']}", json={"option_id": "q1_o1"}
        )
        ended = [wait_status(client, run_id, {"completed"}) for run_id in runs]

    assert [summary["status"] for summary, _events in reloaded] == ["waiting_for_input"] * 2
    assert [[row["status"] for row in run_rows] for run_rows in rows] == [["pending"], ["pending"]]
    ids = [run_rows[0]["clarification_id"] for run_rows in rows]
    assert len(set(ids)) == 2
    assert [
        [event["data"]["clarification_id"] for event in events if event["type"] == CLARIFICATION_REQUESTED_EVENT]
        for _summary, events in reloaded
    ] == [[ids[0]], [ids[1]]]
    assert approvals == [[], []]
    # The first answer woke its own run alone: the other still waits on its unchanged row.
    assert answered.status_code == 200, answered.text
    assert (left["status"], left["timing"]["resume_count"]) == ("waiting_for_input", 0)
    assert left_rows == rows[1]
    assert calls_for_one_answer == 3
    assert own.status_code == 200, own.text
    assert [summary["timing"]["resume_count"] for summary in ended] == [1, 1]
    assert len(llm.chat_calls) == 4


def test_a_root_refuses_an_unfunded_first_attempt_without_disclosing_the_allowance():
    llm = MeteredToolLLM([_answer_turn()])
    with make_kernel_client(llm, max_tokens_per_run=30) as client:
        created = client.post("/v1/runs", json={"question": "Auftrag.", "mode": "agent_kernel"})
        assert created.status_code == 202
        rid = created.json()["run_id"]
        result = wait_status(client, rid, {"failed", "completed", "waiting_for_input"})
        assert result["status"] == "failed", client.get(f"/v1/runs/{rid}/clarifications").json()["data"]
        assert result["error"]["type"] == "budget_exhausted"
        assert result["error"]["meter"] == "input_tokens"
        assert not llm.chat_calls
        events = run_events(client, rid)
        [limit] = [row["data"] for row in events if row["type"] == "inqtrix.agent.limit.reached"]
        assert limit["meter"] == "input_tokens"
        assert "limit" not in limit and "used" not in limit


def test_a_thorough_run_uses_the_answer_and_continues_instead_of_asking_a_second_round():
    first = _ask_turn()
    second = replace(first, tool_calls=(replace(first.tool_calls[0], id="different"),))
    llm = ScriptedToolLLM([first, second, _answer_turn()])
    with make_kernel_client(llm) as client:
        rid = client.post("/v1/runs", json={
            "question": "Was gilt für diese Unterlagen?", "mode": "agent_kernel",
            "agent_overrides": {"tier": "gruendlich"},
        }).json()["run_id"]
        path = f"/v1/runs/{rid}/clarifications"
        wait_status(client, rid, {"waiting_for_input"})
        row, = client.get(path).json()["data"]
        result = client.post(f"{path}/{row['clarification_id']}", json={"answer": "Kompakt."})
        assert result.status_code == 200
        final = wait_status(client, rid, {"completed", "failed", "waiting_for_input"})
        assert final["status"] == "completed", final.get("error")
        answered, = client.get(path).json()["data"]
        assert answered["status"] == "answered"
        assert len(llm.chat_calls) == 3
        last = llm.chat_calls[-1]["messages"]
        assert "Kompakt." in str(last)
        assert any("clarification limit" in str(m.get("content")) for m in last if m.get("role") == "tool")
