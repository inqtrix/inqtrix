"""Fail-closed restart guard of the agent kernel.

LangGraph checkpoints are a resumability cache; durable control rows and
child runs are the evidence that execution already started.  A missing
checkpoint is safe to treat as a fresh run only when every evidence source
was read successfully and all of them are empty.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol

from inqtrix.harness.contracts.control import AgentControlStore


class ChildRuns(Protocol):
    """The run store as the guard reads it: the child runs a run started."""

    async def achildren(self, run_id: str) -> Sequence[Any]:
        """The child runs of *run_id*."""
        ...


class CheckpointRestartUnsafe(RuntimeError):
    """A checkpoint-less agent run cannot be proven to be fresh."""


async def ensure_checkpoint_restart_safe(
    run_id: str,
    *,
    control: AgentControlStore,
    run_store: ChildRuns,
) -> None:
    """Allow a checkpoint-less start only after a complete empty probe.

    The function deliberately evaluates every source instead of returning
    after the first hit.  This makes the decision one conservative unit: a
    later store failure wins over an earlier successful read and prevents a
    potentially destructive restart.

    Args:
        run_id: Root agent run whose checkpoint is absent.
        control: Canonical gate, clarification and artifact store.
        run_store: Canonical child-run store.

    Raises:
        CheckpointRestartUnsafe: Negotiated/executed state exists, or any
            source could not be read with certainty.
    """
    try:
        approvals = await control.list_approvals(run_id)
        clarifications = await control.list_clarifications(run_id)
        artifacts, _cursor = await control.list_artifacts(run_id, limit=1)
        children = await run_store.achildren(run_id)
    except Exception as exc:
        raise CheckpointRestartUnsafe(
            ("Checkpoint status for this agent run could not be fully verified; the run "
            "will not be restarted because its prior state is uncertain.")
        ) from exc

    if approvals or clarifications or artifacts or children:
        raise CheckpointRestartUnsafe(
            ("The checkpoint for this agent run was lost; the run cannot resume. Start "
            "the assignment as a new run; control and artifact data are retained.")
        )
