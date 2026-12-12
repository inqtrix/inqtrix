"""Vector-index port: chunk vectors only, keyed by chunk id.

The Postgres-canonical knowledge store keeps collections/documents/chunks
relationally (the source of truth) and delegates ONLY the embedding
vectors to a :class:`VectorIndex`. This is the standard split — Postgres
is the canonical store, the vector DB is a derived index holding vectors
plus a lean payload (just the keys needed to filter and to join back to
the canonical rows).

Two implementations:

* ``QdrantVectorIndex`` (in :mod:`inqtrix.knowledge.stores.qdrant_store`)
  — dense + optional BM25 sparse, persistent.

The port is async to match the knowledge store; the Qdrant client calls
run off the event loop via ``asyncio.to_thread``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable



@dataclass(frozen=True)
class ChunkVector:
    """One chunk's dense vector plus the text the sparse branch needs.

    Attributes:
        chunk_id: Canonical chunk id (``kch_...``) — the join key back to
            the Postgres ``knowledge_chunks`` row.
        dense: The dense embedding for the chunk.
        text: The embedded chunk text; a hybrid index recomputes its BM25
            sparse vector from this. Dense-only indexes ignore it.
        generation_id: Physical index generation this point belongs to.
            ``None`` is the explicit legacy generation, not a wildcard.
        revision_id: Immutable document revision this point represents.
            ``None`` is the explicit legacy revision, not a wildcard.
    """

    chunk_id: str
    dense: tuple[float, ...]
    text: str = field(default="", repr=False)
    generation_id: str | None = None
    revision_id: str | None = None


@dataclass(frozen=True)
class VectorSearchScope:
    """Canonical active vector scope for one logical collection.

    A collection generation is selected atomically in Postgres.  Document
    revisions are selected independently inside that generation.  Passing both
    selectors into the vector index prevents unpublished points from competing
    in nearest-neighbour or sparse ranking before canonical hydration runs.

    ``generation_id=None`` matches only points whose generation payload is
    absent/null.  Likewise, legacy documents are explicitly named in
    ``legacy_document_ids`` and match only points without a revision payload.
    ``legacy_payload_chunk_ids`` is narrower still: it is populated only
    while the migration-marked compatibility generation is active and admits
    old points that predate *both* payload fields for those exact verified
    canonical chunk ids.
    Canonical hydration still requires the active generation/revision and a
    verified source span.  None of these values means "all".
    """

    collection_id: str
    generation_id: str | None
    active_revision_ids: tuple[str, ...] = ()
    legacy_document_ids: tuple[str, ...] = ()
    legacy_payload_chunk_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class VectorPointRef:
    """Lean identity of one derived point returned by reconciliation scroll."""

    chunk_id: str
    collection_id: str
    document_id: str
    generation_id: str | None = None
    revision_id: str | None = None


@dataclass(frozen=True)
class VectorHit:
    """One scored vector match (the chunk id + similarity score).

    The knowledge store hydrates the chunk text/source_text and document
    title from Postgres for these ids — the vector index never carries
    that content.
    """

    chunk_id: str
    score: float


@runtime_checkable
class VectorIndex(Protocol):
    """Dense (+ optional sparse) vector store keyed by canonical chunk id."""

    @property
    def supports_hybrid(self) -> bool:
        """Whether a lexical (BM25) branch is configured for hybrid search."""
        ...

    async def is_available(self) -> bool:
        """Return whether the backing vector service is reachable now."""
        ...

    async def ensure_model(
        self, *, embedding_model: str, embedding_dim: int
    ) -> None:
        """Prepare the per-model index space (no-op if already present)."""
        ...

    async def upsert(
        self,
        *,
        embedding_model: str,
        collection_id: str,
        document_id: str,
        vectors: list[ChunkVector],
    ) -> None:
        """Insert/replace the vectors for one document's chunks."""
        ...

    async def delete_document(
        self, *, embedding_model: str, document_id: str
    ) -> None:
        """Remove all chunk vectors of one document."""
        ...

    async def count_document(
        self, *, embedding_model: str, document_id: str
    ) -> int:
        """Count one logical document's residual points after deletion."""
        ...

    async def delete_chunks(
        self, *, embedding_model: str, chunk_ids: list[str]
    ) -> None:
        """Remove exactly the identified vectors after an atomic pointer swap."""
        ...

    async def count_chunks(
        self, *, embedding_model: str, chunk_ids: list[str]
    ) -> int:
        """Count exactly identified points for deletion verification."""
        ...

    async def count_generation(
        self,
        *,
        embedding_model: str,
        collection_id: str,
        generation_id: str,
    ) -> int:
        """Count every point in one logical collection generation."""
        ...

    async def delete_generation(
        self,
        *,
        embedding_model: str,
        collection_id: str,
        generation_id: str,
    ) -> None:
        """Delete one exact logical generation without a large id payload."""
        ...

    async def count_generation_document(
        self,
        *,
        embedding_model: str,
        collection_id: str,
        generation_id: str,
        document_id: str,
    ) -> int:
        """Count one document's points inside an exact shadow generation."""
        ...

    async def delete_generation_document(
        self,
        *,
        embedding_model: str,
        collection_id: str,
        generation_id: str,
        document_id: str,
    ) -> None:
        """Delete one document scope, including points unknown to Postgres."""
        ...

    def point_ids_for_chunks(self, chunk_ids: list[str]) -> list[str]:
        """Return stable physical point identifiers for a cleanup manifest."""
        ...

    async def delete_collection(
        self, *, embedding_model: str, collection_id: str
    ) -> None:
        """Remove all chunk vectors of one logical collection."""
        ...

    async def count_collection(
        self, *, embedding_model: str, collection_id: str
    ) -> int:
        """Count a logical collection's residual points after deletion."""
        ...

    async def search(
        self,
        *,
        embedding_model: str,
        query_embedding: list[float],
        scopes: list[VectorSearchScope],
        top_k: int,
    ) -> list[VectorHit]:
        """Dense nearest-neighbour search within canonical active scopes."""
        ...

    async def hybrid_search(
        self,
        *,
        embedding_model: str,
        query_text: str,
        query_embedding: list[float],
        scopes: list[VectorSearchScope],
        top_k: int,
    ) -> list[VectorHit]:
        """Fused dense + sparse search (only when ``supports_hybrid``)."""
        ...

    async def scroll_chunk_groups(
        self, *, embedding_model: str
    ) -> set[tuple[str, str]]:
        """Distinct ``(collection_id, document_id)`` groups present in the
        model's vector space. The reverse-reconcile input: the canonical store
        diffs this against its Postgres rows to find vectors whose document was
        deleted (cross-store deletes are non-atomic, so a crash can strand
        them)."""
        ...

    async def scroll_chunk_points(
        self, *, embedding_model: str
    ) -> list[VectorPointRef]:
        """Return every point identity in one model space for exact reconcile."""
        ...
