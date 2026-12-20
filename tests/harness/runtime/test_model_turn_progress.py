"""A model turn reports through the run's progress scope ``("run", "model_turn")``.

The turn binds the scope for as long as it runs, where the segment has a progress publisher: it says
that it thinks, and the provider attempts of its call are the scope's liveness, counted by the observer
at the attempt hook. A compaction inside the turn says through the same scope that it compacts, and
the turn thinks again once the summary is folded.
"""

from __future__ import annotations

import dataclasses

import pytest

pytest.importorskip("langchain")

from langchain.agents.middleware.types import ModelResponse  # noqa: E402
from langchain_core.messages import AIMessage, HumanMessage  # noqa: E402

from inqtrix.harness.progress import current_progress  # noqa: E402
from inqtrix.harness.runtime.compaction import InqtrixCompactionMiddleware  # noqa: E402
from inqtrix.harness.runtime.middleware.model_turn import (  # noqa: E402
    COMPACTING_STAGE,
    MODEL_TURN_SCOPE_ID,
    THINKING_STAGE,
    KernelModelTurnMiddleware,
)
from tests._process_loop import run_on_configured_loop  # noqa: E402
from tests.harness.progress_probe import probe_publisher  # noqa: E402
from tests.harness.runtime.test_compaction import _messages, _request, _summary_turn, _World  # noqa: E402
from tests.providers.test_liveness_observer import _provider_call  # noqa: E402


def _reporting(world: _World):
    """*world*'s segment with a progress publisher, as the host opens a segment; the test pumps it."""
    publisher, clock, sent = probe_publisher()
    world.deps.execution = dataclasses.replace(world.deps.execution, progress=publisher)
    return publisher, sent


@pytest.mark.usefixtures("standalone_provider_calls")
def test_a_model_turn_binds_the_runs_progress_scope_with_its_provider_attempts_as_liveness():
    world = _World("runT", [])
    publisher, sent = _reporting(world)
    request = _request(world, [HumanMessage(content="What changed?")])
    bound = []

    async def model_call(_request):
        bound.append(current_progress())
        await _provider_call()
        await publisher.pump()  # the publisher's turn while the model works
        return ModelResponse(result=[AIMessage(content="Answer.")])

    async def turn() -> None:
        await KernelModelTurnMiddleware().awrap_model_call(request, model_call)
        await publisher.pump()

    run_on_configured_loop(turn())

    assert bound[0] is not None, "the model call ran outside the turn's progress scope"
    first, last = sent.frames[0], sent.frames[-1]
    assert (first.scope, first.scope_id, first.stage, first.final) == ("run", MODEL_TURN_SCOPE_ID, THINKING_STAGE, False)
    assert (first.liveness.provider_calls, first.liveness.retries) == (1, 0)
    assert (last.scope_id, last.final) == (MODEL_TURN_SCOPE_ID, True)


@pytest.mark.parametrize("reporting", [True, False], ids=["publisher", "no-publisher"])
def test_a_model_turn_writes_no_row_of_its_own(reporting: bool):
    """Its progress scope tells the turn: no durable row marks its start or its end, also without a publisher."""
    world = _World("runR", [])
    if reporting:
        _reporting(world)
    request = _request(world, [HumanMessage(content="What changed?")])

    async def model_call(_request):
        return ModelResponse(result=[AIMessage(content="Answer.")])

    run_on_configured_loop(KernelModelTurnMiddleware().awrap_model_call(request, model_call))

    assert world.events == []


class _PumpingModel:
    """The summary model of a compaction, with the publisher's turn while the summary call runs."""

    def __init__(self, model, publisher) -> None:
        self._model, self._publisher = model, publisher

    def bind_tools(self, *args, **kwargs):
        return _PumpingModel(self._model.bind_tools(*args, **kwargs), self._publisher)

    async def ainvoke(self, prompt, **kwargs):
        await self._publisher.pump()
        return await self._model.ainvoke(prompt, **kwargs)


def test_a_compaction_says_through_the_turn_that_it_compacts_and_the_turn_thinks_again_for_its_call():
    world = _World("runC", [_summary_turn("Summary one.")])
    publisher, sent = _reporting(world)
    world.model = _PumpingModel(world.model, publisher)
    request = _request(world, _messages("C1"))

    async def model_call(_request):
        await publisher.pump()  # the publisher's turn while the model works on the compacted view
        return ModelResponse(result=[AIMessage(content="Answer.")])

    async def turn() -> None:
        # The scope bound as the model turn binds it around the compaction.
        with publisher.bind("run", MODEL_TURN_SCOPE_ID) as reporter:
            reporter.update(stage=THINKING_STAGE)
            await InqtrixCompactionMiddleware(keep_messages=1).awrap_model_call(request, model_call)
        await publisher.pump()

    run_on_configured_loop(turn())

    assert world.compacted(), "the turn did not compact"
    assert [(frame.stage, frame.final) for frame in sent.frames] == [
        (COMPACTING_STAGE, False),
        (THINKING_STAGE, False),
        (THINKING_STAGE, True),
    ]
