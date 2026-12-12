"""At most one call that halts the segment runs per model turn.

A call that waits for the user (a question, a skill that asks for its inputs) wins over a
call that starts children, and of several such calls the first one runs; the guard answers
the others before anything is dispatched. The approval rules ask nothing about a call the
guard answers: one authority per call.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

from inqtrix.agents.kernel.middleware import KernelChildBatchGuardMiddleware, held_calls
from tests._catalog import StandIn, catalog, gate_table
from tests._process_loop import run_on_configured_loop


@pytest.fixture(autouse=True)
def bound_segment():
    """The guard reads which calls halt from the catalog of the segment it runs in, as in a run."""
    from inqtrix.agents.kernel.deps import KernelDeps, set_kernel_deps

    set_kernel_deps(KernelDeps(
        run_id="run_turn_guard", control=None, platform=None, llm=None, model=None, reasoning_effort=None,
        timeout=1, plugin_registry=catalog(host=StandIn("segment host")),
    ))
    yield
    set_kernel_deps(None)


def _turn(*names: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"id": f"call_{index}", "name": name, "args": {}, "type": "tool_call"} for index, name in enumerate(names)],
    )


@pytest.mark.parametrize(
    ("names", "held", "kept"),
    [
        (("ask_user", "ask_user"), ["call_1"], "call_0"),
        (("load_skill", "delegate_batch"), ["call_1"], "call_0"),
        (("ask_user", "load_skill"), ["call_1"], "call_0"),
        (("delegate_batch", "load_skill"), ["call_0"], "call_1"),
        (("run_web_research",), [], "call_0"),
        (("run_web_research", "delegate_batch"), ["call_0", "call_1"], None),
        (("web_instant", "ask_user"), [], "call_1"),
        (("web_instant", "read_canvas"), [], None),
    ],
    ids=[
        "two-questions", "skill-and-batch", "question-and-skill", "batch-and-skill", "one-child",
        "two-children", "question-next-to-a-search", "nothing-that-halts",
    ],
)
def test_one_call_that_halts_runs_and_the_others_are_held(names, held, kept):
    calls, runs = held_calls(_turn(*names))

    assert [call["id"] for call in calls] == held
    assert (runs["id"] if runs is not None else None) == kept


def test_a_second_question_in_one_turn_is_answered_before_dispatch():
    update = run_on_configured_loop(KernelChildBatchGuardMiddleware().aafter_model({"messages": [_turn("ask_user", "ask_user")]}, None))

    assert update is not None
    (answer,) = update["messages"][1:]
    assert (answer.tool_call_id, answer.status) == ("call_1", "error")
    assert answer.content == (
        "Only one call that waits for the user fits into ONE turn: ask_user runs now; "
        "call ask_user again in the next turn if it is still needed."
    )


def test_a_skill_that_waits_for_its_inputs_wins_over_a_batch_of_subtasks():
    """Submitted first, the children would run on behind two interrupts of one segment."""
    update = run_on_configured_loop(KernelChildBatchGuardMiddleware().aafter_model({"messages": [_turn("load_skill", "delegate_batch")]}, None))

    assert update is not None
    (answer,) = update["messages"][1:]
    assert answer.tool_call_id == "call_1"
    assert answer.content.startswith("A clarifying question and a subtask do not fit into ONE turn: load_skill runs now;")


def test_a_held_call_asks_for_no_approval_and_the_one_that_runs_does():
    """A card for a held call could never take effect, and a rejection would answer it twice."""
    when = gate_table("strict")["load_skill"]["when"]

    def _request(turn: AIMessage, index: int) -> SimpleNamespace:
        return SimpleNamespace(tool_call=turn.tool_calls[index], state={"messages": [turn]})

    held_turn = _turn("ask_user", "load_skill")
    running_turn = _turn("load_skill", "ask_user")
    assert when(_request(held_turn, 1)) is False
    assert when(_request(running_turn, 0)) is True
