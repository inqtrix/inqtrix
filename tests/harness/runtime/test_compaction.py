"""The kernel's own compaction keeps the run's contracts on its awaited hook.

The thread is never rewritten; the model sees a computed view. A compaction
archives what it evicts, folds the prior summary into the next one, keeps the
assignment, the user's answers and loaded skills outside the fence, and only
reports after the model call it served has returned. A failure before that
leaves no event and no record, and a retry meets the same archive section.

Before a summary, stage one replaces answered tool results that can be read
again with placeholders in the view; the summary follows only when that is
not enough, and a turn changes the cached prompt only where a result leaves
the newest few.
"""

from __future__ import annotations

from functools import partial
import asyncio
import dataclasses
import hashlib
import json
import logging
from copy import deepcopy
from types import SimpleNamespace

import pytest

pytest.importorskip("langchain")

from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langgraph.runtime import Runtime
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool

from inqtrix.agents.context_archive import runtime_texts
from inqtrix.harness.contracts.sources import (
    SOURCE_COVERAGE,
    SourceCoverageRecord,
    archive_prefix,
    archived_result_id,
    archived_result_pointer,
)
from inqtrix.harness.runtime.model_bridge import build_tool_chat_model
from inqtrix.harness.runtime.compaction import (
    CLEARED_RESULT_FLAG,
    COMPACTION_STATE,
    InqtrixCompactionMiddleware,
    RereadScope,
    narration_id,
    safe_cutoff,
    visible_view,
)
from inqtrix.agents.kernel.deps import KernelDeps
from inqtrix.agents.telemetry import COMPACTION_PURPOSE
from inqtrix.harness.contracts.errors import (
    AgentContextArchiveError,
    AgentModelCapacityError,
    AgentStructuredOutputError,
)
from inqtrix.harness.contracts.events import CONTEXT_COMPACTED_EVENT, NARRATION_EVENT
from inqtrix.observability.context import current_purpose
from inqtrix.providers.base import ChatTurn
from inqtrix.providers.gateway import ModelGateway
from inqtrix.settings import AgentPlatformSettings
from inqtrix.harness.contracts.untrusted_content import untrusted_fence
from tests.agents.test_harness_kernel_contract import _ScriptedProvider, _text_turn, _tool_call_turn
from tests._catalog import declared_tool_names, declared_trusted_tools, kernel_segment
from tests._process_loop import run_on_configured_loop
from tests.agents._agent_helpers import record_events

def _summary_args(state, **changes):
    return dict({
        "state": state,
        "decisions": [],
        "failures": [],
        "open_points": [],
        "unverified_assumptions": [],
        "done": [],
    }, **changes)


def _summary_turn(state, **changes):
    return _tool_call_turn("summary", "CompactionSummary", _summary_args(state, **changes))


class _World:
    """One run's deps, its archive and events, and a scripted summary model."""

    def __init__(self, run_id: str, turns: list[ChatTurn], *, trigger: int = 1, budget: int = 0) -> None:
        self.provider = _ScriptedProvider(turns)
        self.model = build_tool_chat_model(self.provider.achat)
        self.archives: list[tuple[str, str]] = []
        self.events: list[tuple[str, dict]] = []
        # The run's clarifications as the control store lists them, newest first.
        self.clarifications: list = []

        async def list_clarifications(run_id: str) -> list:
            return list(self.clarifications)

        self.deps = KernelDeps(
            run_id=run_id,
            control=SimpleNamespace(list_clarifications=list_clarifications),  # type: ignore[arg-type]
            platform=AgentPlatformSettings(),
            llm=self.provider,
            model=None,
            reasoning_effort=None,
            timeout=2.0,
            context_trigger_tokens=trigger,
            tool_names=declared_tool_names(),
            trusted_tools=declared_trusted_tools(),
        )
        record_events(self.deps, self.events)
        kernel_segment(self.deps)
        self.deps.context_input_budget = budget
        self.deps.append_context_archive = self._archive
        _serve(self.deps, self.provider)

    async def _archive(self, title: str, text: str) -> str:
        self.archives.append((title, text))
        # Content-addressed like the run archive: the same text, the same id.
        return f"{self.deps.run_id}_{hashlib.sha1(text.encode('utf-8')).hexdigest()[:8]}"

    def compacted(self) -> list[dict]:
        return [payload for kind, payload in self.events if kind == CONTEXT_COMPACTED_EVENT]

    def narrations(self) -> list[dict]:
        return [payload for kind, payload in self.events if kind == NARRATION_EVENT]


def _serve(deps: KernelDeps, provider, *, model=None, purpose: str = "agent_kernel") -> None:
    """Route the run's model calls over a gateway on *provider*, as ``_build_deps`` does for *purpose*."""
    deps.llm = provider
    deps.model_gateway = ModelGateway(
        provider, models=None, platform=deps.platform, timeout_seconds=deps.timeout, requested_model=model or ""
    )
    # The route carries the trigger and the input budget, as the kernel's resolved route does;
    # the world names them for its model.
    deps.model_route = dataclasses.replace(
        deps.model_gateway.route(purpose),
        context_trigger=deps.context_trigger_tokens or None,
        input_budget=deps.context_input_budget or None,
    )


def _messages(marker: str) -> list:
    return [
        HumanMessage(content=f"{marker} assignment: write the report"),
        AIMessage(
            content="",
            tool_calls=[{"id": f"{marker}c1", "name": "search", "args": {"q": "x"}}],
            usage_metadata={"input_tokens": 17, "output_tokens": 5, "total_tokens": 22},
        ),
        ToolMessage(content=f"{marker}RESULT " + "source content " * 400, tool_call_id=f"{marker}c1", name="search"),
        AIMessage(content=f"{marker} interim note"),
        HumanMessage(content="Continue."),
    ]


