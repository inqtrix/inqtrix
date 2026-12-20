"""The payload of ``inqtrix.agent.review.findings``: what a run's review found, as data.

The review's substance is the passages it objected to and what is wrong with each; a reader can check
those against the text. They travel as their own durable type, and as data only: the surface writes the
row's words (its title with the count, the line of a finding the revision left standing) from its own
texts, so the payload holds no label and no sentence of the server.

``finding`` and ``quote`` are a model's text and pass the run's reader guard before they are sent
(``inqtrix.agents.kernel.review_pass.emit_review_findings``, listed in ``inqtrix.agents.reader_surfaces``).
Standard library and pydantic only.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ReviewFinding(BaseModel):
    """One passage the review objected to; the list stands in the verdict's order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    target: str
    """The output the passage stands in: ``chat`` or a canvas artifact id."""
    finding: str
    """What is wrong with the passage, in reader words."""
    quote: str
    """The passage as the output holds it."""
    marked: bool = False
    """The finding asked for no revision: its passage stays as written."""


class UnappliedFinding(BaseModel):
    """One finding the revision left standing, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    target: str
    """The output the finding concerns: ``chat`` or a canvas artifact id."""
    finding: str
    """What is wrong with the passage, in reader words."""
    reason: str
    """Why it was not applied: one code of the review's naming reasons
    (``inqtrix.agents.kernel.review_edits.FINDING_REASONS``), never a sentence."""


class ReviewFindingsPayload(BaseModel):
    """What one ``inqtrix.agent.review.findings`` event carries.

    A review sends it at most twice: its findings before the revision call, so they stay visible when the
    revision fails or changes nothing, and the findings the revision left standing after it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    findings: tuple[ReviewFinding, ...] = ()
    """The located findings and those that asked for no revision, in verdict order."""
    unapplied: tuple[UnappliedFinding, ...] = ()
    """The findings the revision left standing, in verdict order."""
    revision: Literal["discarded", "partially_discarded"] | None = None
    """With ``unapplied``: whether the revision was discarded wholly or partly."""
