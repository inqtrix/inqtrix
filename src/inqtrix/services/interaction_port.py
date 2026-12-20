"""The clarification rounds of one run over the control store, as the kernel's interaction port.

The host that asks builds the round with the round logic of the agents
(:func:`~inqtrix.agents.clarification.build_clarification`) and checks its
text as reader text; the port stores the finished round for its own run and
reads it back.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass

from inqtrix.agents.limit_contract import parse_limit_gate
from inqtrix.harness.contracts.control import AgentControlStore
from inqtrix.harness.contracts.ports import ClarificationRecord


@dataclass(frozen=True)
class ServiceInteractionPort:
    """The clarification rounds of *run_id* in *control* (an ``InteractionPort``).

    Attributes:
        control: The control store that holds the rounds.
        run_id: The run whose user the rounds ask.
        fence_attempt: The claim attempt a write must still hold; ``None`` where the run cannot be
            reclaimed. The durable store checks it where the round is stored.
    """

    control: AgentControlStore
    run_id: str
    fence_attempt: int | None = None

    async def question_rounds(self) -> tuple[ClarificationRecord, ...]:
        """The run's own questions, excluding budget decisions."""
        return tuple(
            row for row in await self.control.list_clarifications(self.run_id)
            if parse_limit_gate(row) is None
        )

    async def ensure_clarification(self, clarification: ClarificationRecord) -> ClarificationRecord:
        """The round under *clarification*'s id: the stored one where it exists, else *clarification*, stored pending.

        The round is stored for this port's run, whatever run the caller named. The store decides
        whether the round exists, in one call.

        Raises:
            RunAttemptFenced: The run is no longer this segment's to write.
        """
        return await self.control.create_clarification(
            dataclasses.replace(clarification, run_id=self.run_id), expected_run_attempt=self.fence_attempt
        )

    async def get(self, clarification_id: str) -> ClarificationRecord:
        """The round as it stands; raises ``ClarificationNotFound`` for a round the run never asked."""
        return await self.control.get_clarification(self.run_id, clarification_id)
