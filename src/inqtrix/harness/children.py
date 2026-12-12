"""Starting the children of a run and waiting for them.

:func:`submit_child_once` submits a child through the host's port at most once per origin key: a caller that
runs again after a park finds the child it started instead of starting a second one. :func:`await_outcomes`
reads where the children stand and raises :class:`DeferredChildren` while any of them still runs, so the
runtime parks the run until all of them are terminal.

A child starts only under the rules of its parent's call and only in a workflow its parent's workflow
declares. The check of its depth and the share of the budget it reserves join here with the phases that
bring their rules.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.errors import ErrorCode, OperationError
from inqtrix.harness.contracts.ports import ChildRunPort
from inqtrix.harness.contracts.workflows import ChildOutcome, ChildRequest, ChildStatus, DeferredChildren

MAX_BATCH_ASSIGNMENTS = 3
"""How many children one call may start at once: a bounded fan-out, never a swarm.

The children of one call count against their user's cap of concurrent runs; the server warns at
startup when that cap is below this width.
"""


async def submit_child_once(ctx: ExecutionContext, port: ChildRunPort, request: ChildRequest) -> str:
    """Submit the child of *request* once and return its run id.

    Raises:
        OperationError: ``ErrorCode.POLICY_DENIED`` when the call has no rules or its workflow does not
            declare the child's; ``ErrorCode.RESOURCE_UNAVAILABLE`` when the run queue is full. Nothing was
            submitted.
    """
    if ctx.policy is None:
        raise OperationError(ErrorCode.POLICY_DENIED, "A child run starts only under the rules of its parent.")
    if request.workflow_id not in ctx.policy.child_workflows:
        raise OperationError(
            ErrorCode.POLICY_DENIED, f"The workflow of this run starts no child in {request.workflow_id}."
        )
    return await port.submit_once(ctx, request)


async def await_outcomes(
    ctx: ExecutionContext, port: ChildRunPort, child_run_ids: Sequence[str]
) -> tuple[ChildOutcome, ...]:
    """Where the children stand, once all of them are terminal.

    Raises:
        DeferredChildren: Some of the children still run; it names them.
    """
    outcomes = tuple([await port.outcome(ctx, child_run_id) for child_run_id in child_run_ids])
    pending = tuple(outcome.child_run_id for outcome in outcomes if outcome.status is ChildStatus.PENDING)
    if pending:
        raise DeferredChildren(pending)
    return outcomes


@dataclass(frozen=True)
class BoundChildren:
    """The children of one call in the segment *ctx*: started and awaited through the segment's port.

    The dispatcher binds one to every call whose segment has a child-run port (``HandlerContext.children``).
    """

    ctx: ExecutionContext
    port: ChildRunPort

    async def submit(self, request: ChildRequest) -> str:
        return await submit_child_once(self.ctx, self.port, request)

    async def find(self, origin_key: str) -> str | None:
        return await self.port.find(self.ctx, origin_key)

    async def wait(self, child_run_ids: Sequence[str]) -> tuple[ChildOutcome, ...]:
        return await await_outcomes(self.ctx, self.port, child_run_ids)