def _request(world: _World, messages: list, record=None, todos=None, tools=(), context=None) -> ModelRequest:
    state = {"messages": messages, "todos": todos or [{"content": "TASK-A", "status": "in_progress"}]}
    if record is not None:
        state[COMPACTION_STATE] = record
    return ModelRequest(
        model=world.model, messages=messages, state=state, tools=list(tools),
        runtime=Runtime(context=context or world.deps.segment_context()),
    )


def _run(middleware, world: _World, request: ModelRequest, seen: list):
    """Run the middleware's hook around one model call, as the graph awaits it."""

    async def handler(projected):
        seen.append(projected.messages)
        return ModelResponse(result=[AIMessage(content="Answer.")])

    return run_on_configured_loop(middleware.awrap_model_call(request, handler))


def test_a_compaction_archives_the_evicted_history_and_leaves_the_state_alone():
    world = _World("runA", [_summary_turn("Summary one.")])
    messages = _messages("A1")
    request = _request(world, messages)
    original = deepcopy(request.state)
    seen: list = []

    response = _run(InqtrixCompactionMiddleware(keep_messages=1), world, request, seen)

    assert request.state == original
    assert len(world.archives) == 1 and world.archives[0][0] == "Compacted history"
    assert "A1RESULT" in world.archives[0][1] and "A1 interim note" in world.archives[0][1]
    summary_input = world.provider.calls[0]["messages"][0]["content"]
    fenced = summary_input.split('<untrusted_content source="older-conversation">', 1)[1]
    assert "A1RESULT" in fenced.split("</untrusted_content>", 1)[0]
    record = response.command.update[COMPACTION_STATE]
    assert record["cutoff"] == 4 and record["generation"] == 1
    assert json.loads(record["summary"]) == _summary_args("Summary one.")
    assert record["archive_refs"] == [world.archives and f"runA_{hashlib.sha1(world.archives[0][1].encode()).hexdigest()[:8]}"]
    assert 0 < record["size_after"]
    view = seen[0]
    assert len(view) == 2 and view[1] is messages[4]
    assert view[0].content == record["message"]
    assert f"read_canvas(artifact_id='{record['archive_refs'][0]}')" in view[0].content
    assert "TASK-A" in view[0].content and "read_file" not in view[0].content
    [payload] = world.compacted()
    assert payload == {
        "archive_artifact_id": record["archive_refs"][0],
        "archive_section_ids": record["archive_refs"],
        "generation": 1,
        "messages_summarized": 4,
        "summary_chars": len(record["summary"]),
        "trigger_tokens": 1,
    }
    [narration] = world.narrations()
    # A change of the run, with how many messages went where: the count and
    # the archive part, which the run knows because it kept it.
    assert narration == {
        "narration_id": narration_id(1, record["archive_refs"]),
        "kind": "change",
        "text": None,
        "template_key": "kernel_context_compacted",
        "params": {"count": 4},
        "language": "en",
        "phase_id": None,
        "related": [{"kind": "entity", "key": record["archive_refs"][0]}],
        "final": True,
    }


def test_a_second_compaction_folds_the_prior_summary_and_archives_only_new_messages():
    first = _World("runB", [_summary_turn("Earlier: the reader wants tables (from A1RESULT).")])
    messages = _messages("B1")
    response = _run(InqtrixCompactionMiddleware(keep_messages=1), first, _request(first, messages), [])
    record = response.command.update[COMPACTION_STATE]

    grown = [*messages, AIMessage(content="B2 second note " + "words " * 400), HumanMessage(content="Go on.")]
    second = _World("runB", [_summary_turn("Folded summary.")])
    response = _run(
        InqtrixCompactionMiddleware(keep_messages=1), second, _request(second, grown, record), []
    )

    summary_input = second.provider.calls[0]["messages"][0]["content"]
    assert "the reader wants tables" in summary_input
    assert "B1RESULT" not in summary_input
    assert len(second.archives) == 1
    assert "B2 second note" in second.archives[0][1] and "B1RESULT" not in second.archives[0][1]
    assert "the reader wants tables" not in second.archives[0][1]
    new = response.command.update[COMPACTION_STATE]
    assert new["generation"] == 2 and new["cutoff"] == 6
    assert new["archive_refs"][0] == record["archive_refs"][0] and len(new["archive_refs"]) == 2
    assert second.compacted()[0]["messages_summarized"] == 2


def test_the_last_plan_cannot_override_a_recorded_success_or_failure():
    facts = _summary_args(
        "Both searches ran.", decisions=[{"text": "Use the register.", "reason": "It is current."}],
        failures=["The second source timed out."], done=["Checked the register."],
        open_points=["Confirm the version."], unverified_assumptions=["The copy is current."],
    )
    world = _World("runPlan", [_summary_turn(**facts)])
    seen = []
    request = _request(world, _messages("A"), todos=[{"status": "in_progress", "content": "Check the register"}])
    response = _run(InqtrixCompactionMiddleware(keep_messages=1), world, request, seen)
    [call] = world.provider.calls
    assert [tool["function"]["name"] for tool in call["tools"]] == ["CompactionSummary"]
    assert json.loads(response.command.update[COMPACTION_STATE]["summary"]) == facts
    content = seen[0][0].content
    assert "Last plan" in content and "Current task state" not in content
    assert "[in_progress] Check the register" in content
    assert "recorded results" in content
    assert json.dumps(facts, separators=(",", ":")) in content.split('source="conversation-summary">')[1].split(
        "</untrusted_content>"
    )[0]


@pytest.mark.parametrize("turn", [
    _text_turn("A summary in prose"),
    _tool_call_turn("summary", "CompactionSummary", {"state": "Missing the remaining fields"}),
    _tool_call_turn("summary", "WrongResult", _summary_args("Finished")),
    dataclasses.replace(_summary_turn("Partial"), finish_reason="length"),
])
def test_an_incomplete_or_invalid_summary_cannot_replace_the_history(turn):
    world = _World("runInvalid", [turn])
    seen = []
    with pytest.raises(AgentModelCapacityError if turn.finish_reason == "length" else AgentStructuredOutputError):
        _run(InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, _messages("C1")), seen)
    assert len(world.provider.calls) == 1
    assert seen == [] and world.events == []


