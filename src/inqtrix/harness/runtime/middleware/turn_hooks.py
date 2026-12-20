"""A plugin's turn hook as the node before every model turn: the framework's side of ``TurnHook``.

A plugin imports no framework. Its hook reads a view of the turn and answers with a directive; this
adapter reads the view from the graph's state, adds the hook's note to the transcript under the flag the
hook names, and parks the run while the hook waits. Once the wait is answered, the node runs again and
asks the hook again.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage

from inqtrix.harness import PluginRegistry
from inqtrix.harness.contracts.plugins import TurnHook, TurnView
from inqtrix.harness.runtime.tool_binding import ToolHostFactory, wait_for_answer


class TurnHookMiddleware(AgentMiddleware):
    """One plugin hook before every model turn, under the node name the hook gives.

    Args:
        hook: The plugin's hook.
        host_for: The host of the segment a turn runs in, built from its context; the hook reads
            the segment's execution context from it.
        note_prefix: The first words of every note the runtime places in the transcript.
    """

    def __init__(self, hook: TurnHook, *, host_for: ToolHostFactory, note_prefix: str) -> None:
        super().__init__()
        self._hook = hook
        self._host_for = host_for
        self._note_prefix = note_prefix

    @property
    def name(self) -> str:
        return self._hook.node_name

    async def abefore_model(self, state: dict[str, Any], runtime: Any) -> dict[str, Any] | None:
        context = self._host_for(runtime.context).context()
        directive = await self._hook.before_model(turn_view(state.get("messages") or ()), context)
        if directive is None:
            return None
        if directive.waiting is not None:
            wait_for_answer(dict(directive.waiting))
            raise RuntimeError(f"{self._hook.node_name} still waits for the round its resume answered.")
        return {
            "messages": [
                HumanMessage(
                    content=f"{self._note_prefix.rstrip()}\n{directive.note}",
                    additional_kwargs={directive.flag: True},
                )
            ]
        }


def build_turn_middleware(
    catalog: PluginRegistry, host_for: ToolHostFactory, *, note_prefix: str
) -> list[TurnHookMiddleware]:
    """The turn hook of every plugin *catalog* declares, as the node before every model turn, in catalog order.

    The composition root passes the declarations, so every configuration compiles the same nodes. A plugin the
    start left out keeps its hook over stand-ins for its ports; its hook reaches them only for work of its own
    plugin, which such a run cannot hold.
    """
    return [TurnHookMiddleware(hook, host_for=host_for, note_prefix=note_prefix) for hook in catalog.turn_hooks()]


def turn_view(messages: Sequence[Any]) -> TurnView:
    """The flags of the notes the server placed in the transcript; a user's words arrive as content only."""
    return TurnView(
        flags=frozenset(
            key
            for message in messages
            if isinstance(message, HumanMessage)
            for key, value in (message.additional_kwargs or {}).items()
            if value is True
        )
    )
