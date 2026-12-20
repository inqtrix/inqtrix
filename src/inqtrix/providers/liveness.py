"""The liveness of a running scope, counted where every provider attempt passes.

:class:`LivenessObserver` stands at the provider attempt hook (``providers.attempts``) for every
context. It counts each model and search request, each retry a failed request announced, and
the time of the last activity into the count the running scope bound
(``harness.contracts.progress.bind_liveness``); the publisher sends that count as the scope's
``liveness``. Where no scope bound a count, it counts nothing.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from inqtrix.harness.contracts.budget import current_budget_report
from inqtrix.harness.contracts.progress import LivenessCount, current_liveness

if TYPE_CHECKING:
    from inqtrix.providers.attempts import AttemptInfo, AttemptOutcome


class LivenessObserver:
    """Counts the attempts, the retries and the last activity of the bound scope: numbers only, never prose.

    An attempt observer: synchronous, O(1), never I/O. The count bound where an attempt begins
    is its ticket, so the attempt's end lands where its start did.
    """

    __slots__ = ("_clock",)

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock

    def before_attempt(self, info: AttemptInfo) -> object:
        count = current_liveness()
        if count is not None:
            report = current_budget_report()
            if report is not None:
                count.budget = report.latest
            count.attempt_started(self._clock())
        return count

    def after_attempt(self, ticket: object, outcome: AttemptOutcome) -> None:
        report = current_budget_report()
        budget = report.after_attempt() if report is not None else None
        if isinstance(ticket, LivenessCount):
            ticket.budget = budget
            ticket.attempt_ended(self._clock(), retried=outcome.retry is not None)