def test_compaction_rebuilds_readable_links_for_the_current_segment_only():
    from inqtrix.harness.contracts.ports import ArtifactRecord

    calls = []

    async def documents():
        calls.append(True)
        return tuple(
            ArtifactRecord(
                artifact_id=f"art_doc_{i:02}", run_id="runDocs", kind="deliverable", revision=2,
                updated_by="user", title="UNTRUSTED TITLE", content_markdown="HIDDEN BODY",
            )
            for i in range(21)
        )

    world = _World("runDocs", [_summary_turn("First.")])
    world.deps.context_sources_available = True
    world.deps.append_private_context_archive = lambda title, text, *args: world._archive(title, text)
    world.deps.execution = dataclasses.replace(
        world.deps.execution, session_id="session", artifacts=SimpleNamespace(list_for_session=documents)
    )
    rid = "ref_0000000000000001"
    world.deps.evidence_refs[rid] = {"label": "W3"}
    tools = [read_canvas, {"name": "search_context"}]
    messages = _messages("Links")
    messages[2].name = "web_instant"
    messages[2].artifact = {"evidence_ids": [rid]}
    seen = []
    middleware = InqtrixCompactionMiddleware(keep_messages=1)
    response = _run(middleware, world, _request(world, messages, tools=tools), seen)
    record = response.command.update[COMPACTION_STATE]
    assert len(calls) == 1
    rendered = seen[-1][0].content
    assert "art_doc_00" not in rendered and "1 more" in rendered
    assert "UNTRUSTED TITLE" not in rendered and "HIDDEN BODY" not in rendered
    for part in ("art_doc_20", "art_doc_01", "revision 2", "user", "deliverable", "search_context", f"[W3] = {rid}"):
        assert part in rendered and part not in record["message"]
    _run(middleware, world, _request(world, messages, record, tools=[read_canvas]), seen)
    assert len(calls) == 1 and "search_context" not in seen[-1][0].content

    grown = [*messages, AIMessage(content="more " * 1200), HumanMessage(content="Next.")]
    continued = _World("runDocs", [_summary_turn("Second.")])
    continued.deps.execution = world.deps.execution
    continued.deps.evidence_refs = world.deps.evidence_refs
    reply = _run(middleware, continued, _request(continued, grown, record, tools=tools), seen)
    next_record = reply.command.update[COMPACTION_STATE]
    assert next_record["generation"] == 2 and len(calls) == 2
    folded = continued.provider.calls[-1]["messages"][0]["content"]
    assert "First." in folded and not any(value in folded for value in ("art_doc_", "search_context", rid))

    resumed = _World("runDocs", [])
    resumed.deps.owner_visible_to = object()
    resumed.deps.evidence_refs = world.deps.evidence_refs
    resumed.deps.execution = world.deps.execution
    _run(middleware, resumed, _request(resumed, grown, next_record, tools=tools), seen)
    assert seen[-1][0].content == next_record["message"]
    assert len(calls) == 2


def test_an_archive_failure_stops_before_any_paid_call():
    world = _World("runC", [_summary_turn("never")])

    async def broken(title, text):
        raise RuntimeError("archive down")

    world.deps.append_context_archive = broken
    with pytest.raises(AgentContextArchiveError):
        _run(InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, _messages("C1")), [])

    assert world.provider.calls == []
    assert world.events == []


@pytest.mark.parametrize(
    ("finish_reason", "error"),
    [("length", AgentModelCapacityError), ("content_filter", AgentStructuredOutputError)],
)
def test_a_cut_summary_leaves_no_event_and_no_record(finish_reason, error):
    turn = ChatTurn(
        text="Half a summ", tool_calls=(), finish_reason=finish_reason, model="scripted",
        prompt_tokens=1, completion_tokens=1, raw=None,
    )
    world = _World("runD", [turn])
    seen: list = []
    with pytest.raises(error):
        _run(InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, _messages("D1")), seen)

    assert seen == [] and world.events == []


def test_a_failed_summary_call_leaves_no_event_and_no_record():
    class Failing(_ScriptedProvider):
        def chat(self, messages, **kwargs):
            self.calls.append({"messages": messages})
            raise RuntimeError("provider down")

    world = _World("runE", [])
    world.provider = Failing([])
    world.model = build_tool_chat_model(world.provider.achat)
    seen: list = []
    with pytest.raises(Exception, match="provider down"):
        _run(InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, _messages("E1")), seen)

    assert len(world.provider.calls) == 1 and seen == [] and world.events == []


def test_a_summary_request_over_the_budget_is_refused_before_the_archive():
    world = _World("runF", [_summary_turn("never")], budget=50)
    with pytest.raises(AgentModelCapacityError):
        _run(InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, _messages("F1")), [])

    assert world.archives == [] and world.provider.calls == [] and world.events == []


def test_a_failing_model_call_leaves_no_event_and_the_retry_meets_the_same_ids():
    messages = _messages("G1")
    first = _World("runG", [_summary_turn("Same summary.")])

    async def failing(projected):
        raise RuntimeError("model call failed")

    with pytest.raises(RuntimeError, match="model call failed"):
        middleware = InqtrixCompactionMiddleware(keep_messages=1)
        run_on_configured_loop(middleware.awrap_model_call(_request(first, messages), failing))
    assert first.events == []

    retry = _World("runG", [_summary_turn("Another wording of the summary.")])
    response = _run(InqtrixCompactionMiddleware(keep_messages=1), retry, _request(retry, messages), [])

    assert retry.archives == first.archives
    record = response.command.update[COMPACTION_STATE]
    assert record["generation"] == 1
    [narration] = retry.narrations()
    assert narration["narration_id"] == narration_id(1, [f"runG_{hashlib.sha1(first.archives[0][1].encode()).hexdigest()[:8]}"])


