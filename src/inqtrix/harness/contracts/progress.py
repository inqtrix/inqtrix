"""How a running operation reports where it stands: standard library only."""

from __future__ import annotations

from typing import Protocol


class ProgressReporter(Protocol):
    """The progress of one call, already bound to it; the handler passes no ids.

    Synchronous and non-blocking: a report writes the newest state and returns.
    """

    def update(
        self,
        *,
        stage: str | None = None,
        done: int | None = None,
        total: int | None = None,
    ) -> None:
        """Report the current stage and, where it is countable, how far it got."""
        ...

    def warn(self, code: str) -> None:
        """Report a warning by its code."""
        ...
