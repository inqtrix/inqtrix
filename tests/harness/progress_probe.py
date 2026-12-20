"""A clock the test moves and a recorder of what a progress publisher sends."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from inqtrix.harness.contracts.progress import ProgressPayload
from inqtrix.harness.progress import ProgressPublisher


class Clock:
    """The publisher's clock, moved by the test: no frame waits for real time.

    Steps of an eighth of a second stay exact in binary, so eight of them make a second.
    """

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Sent:
    """Every bundle the publisher sent, in order."""

    def __init__(self) -> None:
        self.bundles: list[list[ProgressPayload]] = []

    async def __call__(self, frames: Sequence[ProgressPayload]) -> None:
        self.bundles.append(list(frames))

    @property
    def frames(self) -> list[ProgressPayload]:
        return [frame for bundle in self.bundles for frame in bundle]


def probe_publisher(**options: object) -> tuple[ProgressPublisher, Clock, Sent]:
    """A publisher on a clock the test moves, with what it sends recorded."""
    clock, sent = Clock(), Sent()
    return ProgressPublisher(sent, clock=clock, **options), clock, sent  # type: ignore[arg-type]


async def loop_turns(count: int = 5) -> None:
    """Let the loop run what is ready, while no time passes."""
    for _ in range(count):
        await asyncio.sleep(0)