def _loaded(skill_id: str) -> str:
    """The first line of a load_skill result that loaded the skill."""
    from inqtrix.harness.contracts.markers import SKILL_LOADED_MARKER

    return SKILL_LOADED_MARKER.format(skill_id=skill_id, revision="r1")


def test_the_assignment_answers_and_skills_stay_outside_the_fence():
    """What directs the work survives a compaction as an instruction: the
    assignment, what the user typed in answer to the run's questions, and
    the loaded skills. The questions and the wording of a chosen option are
    the model's own text and come back as the record, in its fence."""
    from inqtrix.harness.contracts.ports import ClarificationRecord

    world = _World("runH", [_summary_turn("First."), _summary_turn("Second.")])
    world.clarifications = [
        ClarificationRecord(
            clarification_id="clr_2", run_id="runH", question="MODEL-ASKED which form?",
            options=({"id": "o1", "label": "MODEL-OPTION table"},),
            status="answered", option_id="o1",
        ),
        ClarificationRecord(
            clarification_id="clr_1", run_id="runH", question="MODEL-ASKED which years?",
            status="answered", answer="Answer: only 2025.",
        ),
    ]
    messages = [
        HumanMessage(content="H1 assignment: compare the offers"),
        AIMessage(content="", tool_calls=[{"id": "s1", "name": "load_skill", "args": {"name": "tables"}}]),
        ToolMessage(content=f"{_loaded('tables')}\nSKILL: always answer as a table", tool_call_id="s1", name="load_skill"),
        AIMessage(content="noted " + "words " * 400),
        HumanMessage(content="Continue."),
    ]
    response = _run(InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, messages), [])
    record = response.command.update[COMPACTION_STATE]
    grown = [*messages, AIMessage(content="more " + "words " * 400), HumanMessage(content="Next.")]
    seen: list = []
    response = _run(
        InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, grown, record), seen
    )

    content = seen[0][0].content
    fence = content.index('<untrusted_content source="conversation-summary">')
    for verbatim in ("H1 assignment: compare the offers", "Answer: only 2025.", "SKILL: always answer as a table"):
        assert content.index(verbatim) < fence
    opened = '<untrusted_content source="run-clarifications">'
    record, after = content.split(opened, 1)[1].split("</untrusted_content>", 1)
    outside = content.split(opened, 1)[0] + after
    for stored in ("MODEL-ASKED which years?", "MODEL-ASKED which form?", "MODEL-OPTION table"):
        assert stored in record and stored not in outside, stored
    assert "Answer: only 2025." in outside and "Answer: only 2025." not in record


def test_a_refused_skill_load_is_not_restated_as_an_instruction():
    """A refused load_skill call loaded nothing; restated, it would contradict the run's state."""
    world = _World("runR", [_summary_turn("First."), _summary_turn("Second.")])
    refusal = "The skill 'audit' may only be activated by the user."
    messages = [
        HumanMessage(content="H1 assignment: compare the offers"),
        AIMessage(content="", tool_calls=[{"id": "s1", "name": "load_skill", "args": {"name": "audit"}}]),
        ToolMessage(content=refusal, tool_call_id="s1", name="load_skill"),
        AIMessage(content="noted " + "words " * 400),
        HumanMessage(content="Continue."),
    ]
    response = _run(InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, messages), [])
    record = response.command.update[COMPACTION_STATE]
    grown = [*messages, AIMessage(content="more " + "words " * 400), HumanMessage(content="Next.")]
    seen: list = []
    _run(InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, grown, record), seen)

    content = seen[0][0].content
    assert "Instructions of the skills you loaded" not in content
    assert refusal not in content[: content.index('<untrusted_content source="conversation-summary">')]


def test_tool_calls_and_their_results_stay_together():
    messages = [
        HumanMessage(content="q"),
        AIMessage(content="", tool_calls=[{"id": "a", "name": "t", "args": {}}, {"id": "b", "name": "t", "args": {}}]),
        ToolMessage(content="ra", tool_call_id="a", name="t"),
        ToolMessage(content="rb", tool_call_id="b", name="t"),
        AIMessage(content="done"),
    ]

    assert safe_cutoff(messages, 2) == 1
    assert safe_cutoff(messages, 3) == 1
    assert safe_cutoff(messages, 1) == 4
    assert safe_cutoff(messages, 5) == 0


def test_a_compaction_that_does_not_shrink_the_view_sends_the_old_one_and_holds(caplog):
    world = _World("runJ", [_summary_turn("A summary far longer than what it condenses. " * 32, done=["detail " * 40] * 5)], trigger=50)
    messages = [
        HumanMessage(content="J1 assignment"),
        # Enough to condense that a summary could shrink the view, so it is paid for.
        AIMessage(content="short " * 300),
        HumanMessage(content="Continue " + "x " * 10),
    ]
    seen: list = []
    with caplog.at_level(logging.WARNING, logger="inqtrix.harness.runtime.compaction"):
        response = _run(InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, messages), seen)

    assert len(world.provider.calls) == 1
    assert not hasattr(response, "command")
    assert seen[0] == messages
    assert world.events == []
    assert world.deps.counters.compaction_hold_tokens > 0
    assert "did not shrink the view" in caplog.text
    calls = len(world.provider.calls)
    _run(InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, messages), [])
    assert len(world.provider.calls) == calls


