"""The in-process dense vector index the tests use as a double.

No deployment builds it: beside Postgres the vectors live in Qdrant, and the
start refuses an index in memory there. Vectors are lost with the process.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass

from inqtrix import aio
from inqtrix.knowledge.stores.vector_index import ChunkVector, VectorHit, VectorPointRef, VectorSearchScope


def _cosine(a: tuple[float, ...], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


@dataclass
class _MemoryEntry:
    dense: tuple[float, ...]
    collection_id: str
    document_id: str
    embedding_model: str
    generation_id: str | None
    revision_id: str | None



class MemoryVectorIndex:
    """In-process dense cosine vector index (zero infrastructure).

    Vectors live in a thread-safe dict keyed by chunk id; search is exact
    O(vectors) cosine over the scoped collections, mirroring the
    in-memory knowledge store's honesty about scale. Lost on restart and
    rebuildable from the canonical text via reindex. Dense-only — it does
    not advertise the hybrid capability.
    """

    def __init__(self) -> None:
        self._entries: dict[str, _MemoryEntry] = {}
        self._lock = threading.RLock()

    @property
    def supports_hybrid(self) -> bool:
        return False

    async def is_available(self) -> bool:
        """In-memory vectors are available whenever the process is alive."""
        return True

    async def ensure_model(
        self, *, embedding_model: str, embedding_dim: int
    ) -> None:
        # Nothing to prepare for an in-process dict.
        return None

    async def upsert(
        self,
        *,
        embedding_model: str,
        collection_id: str,
        document_id: str,
        vectors: list[ChunkVector],
    ) -> None:
        with self._lock:
            for vector in vectors:
                self._entries[vector.chunk_id] = _MemoryEntry(
                    dense=tuple(vector.dense),
                    collection_id=collection_id,
                    document_id=document_id,
                    embedding_model=embedding_model,
                    generation_id=vector.generation_id,
                    revision_id=vector.revision_id,
                )

    async def delete_document(
        self, *, embedding_model: str, document_id: str
    ) -> None:
        with self._lock:
            doomed = [
                chunk_id
                for chunk_id, entry in self._entries.items()
                if entry.document_id == document_id
            ]
            for chunk_id in doomed:
                del self._entries[chunk_id]

    async def count_document(
        self, *, embedding_model: str, document_id: str
    ) -> int:
        with self._lock:
            return sum(
                1
                for entry in self._entries.values()
                if entry.embedding_model == embedding_model
                and entry.document_id == document_id
            )

    async def delete_chunks(
        self, *, embedding_model: str, chunk_ids: list[str]
    ) -> None:
        with self._lock:
            for chunk_id in chunk_ids:
                entry = self._entries.get(chunk_id)
                if entry is not None and entry.embedding_model == embedding_model:
                    del self._entries[chunk_id]

    async def count_chunks(
        self, *, embedding_model: str, chunk_ids: list[str]
    ) -> int:
        wanted = set(chunk_ids)
        if not wanted:
            return 0
        with self._lock:
            return sum(
                1
                for chunk_id, entry in self._entries.items()
                if chunk_id in wanted
                and entry.embedding_model == embedding_model
            )

    async def count_generation(
        self,
        *,
        embedding_model: str,
        collection_id: str,
        generation_id: str,
    ) -> int:
        with self._lock:
            return sum(
                1
                for entry in self._entries.values()
                if entry.embedding_model == embedding_model
                and entry.collection_id == collection_id
                and entry.generation_id == generation_id
            )

    async def delete_generation(
        self,
        *,
        embedding_model: str,
        collection_id: str,
        generation_id: str,
    ) -> None:
        with self._lock:
            doomed = [
                chunk_id
                for chunk_id, entry in self._entries.items()
                if entry.embedding_model == embedding_model
                and entry.collection_id == collection_id
                and entry.generation_id == generation_id
            ]
            for chunk_id in doomed:
                del self._entries[chunk_id]

    async def count_generation_document(
        self,
        *,
        embedding_model: str,
        collection_id: str,
        generation_id: str,
        document_id: str,
    ) -> int:
        with self._lock:
            return sum(
                1
                for entry in self._entries.values()
                if entry.embedding_model == embedding_model
                and entry.collection_id == collection_id
                and entry.generation_id == generation_id
                and entry.document_id == document_id
            )

    async def delete_generation_document(
        self,
        *,
        embedding_model: str,
        collection_id: str,
        generation_id: str,
        document_id: str,
    ) -> None:
        with self._lock:
            doomed = [
                chunk_id
                for chunk_id, entry in self._entries.items()
                if entry.embedding_model == embedding_model
                and entry.collection_id == collection_id
                and entry.generation_id == generation_id
                and entry.document_id == document_id
            ]
            for chunk_id in doomed:
                del self._entries[chunk_id]

    def point_ids_for_chunks(self, chunk_ids: list[str]) -> list[str]:
        return list(chunk_ids)

    async def delete_collection(
        self, *, embedding_model: str, collection_id: str
    ) -> None:
        with self._lock:
            doomed = [
                chunk_id
                for chunk_id, entry in self._entries.items()
                if entry.collection_id == collection_id
            ]
            for chunk_id in doomed:
                del self._entries[chunk_id]

    async def count_collection(
        self, *, embedding_model: str, collection_id: str
    ) -> int:
        with self._lock:
            return sum(
                1
                for entry in self._entries.values()
                if entry.embedding_model == embedding_model
                and entry.collection_id == collection_id
            )

    async def search(
        self,
        *,
        embedding_model: str,
        query_embedding: list[float],
        scopes: list[VectorSearchScope],
        top_k: int,
    ) -> list[VectorHit]:
        by_collection = {scope.collection_id: scope for scope in scopes}
        with self._lock:
            entries = [
                (chunk_id, entry.dense)
                for chunk_id, entry in self._entries.items()
                if entry.embedding_model == embedding_model
                and _memory_entry_is_active(chunk_id, entry, by_collection)
            ]
        return await aio.run_blocking(_ranked_hits, entries, query_embedding, top_k)

    async def hybrid_search(
        self,
        *,
        embedding_model: str,
        query_text: str,
        query_embedding: list[float],
        scopes: list[VectorSearchScope],
        top_k: int,
    ) -> list[VectorHit]:
        # Dense-only index: callers dispatch on ``supports_hybrid`` and
        # never reach this. Failing loud beats a silent dense fallback.
        raise NotImplementedError(
            "MemoryVectorIndex is dense-only (supports_hybrid is False)"
        )

    async def scroll_chunk_groups(
        self, *, embedding_model: str
    ) -> set[tuple[str, str]]:
        with self._lock:
            return {
                (entry.collection_id, entry.document_id)
                for entry in self._entries.values()
                if entry.embedding_model == embedding_model
            }

    async def scroll_chunk_points(
        self, *, embedding_model: str
    ) -> list[VectorPointRef]:
        with self._lock:
            return [
                VectorPointRef(
                    chunk_id=chunk_id,
                    collection_id=entry.collection_id,
                    document_id=entry.document_id,
                    generation_id=entry.generation_id,
                    revision_id=entry.revision_id,
                )
                for chunk_id, entry in self._entries.items()
                if entry.embedding_model == embedding_model
            ]


def _ranked_hits(
    entries: list[tuple[str, tuple[float, ...]]],
    query_embedding: list[float],
    top_k: int,
) -> list[VectorHit]:
    """Score and order: pure Python over every entry, so never on the loop."""
    hits = [
        VectorHit(chunk_id=chunk_id, score=_cosine(dense, query_embedding))
        for chunk_id, dense in entries
    ]
    hits.sort(key=lambda hit: hit.score, reverse=True)
    return hits[: max(0, top_k)]


def _memory_entry_is_active(
    chunk_id: str,
    entry: _MemoryEntry,
    by_collection: dict[str, VectorSearchScope],
) -> bool:
    """Apply the same exact generation/revision contract as Qdrant."""

    scope = by_collection.get(entry.collection_id)
    if scope is None:
        return False
    if (
        entry.generation_id is None
        and entry.revision_id is None
        and chunk_id in scope.legacy_payload_chunk_ids
    ):
        return True
    if entry.generation_id != scope.generation_id:
        return False
    if entry.revision_id is None:
        return entry.document_id in scope.legacy_document_ids
    return entry.revision_id in scope.active_revision_ids
