"""The clarification rounds of one run over the control store, as the kernel's interaction port.

The host that asks builds the round with the round logic of the agents
(:func:`~inqtrix.agents.clarification.build_clarification`) and checks its
text as reader text; the port stores the finished round for its own run and
reads it back.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass

from inqtrix.agents.control_ports import AgentControlStore
from inqtrix.harness.contracts.ports import ClarificationNotFound, ClarificationRecord


@dataclass(frozen=True)
class ServiceInteractionPort:
    """The clarification rounds of *run_id* in *control* (an ``InteractionPort``).

    Attributes:
        control: The control store that holds the rounds.
        run_id: The run whose user the rounds ask.
    """

    control: AgentControlStore
    run_id: str

    async def ensure_clarification(self, clarification: ClarificationRecord) -> ClarificationRecord:
        """The round under *clarification*'s id: the stored one where it exists, else *clarification*, stored pending.

        The round is stored for this port's run, whatever run the caller named.
        """
        try:
            return await self.control.get_clarification(self.run_id, clarification.clarification_id)
        except ClarificationNotFound:
            pass
        return await self.control.create_clarification(dataclasses.replace(clarification, run_id=self.run_id))

    async def get(self, clarification_id: str) -> ClarificationRecord:
        """The round as it stands; raises ``ClarificationNotFound`` for a round the run never asked."""
        return await self.control.get_clarification(self.run_id, clarification_id)