def test_only_the_kept_part_above_the_trigger_compacts_nothing(caplog):
    world = _World("runK", [])
    messages = [HumanMessage(content="K1 " + "long " * 500)]
    with caplog.at_level(logging.WARNING, logger="inqtrix.harness.runtime.compaction"):
        for _ in range(2):
            _run(InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, messages), [])

    assert world.provider.calls == [] and world.events == [] and world.archives == []
    assert caplog.text.count("Kernel compaction skipped") == 1


def test_a_compaction_that_cannot_shrink_even_without_a_summary_asks_for_none(caplog):
    """Evicting only the assignment cannot shrink the view: it travels next to the summary anyway."""
    world = _World("runL", [_summary_turn("never")])
    messages = [
        HumanMessage(content="L1 assignment: write the report"),
        AIMessage(content="L1 note " + "words " * 50),
        HumanMessage(content="Continue."),
    ]
    seen: list = []
    with caplog.at_level(logging.WARNING, logger="inqtrix.harness.runtime.compaction"):
        response = _run(InqtrixCompactionMiddleware(keep_messages=2), world, _request(world, messages), seen)

    assert not hasattr(response, "command")
    assert seen[0] == messages
    assert world.provider.calls == [] and world.archives == [] and world.events == []
    assert world.deps.counters.compaction_hold_tokens > 0
    assert "would not shrink the view even without a summary" in caplog.text


def test_a_landed_compaction_ends_the_hold_of_an_earlier_attempt():
    world = _World("runM", [_summary_turn("M " + "far too long " * 110, done=["detail " * 40] * 5), _summary_turn("M summary.")])
    messages = [
        HumanMessage(content="M1 assignment"),
        AIMessage(content="short " * 300),
        HumanMessage(content="Continue " + "x " * 10),
    ]
    _run(InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, messages), [])
    assert len(world.provider.calls) == 1 and world.deps.counters.compaction_hold_tokens > 0

    grown = [*messages, AIMessage(content="M2 note " + "words " * 600), HumanMessage(content="Go on.")]
    response = _run(InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, grown), [])

    assert response.command.update[COMPACTION_STATE]["generation"] == 1
    assert world.deps.counters.compaction_hold_tokens == 0


def test_the_summary_call_runs_under_the_compaction_purpose():
    purposes = []

    class Recording(_ScriptedProvider):
        def chat(self, messages, **kwargs):
            bound = current_purpose()
            purposes.append(bound.purpose if bound is not None else None)
            return super().chat(messages, **kwargs)

    world = _World("runL", [])
    world.provider = Recording([_summary_turn("Summary.")])
    world.model = build_tool_chat_model(world.provider.achat)
    _run(InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, _messages("L1")), [])

    assert purposes == [COMPACTION_PURPOSE]


def test_each_model_call_carries_the_count_the_kernel_compacts_on():
    """The trace shows the kernel's own count of a call's input beside the input the
    provider reports. A call below the trigger carries the count of its view, a call
    that compacts the count of its new view, and the summary call none."""
    from inqtrix.harness.runtime.compaction import view_counter
    from inqtrix.observability.context import current_counted_input

    summary_saw = []

    class Recording(_ScriptedProvider):
        def chat(self, messages, **kwargs):
            summary_saw.append(current_counted_input())
            return super().chat(messages, **kwargs)

    def counted_call(world: _World, request: ModelRequest):
        saw = []

        async def handler(projected):
            saw.append((current_counted_input(), view_counter()(projected.messages)))
            return ModelResponse(result=[AIMessage(content="Answer.")])

        middleware = InqtrixCompactionMiddleware(keep_messages=1)
        return run_on_configured_loop(middleware.awrap_model_call(request, handler)), saw

    below = _World("runQ", [], trigger=10**9)
    _, below_saw = counted_call(below, _request(below, _messages("Q1")))
    compacting = _World("runR", [])
    compacting.provider = Recording([_summary_turn("Summary.")])
    compacting.model = build_tool_chat_model(compacting.provider.achat)
    response, compacting_saw = counted_call(compacting, _request(compacting, _messages("R1")))

    [(counted, view)] = below_saw
    assert counted == view
    [(counted, view)] = compacting_saw
    assert counted == view == response.command.update[COMPACTION_STATE]["size_after"]
    assert summary_saw == [None]


@pytest.mark.asyncio
async def test_a_compaction_due_over_the_budget_asks_for_no_summary():
    """The budget stops the run at the model call, so a summary that falls due over budget is never requested."""
    from inqtrix.agents.kernel.algorithm import kernel_chat
    from inqtrix.harness.contracts.budget import BudgetLimits, bind_budget_guard
    from inqtrix.harness.contracts.errors import BudgetExhausted
    from tests.contract._app import metered_llm
    from inqtrix.harness import AccountGuard, InMemoryBudgetLedger

    world = _World("runB", [_summary_turn("Summary.")])
    _serve(world.deps, metered_llm(world.provider))
    world.model = build_tool_chat_model(partial(kernel_chat, segment_of=world.deps.segment_context))
    ledger = InMemoryBudgetLedger()
    await ledger.open_root("runB", "tief", BudgetLimits(total_tokens=0))
    guard = await AccountGuard.start(ledger, "runB", "segment", 1)

    async def unreachable(request):
        raise AssertionError("Neither the summary nor the answer is funded.")

    with bind_budget_guard(guard, subject=None), pytest.raises(BudgetExhausted):
        await InqtrixCompactionMiddleware(keep_messages=1).awrap_model_call(
            _request(world, _messages("B1")), unreachable,
        )

    assert world.provider.calls == []


