"""What an operation asks the host per segment, answered from the kernel segment that runs the call.

The principal, the visibility of the actor, the run's guarded search provider and
the observer of provider retries stay with the host; the frozen context names the
subjects by their ids only. The kernel binds its segment's values for its model
loop, and every call through its one call path binds the segment it names, also
before and after that loop; the call carries the binding onto the event loop. A
context of another segment is refused: its subjects are not the ones bound here.
This seam lasts until the plugins get ports of their own.

The documents plugin has one: :class:`KernelAnalysisSources` answers its port from
the same binding.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from inqtrix.agents.kernel.deps import KernelDeps, acall_operation, bound_kernel_deps
from inqtrix.agents.run_access import segment_subjects
from inqtrix.exceptions import AgentCancelled
from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.errors import AuthorizationRevoked, ErrorCode, OperationError

log = logging.getLogger(__name__)


def _segment(ctx: ExecutionContext) -> KernelDeps:
    """The kernel deps bound to *ctx*'s segment; a context of another segment is refused."""
    deps = bound_kernel_deps()
    execution = getattr(deps, "execution", None)
    if execution is None or execution.segment_id != ctx.segment_id or execution.run_id != ctx.run_id:
        raise RuntimeError(
            f"No kernel segment is bound to the context of segment {ctx.segment_id}."
        )
    return deps


class KernelSegmentHost:
    """The host values of the kernel segment that runs an operation call."""

    def principal(self, ctx: ExecutionContext) -> Any:
        """The segment's actor; ``None`` for a static or anonymous run."""
        return _segment(ctx).principal

    def visible_to(self, ctx: ExecutionContext) -> Any:
        """The actor's visibility; ``None`` keeps the unfiltered view of those modes."""
        return _segment(ctx).visible_to

    def subjects(self, ctx: ExecutionContext) -> tuple[Any, ...] | None:
        """The actor's visibility, and the owner's where another editor continues the run."""
        deps = _segment(ctx)
        return segment_subjects(deps.visible_to, deps.owner_visible_to)

    def attached_skills(self, ctx: ExecutionContext) -> tuple[Any, ...]:
        """The skills the run was started with, at the revisions the segment admitted."""
        return _segment(ctx).attached_skills

    def search_provider(self, ctx: ExecutionContext) -> Any | None:
        """The run's search provider, guarded by its authority."""
        return _segment(ctx).search_provider

    def provider_retry_observer(
        self, ctx: ExecutionContext
    ) -> Callable[[dict[str, object]], None] | None:
        """The observer that shows one provider retry in the run's language."""
        return _segment(ctx).provider_retry_observer


@dataclass(frozen=True)
class KernelAnalysisFrame:
    """The bounds and the language of an analysis in a kernel segment (the documents plugin's ``AnalysisFrame``)."""

    max_windows: int
    max_parallel: int
    answer_language: Any


class KernelAnalysisSources:
    """The documents an analysis reads in the kernel segment that runs it (the documents plugin's port).

    Every read and citation is the host's own call of its knowledge operation through the one
    call path (:func:`~inqtrix.agents.kernel.deps.acall_operation`): it runs in a span of its own
    under the tool's and meets the checks and codes of any other read; reading here is no use of
    a source of its own (the call counts once, as the tool). A stop between two windows ends the
    analysis as a stop, never as a failed document.

    Args:
        document_limit: Documents one analysis reads at most.
    """

    def __init__(self, document_limit: int) -> None:
        self.document_limit = max(1, int(document_limit))

    async def read(self, ctx: ExecutionContext, payload: Mapping[str, object]) -> Any:
        return await self._call(ctx, "knowledge.document.read", payload)

    async def cite(self, ctx: ExecutionContext, payload: Mapping[str, object]) -> Any:
        return await self._call(ctx, "knowledge.document.cite", payload)

    @staticmethod
    async def _call(ctx: ExecutionContext, operation_id: str, payload: Mapping[str, object]) -> Any:
        try:
            return await acall_operation(_segment(ctx), operation_id, payload, purpose="document_analysis")
        except OperationError as exc:
            if exc.code is ErrorCode.CANCELLED:
                raise AgentCancelled("Document analysis cancelled.") from exc
            raise

    async def collection_documents(self, ctx: ExecutionContext) -> int | None:
        """Documents in the collections the run reaches, from the listing the approval card names them from.

        Tells an absence its population: the documents one call analysed are not the run's
        collections. A listing that fails names no population; a revoked authority ends the run.
        """
        try:
            output = await acall_operation(
                _segment(ctx), "knowledge.collections.list", {}, purpose="analysis_scope"
            )
        except AuthorizationRevoked:
            raise
        except Exception as exc:  # noqa: BLE001 - a reader fact, never a gate
            log.warning(
                "Document count of the run's collections unavailable (error_type=%s); "
                "the analysis names no population.",
                type(exc).__name__,
            )
            return None
        return sum(
            int(getattr(collection, "document_count", 0) or 0)
            for collection in getattr(output, "collections", [])
        )

    def claim_windows(self, ctx: ExecutionContext, wanted: int) -> int:
        return _segment(ctx).claim_document_windows(wanted)

    def frame(self, ctx: ExecutionContext) -> KernelAnalysisFrame:
        deps = _segment(ctx)
        return KernelAnalysisFrame(
            max_windows=int(deps.platform.document_analysis_max_windows),
            max_parallel=int(deps.platform.max_parallel_queries_per_task),
            answer_language=deps.answer_language,
        )
