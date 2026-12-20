"""Token-budgeted slicing for document embedding requests.

The transport owns retries, backoff and admission across jobs. A slice
that cannot finish propagates its failure to the document's owner.

Ordering is the load-bearing invariant: the caller pairs vector ``i``
with chunk ``i`` positionally. Slices are submitted strictly
sequentially and concatenated in plan order, so no completion-order
race can reorder results; within one slice the provider's own
index-sort and count check apply (``_OpenAISDKEmbeddings._embed``).
"""

from __future__ import annotations

import functools
from collections.abc import Callable

from inqtrix import aio
from inqtrix.harness.contracts.errors import AgentCancelled
from inqtrix.providers.attempts import observe_retries
from inqtrix.providers.base import provider_cancel_scope
from inqtrix.providers.embeddings import EmbeddingProviderError

# ~25k tokens at the 4-chars/token heuristic used by quota metering
# (inqtrix.text.estimate_tokens). Below the smallest observed
# working request window and small enough that several slices fit into
# one quota minute; documents at or below ~50 default chunks go out as
# one request.
_MAX_SLICE_CHARS = 100_000


def plan_embedding_slices(
    texts: list[str], *, max_chars: int = _MAX_SLICE_CHARS
) -> list[slice]:
    """Greedily pack ``texts`` into contiguous, order-preserving slices.

    Every position lands in exactly one slice, slices cover the list in
    input order, and no slice exceeds ``max_chars`` unless a single text
    alone does — texts are never split, so an oversized text travels as
    its own slice of one.
    """
    if max_chars < 1:
        raise ValueError("max_chars must be positive")
    plan: list[slice] = []
    start = 0
    used = 0
    for position, text in enumerate(texts):
        length = len(text)
        if position > start and used + length > max_chars:
            plan.append(slice(start, position))
            start = position
            used = 0
        used += length
    if start < len(texts):
        plan.append(slice(start, len(texts)))
    return plan


async def embed_in_slices(
    texts: list[str],
    *,
    embed_fn: Callable[[list[str]], list[list[float]]],
    cancel_check: Callable[[], None] | None = None,
    on_batch: Callable[[int, int], None] | None = None,
    on_wait: Callable[[int, int], None] | None = None,
    max_chars: int = _MAX_SLICE_CHARS,
) -> list[list[float]]:
    """Submit each slice once. Relay transport waits from the provider thread."""
    plan = plan_embedding_slices(texts, max_chars=max_chars)
    total = len(plan)
    vectors: list[list[float]] = []
    cancelled: Exception | None = None

    def stop_requested() -> bool:
        nonlocal cancelled
        try:
            if cancel_check is not None:
                cancel_check()
        except Exception as exc:
            cancelled = exc
        return cancelled is not None

    def submit(number: int, part: slice) -> list[list[float]]:
        def waiting(notice):
            if on_wait is not None and notice["status_code"] == 429:
                on_wait(number, total)

        with observe_retries("embedding", waiting) as retries:
            result = embed_fn(texts[part])
        if on_batch is not None and retries.notices():
            on_batch(number, total)
        return result

    for number, part in enumerate(plan, start=1):
        if cancel_check is not None:
            cancel_check()
        if on_batch is not None:
            await aio.run_legacy_segment(functools.partial(on_batch, number, total))
        try:
            with provider_cancel_scope(stop_requested if cancel_check is not None else None):
                vectors.extend(await aio.run_provider_blocking(submit, number, part))
        except AgentCancelled:
            if cancelled is not None:
                raise cancelled
            raise
    if len(vectors) != len(texts):
        # Defense in depth for the pairing invariant. Deliberately not a
        # transient failure: a count drift is a contract violation, never
        # something a resume could fix.
        raise EmbeddingProviderError(
            f"Embedding slice concatenation mismatch: planned {len(texts)} "
            f"inputs, collected {len(vectors)} vectors"
        )
    return vectors