def test_one_shared_middleware_keeps_parallel_runs_apart():
    """The compiled graph, and with it the middleware, serves concurrent runs on one loop."""
    rendezvous = asyncio.Barrier(2)

    class PerRun(_ScriptedProvider):
        run_id = ""

        async def achat(self, messages, **kwargs):
            run_id = self.run_id
            # Both summaries are in flight at once before either returns.
            async with asyncio.timeout(5):
                await rendezvous.wait()
            return _summary_turn(f"Summary for {run_id}.")

    middleware = InqtrixCompactionMiddleware(keep_messages=1)

    async def handler(projected):
        return ModelResponse(result=[AIMessage(content="Answer.")])

    async def compact(run_id):
        world = _World(run_id, [])
        world.provider = PerRun([])
        world.provider.run_id = run_id
        world.model = build_tool_chat_model(world.provider.achat)
        todos = [{"content": f"{run_id}TASK", "status": "pending"}]
        response = await middleware.awrap_model_call(_request(world, _messages(run_id), todos=todos), handler)
        return response.command.update[COMPACTION_STATE], world

    async def both():
        return await asyncio.gather(compact("runM1"), compact("runM2"))

    results = run_on_configured_loop(both())
    for own, other, (record, world) in zip(["runM1", "runM2"], ["runM2", "runM1"], results, strict=True):
        assert f"Summary for {own}." in record["message"]
        assert f"{own}TASK" in record["message"] and other not in record["message"]
        assert own in world.archives[0][1] and other not in world.archives[0][1]


def test_the_trigger_never_lies_above_the_input_budget_of_any_model_card():
    """Above the budget the input check of the model call acts first, and compaction never runs."""
    from inqtrix.model_cards import MODEL_CARDS
    from inqtrix.providers.gateway import CONTEXT_TRIGGER_FLOOR_TOKENS

    def route(model: str):
        return ModelGateway(
            None, models=None, platform=AgentPlatformSettings(), timeout_seconds=1, requested_model=model
        ).route("agent_kernel")

    for card in MODEL_CARDS:
        resolved = route(card.id)
        assert 0 < resolved.context_trigger <= resolved.input_budget, card.id

    # Without a card the budget is not known; a cap of 0 would switch compaction off.
    unknown = route("voellig-unbekannt")
    assert unknown.input_budget is None
    assert unknown.context_trigger == CONTEXT_TRIGGER_FLOOR_TOKENS


@pytest.mark.parametrize(
    ("bound", "expected"),
    [(COMPACTION_PURPOSE, COMPACTION_PURPOSE), ("agent_deep_review", "agent_kernel"), (None, "agent_kernel")],
)
def test_the_kernel_provider_keeps_the_purpose_of_a_compaction_only(bound, expected):
    """A summary inside a kernel turn is billed and traced as compaction, not as a kernel turn."""
    from contextlib import nullcontext

    from inqtrix.agents.kernel.algorithm import kernel_chat
    from inqtrix.observability.context import bind_purpose

    purposes = []

    class Recording(_ScriptedProvider):
        def chat(self, messages, **kwargs):
            seen = current_purpose()
            purposes.append(seen.purpose if seen is not None else None)
            return super().chat(messages, **kwargs)

    world = _World("runN", [])
    _serve(world.deps, Recording([_text_turn("ok")]))
    with bind_purpose(bound) if bound else nullcontext():
        run_on_configured_loop(kernel_chat([{"role": "user", "content": "x"}], segment_of=world.deps.segment_context))

    assert purposes == [expected]


class _VerbosityRecording(_ScriptedProvider):
    """Records the ``verbosity`` a kernel turn was handed; says whether it can send one."""

    def __init__(self, turns, *, sends: bool) -> None:
        super().__init__(turns)
        self.sends = sends
        self.handed: list[object] = []

    def supports_verbosity(self, *, model=None) -> bool:
        return self.sends

    def chat(self, messages, **kwargs):
        self.handed.append(kwargs.get("verbosity", "absent"))
        return super().chat(messages, **kwargs)


def _kernel_turn_verbosity(*, model, sends=True, bound=None, profile=None):
    from contextlib import nullcontext

    from inqtrix.agents.kernel.algorithm import kernel_chat
    from inqtrix.observability.context import bind_purpose

    world = _World("runV", [])
    provider = _VerbosityRecording([_text_turn("ok")], sends=sends)
    _serve(world.deps, provider, model=model, purpose=profile.routing_node if profile else "agent_kernel")
    world.deps.work_profile = profile
    with bind_purpose(bound) if bound else nullcontext():
        run_on_configured_loop(kernel_chat([{"role": "user", "content": "x"}], segment_of=world.deps.segment_context))
    (handed,) = provider.handed
    return handed


def test_a_kernel_turn_asks_for_the_prose_verbosity_of_its_model():
    assert _kernel_turn_verbosity(model="gpt-6.1-terra") == "high"
    # A model whose card names none, and a run on the provider's default model, ask for nothing.
    assert _kernel_turn_verbosity(model="gpt-6-luna") == "absent"
    assert _kernel_turn_verbosity(model=None) == "absent"


def test_a_summary_and_a_role_inside_the_kernel_ask_for_no_prose_verbosity():
    """A compaction summary and a role's turns go through the same delegate under their own purpose."""
    from inqtrix.agents.work_profiles import resolve_work_profile

    assert _kernel_turn_verbosity(model="gpt-6.1-terra", bound=COMPACTION_PURPOSE) == "absent"
    assert _kernel_turn_verbosity(
        model="gpt-6.1-terra", profile=resolve_work_profile("review")
    ) == "absent"


def test_a_kernel_provider_that_cannot_send_the_verbosity_is_not_handed_it():
    assert _kernel_turn_verbosity(model="gpt-6.1-terra", sends=False) == "absent"


PREFIX = archive_prefix("runS")
TEXTS = runtime_texts(
    declared_tool_names(), declared_trusted_tools(),
    evidence_refs={f"ref_{i:016x}": {"label": f"K{i}"} for i in range(1, 7)},
)
SCOPE = RereadScope(PREFIX, frozenset({"read_canvas", "read_context"}), TEXTS)


@tool
def read_canvas(artifact_id: str) -> str:
    """Read an archived result."""
    return ""


