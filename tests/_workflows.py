"""A runner a test brings, as the declared workflow a run service or a stream runs."""

from __future__ import annotations

import inspect
from typing import Any

from inqtrix.harness.contracts.workflows import WorkflowDefinition
from inqtrix.legacy_lane import LegacyLaneRunner


class _OnLane(LegacyLaneRunner):
    """A test's synchronous runner, run on the transition lane as an engine runs."""

    def __init__(self, runner: Any) -> None:
        self.runner = runner

    def run_sync(self, request: Any, *, runtime: Any, context: Any) -> Any:
        return self.runner.run(request, runtime=runtime, context=context)


def awaited_runner(runner: Any) -> Any:
    """*runner* as the segment awaits it: a synchronous ``run`` goes on the transition lane."""
    if isinstance(runner, LegacyLaneRunner) or inspect.iscoroutinefunction(runner.run):
        return runner
    return _OnLane(runner)


def workflow_of(runner: Any, workflow_id: str = "research", *, terminal_node: str = "answer") -> WorkflowDefinition:
    """*runner* declared as *workflow_id*; like the real definition, only the agent kernel drops the research metrics."""
    return WorkflowDefinition(
        workflow_id=workflow_id,
        contract_version=1,
        display_name=workflow_id,
        supports_chat_completions=True,
        terminal_node=terminal_node,
        runner=awaited_runner(runner),
        research_metrics=workflow_id != "agent_kernel",
    )
