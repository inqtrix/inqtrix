"""The vocabulary of sources and evidence of the kernel: standard library only."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal


class SourceKind(StrEnum):
    """The kind of source an operation reaches; the run's source policy switches each kind on or off."""

    WEB = "web"
    KNOWLEDGE = "knowledge"
    EDITOR = "editor"
    CONTEXT = "context"


WebRecency = Literal["day", "week", "month", "year"]
"""The time windows a web search may be narrowed to; the one list of them."""

EVIDENCE_READ_WINDOW_CHARS = 20_000
"""Material characters per explicit evidence read, independent of bulk offload.

The reply publishes the actual range and continuation. Offsets count Unicode
code points, not bytes or estimated tokens; every continuation checks the
rendered document's fingerprint after the caller reauthorizes its origins.
"""


@dataclass(frozen=True, slots=True)
class RetainedEvidence:
    """What the runs a read names retained of their evidence, as the evidence store read it.

    Attributes:
        ledgers: The search ledger of each readable run, by run id; empty for a run that kept none.
        unavailable: The runs that are no longer readable or have no completed result, in the order named.
    """

    ledgers: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    unavailable: tuple[str, ...] = ()