def _round(index: int, name: str, content: str, *, args: dict | None = None, artifact=None) -> list:
    call_id = f"c{index}"
    return [
        AIMessage(content="", tool_calls=[{"id": call_id, "name": name, "args": args or {"q": str(index)}}]),
        ToolMessage(content=content, tool_call_id=call_id, name=name, artifact=artifact),
    ]


def _archived(index: int, body: int = 40) -> str:
    """A result the run archive keeps in full, shaped like the offload writes it."""
    return (
        f"R{index} hits\n"
        + untrusted_fence(f"R{index}BODY " + "x" * body + f" quotes [W9] and ref_{0xFFF:016x}", "knowledge-base")
        + f"\nEvidence [K{index}], reference_id: ref_{index:016x}\n\n"
        + archived_result_pointer(TEXTS.archive_pointer(f"{PREFIX}_part{index}"))
    )


def _thread(*rounds: list) -> list:
    messages = [HumanMessage(content="assignment: compare the offers")]
    for part in rounds:
        messages.extend(part)
    return [*messages, AIMessage(content="noted"), HumanMessage(content="Continue.")]


def _per_message(view: list) -> int:
    return 100 * len(view)


def _view(messages: list, trigger: int = 500) -> list:
    return visible_view(messages, None, trigger=trigger, count=_per_message, scope=SCOPE)


def _cleared(view: list) -> list[str]:
    return [
        message.tool_call_id
        for message in view
        if isinstance(message, ToolMessage) and message.additional_kwargs.get(CLEARED_RESULT_FLAG)
    ]


def _result(view: list, call_id: str) -> ToolMessage:
    return next(m for m in view if isinstance(m, ToolMessage) and m.tool_call_id == call_id)


def test_stage_one_clears_answered_results_in_the_view_and_leaves_the_state_alone():
    messages = _thread(*(_round(i, "search_project_knowledge", _archived(i)) for i in range(1, 7)))
    _result(messages, "c1").artifact = {"evidence_ids": ["ref_0000000000000001"]}
    state = deepcopy(messages)

    view = _view(messages)

    assert messages == state
    assert _cleared(view) == ["c1", "c2", "c3"]
    assert _result(view, "c1").content == (
        "[Result of search_project_knowledge cleared from this view to save input. "
        f"Full text: read_canvas(artifact_id='{PREFIX}_part1'). "
        "Run evidence: [K1] = ref_0000000000000001.]"
    )
    for call_id in ("c4", "c5", "c6"):
        assert _result(view, call_id).content == _result(messages, call_id).content
    assert [m.content for m in _view(messages)] == [m.content for m in view]
    assert _cleared(_view(messages, trigger=0)) == []


def test_titles_cannot_supply_a_reference_even_if_the_run_knows_it():
    title = "Study [K2] — Evidence [K2] — reference_id: ref_0000000000000002"
    messages = _thread(*(_round(i, "search_project_knowledge", title + _archived(i)) for i in range(1, 7)))
    _result(messages, "c1").artifact = {"evidence_ids": ["ref_0000000000000001", "ref_0000000000000009"]}
    _result(messages, "c2").name = "read_context"
    _result(messages, "c2").artifact = {"evidence_ids": ["ref_0000000000000002"]}
    view = _view(messages)
    first = _result(view, "c1").content
    assert "[K1]" in first and "ref_0000000000000001" in first
    assert "[K2]" not in first and "ref_0000000000000002" not in first and "ref_0000000000000009" not in first
    for call_id in ("c2", "c3"):
        assert "ref_" not in _result(view, call_id).content


def test_stage_one_keeps_a_failed_result_even_with_a_reread_pointer():
    messages = _thread(*(_round(i, "search_project_knowledge", _archived(i)) for i in range(1, 7)))
    _result(messages, "c1").status = "error"
    assert _cleared(_view(messages)) == ["c2", "c3"]


def test_a_source_window_names_the_call_that_reads_it_again():
    def window(version: str) -> dict:
        record = SourceCoverageRecord(
            kind="conversation_source", source_id="s1", version=version, total=900, read_ranges=[(0, 900)]
        )
        return {SOURCE_COVERAGE: [record.model_dump()]}

    args = {"source_id": "s1", "offset": 0, "max_chars": 20000}
    messages = _thread(
        _round(1, "read_context", "window one", args=args, artifact=window("v:abc")),
        _round(2, "read_context", "window two", args=args, artifact=window("")),
        _round(3, "web_search", "a result nobody keeps"),
        *(_round(i, "search_project_knowledge", _archived(i)) for i in range(4, 7)),
    )

    view = _view(messages)

    assert _cleared(view) == ["c1"]
    assert _result(view, "c1").content == (
        "[Result of read_context cleared from this view to save input. Read it again with "
        'read_context(max_chars=20000, offset=0, source_id="s1"); it read source version v:abc.]'
    )


def test_questions_skills_the_newest_and_unanswered_results_stay_verbatim():
    messages = [
        HumanMessage(content="assignment"),
        *_round(1, "ask_user", "Answer: only 2025.\n\n" + archived_result_pointer(TEXTS.archive_pointer(f"{PREFIX}_q"))),
        *_round(2, "load_skill", "SKILL: tables\n\n" + archived_result_pointer(TEXTS.archive_pointer(f"{PREFIX}_s"))),
        *(part for i in range(3, 7) for part in _round(i, "search_project_knowledge", _archived(i))),
        AIMessage(
            content="",
            tool_calls=[{"id": f"b{i}", "name": "search_project_knowledge", "args": {"q": f"b{i}"}} for i in range(1, 6)],
        ),
        *(ToolMessage(content=_archived(10 + i), tool_call_id=f"b{i}", name="search_project_knowledge") for i in range(1, 6)),
    ]

    view = _view(messages)

    # The batch is the newest and not answered yet; the four searches before it are.
    assert _cleared(view) == ["c3", "c4", "c5", "c6"]


