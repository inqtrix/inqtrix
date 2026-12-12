"""What the documents plugin reads of the host: the documents of an analysis, its budget and its frame.

The host implements :class:`AnalysisSourcesPort` (the kernel: ``agents.kernel.segment_host.KernelAnalysisSources``);
the plugin never imports it. An analysis reads its documents through the knowledge operations of the one call
path, as the host's own calls, so every read meets the checks, spans and codes of any other read.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.prompt_language import AnswerLanguage


class AnalysisFrame(Protocol):
    """The bounds and the language of one analysis, as the segment that runs it sets them."""

    @property
    def max_windows(self) -> int:
        """Windows one analysis reads at most."""
        ...

    @property
    def max_parallel(self) -> int:
        """Window calls of one analysis at the same time."""
        ...

    @property
    def answer_language(self) -> AnswerLanguage:
        """The run's answer language; every window prompt opens with its directive."""
        ...


class AnalysisSourcesPort(Protocol):
    """The documents one analysis reads, the run's window budget and the analysis's frame.

    Attributes:
        document_limit: Documents one analysis reads at most; the tool's description states it, and the
            check of a call refuses more.
    """

    document_limit: int

    async def read(self, ctx: ExecutionContext, payload: Mapping[str, object]) -> Any:
        """One window of a document (``knowledge.document.read``), as the host's own call.

        Raises:
            OperationError: The read failed; the analysis names the failure on its document.
            AgentCancelled: The run was stopped.
        """
        ...

    async def cite(self, ctx: ExecutionContext, payload: Mapping[str, object]) -> Any:
        """The check of quotes against a document (``knowledge.document.cite``), as the host's own call.

        Raises:
            OperationError: The citation failed; the analysis names the failure on its document.
            AgentCancelled: The run was stopped.
        """
        ...

    async def collection_documents(self, ctx: ExecutionContext) -> int | None:
        """Documents in the collections the run reaches, or ``None`` when that is not known."""
        ...

    def claim_windows(self, ctx: ExecutionContext, wanted: int) -> int:
        """Up to *wanted* windows from the run's window budget; what is granted stays booked, read or not."""
        ...

    def frame(self, ctx: ExecutionContext) -> AnalysisFrame:
        """The bounds and the language of an analysis in *ctx*'s segment."""
        ...