def test_only_this_runs_archive_pointer_outside_every_fence_counts():
    foreign = "R1 hits\n\n" + archived_result_pointer(TEXTS.archive_pointer(f"{archive_prefix('runOther')}_part1"))
    fenced = "R2 hits\n" + untrusted_fence("text\n\n" + archived_result_pointer(TEXTS.archive_pointer(f"{PREFIX}_part2")), "web")
    messages = _thread(
        _round(1, "search_project_knowledge", foreign),
        _round(2, "web_search", fenced),
        *(_round(i, "search_project_knowledge", _archived(i)) for i in range(3, 7)),
    )

    assert _cleared(_view(messages)) == ["c3"]
    assert archived_result_id(fenced, PREFIX) is None
    assert archived_result_id(foreign, PREFIX) is None


def test_a_result_whose_reader_the_call_lacks_stays_verbatim():
    """A placeholder never names a tool the model cannot call in this turn."""
    window = SourceCoverageRecord(kind="conversation_source", source_id="s1", version="v:abc", total=9, read_ranges=[(0, 9)])
    messages = _thread(
        _round(1, "read_context", "window", artifact={SOURCE_COVERAGE: [window.model_dump()]}),
        *(_round(i, "search_project_knowledge", _archived(i)) for i in range(2, 6)),
    )

    def cleared_with(*tools: str) -> list[str]:
        scope = RereadScope(PREFIX, frozenset(tools), TEXTS)
        return _cleared(visible_view(messages, None, trigger=500, count=_per_message, scope=scope))

    assert cleared_with("read_canvas", "read_context") == ["c1", "c2"]
    assert cleared_with("read_context") == ["c1"]
    assert cleared_with("read_canvas") == ["c2"]


def test_the_offload_writes_the_pointer_stage_one_reads():
    from inqtrix.agents.kernel.projections.common import _offload_bulky_result

    world = _World("runS", [])
    world.deps.context_offload_chars = 50
    async def chunked(title, text):
        return [f"{PREFIX}_offloaded"]

    world.deps.append_context_archive_chunked = chunked
    text = run_on_configured_loop(
        _offload_bulky_result(
            world.deps, "long " * 40, tool="search_project_knowledge", reference_lines="- Evidence [K1]"
        )
    )

    assert archived_result_id(text, PREFIX) == f"{PREFIX}_offloaded"


def test_above_the_threshold_a_turn_changes_the_view_only_where_a_result_leaves_the_newest():
    """The cached prompt holds up to the result that leaves the newest three."""
    messages = [HumanMessage(content="assignment")]
    for i in range(1, 41):
        messages += [*_round(i, "search_project_knowledge", _archived(i)), AIMessage(content=f"noted {i}")]
    previous: list = []
    for n in range(1, len(messages) + 1):
        view = visible_view(messages[:n], None, trigger=2000, count=_per_message, scope=SCOPE)
        if _per_message(previous) >= 2000:
            stable = [index for index, m in enumerate(previous) if isinstance(m, ToolMessage)][-3]
            assert [m.content for m in view[:stable]] == [m.content for m in previous[:stable]], n
        previous = view

    assert len(_cleared(previous)) == 37


def test_stage_one_alone_keeps_the_view_under_the_trigger_without_a_summary():
    world = _World("runS", [_summary_turn("never")], trigger=3000)
    messages = _thread(
        *(_round(i, "search_project_knowledge", _archived(i, body=8000)) for i in range(1, 4)),
        *(_round(i, "web_search", f"R{i} short") for i in range(4, 7)),
    )
    seen: list = []

    response = _run(
        InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, messages, tools=[read_canvas]), seen
    )

    assert world.provider.calls == [] and world.events == [] and world.archives == []
    assert not hasattr(response, "command")
    assert _cleared(seen[0]) == ["c1", "c2", "c3"]


def test_stage_two_condenses_the_view_it_saw_and_archives_the_originals():
    world = _World("runS", [_summary_turn("Summary.")], trigger=3000)
    messages = _thread(
        *(_round(i, "search_project_knowledge", _archived(i, body=8000)) for i in range(1, 4)),
        *(_round(i, "web_search", f"R{i}PLAIN " + "y" * 8000) for i in range(4, 7)),
    )
    rid = "ref_0000000000000009"
    world.deps.evidence_refs[rid] = {"label": "K9"}
    _result(messages, "c1").artifact = {"evidence_ids": [rid]}
    seen: list = []

    response = _run(
        InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, messages, tools=[read_canvas]), seen
    )

    summary_input = world.provider.calls[0]["messages"][0]["content"]
    assert "Run evidence:" not in summary_input and rid not in summary_input
    assert "R1BODY" not in summary_input and "R4PLAIN" in summary_input
    assert f"Full text: read_canvas(artifact_id='{PREFIX}_part1')" in summary_input
    [(title, archived)] = world.archives
    assert "R1BODY" in archived and "R4PLAIN" in archived and "cleared from this view" not in archived
    record = response.command.update[COMPACTION_STATE]
    assert record["cutoff"] == len(messages) - 1
    assert [m.content for m in seen[0]] == [record["message"] + f"\n\nRun evidence: [K9] = {rid}.", "Continue."]


def test_a_compaction_is_told_through_the_segments_narrate():
    """The line goes through the segment's own narrate, the one place its form changes for every reader."""
    world = _World("runN", [_summary_turn("Summary one.")])
    told: list[dict] = []

    async def narrate(**line):
        told.append(line)

    context = dataclasses.replace(world.deps.segment_context(), narrate=narrate)
    _run(InqtrixCompactionMiddleware(keep_messages=1), world, _request(world, _messages("N1"), context=context), [])

    assert [line["template_key"] for line in told] == ["kernel_context_compacted"]
    assert world.narrations() == []
