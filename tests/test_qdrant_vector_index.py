"""Offline contract tests for the Postgres-facing Qdrant vector half."""

from __future__ import annotations

import logging
import sys
import threading
from types import SimpleNamespace

import pytest

qdrant_client = pytest.importorskip("qdrant_client")

from inqtrix.knowledge.stores.qdrant_store import (
    _UPSERT_BATCH_POINTS,
    QdrantKnowledgeStore,
    QdrantVectorIndex,
    _Bm25,
    _ensure_chunks_collection,
    _require_qdrant,
    _require_server_side_bm25,
)
from inqtrix.knowledge.stores.vector_index import ChunkVector, VectorSearchScope


class _SparseStub:
    """Literal sparse vectors so the ``:memory:`` client never infers.

    Production ``_Bm25`` returns ``models.Document`` objects that only a
    REMOTE Qdrant expands server-side; a local-mode client would attempt
    client-side inference (wanting fastembed plus a model download) for
    them. Literal ``SparseVector`` values are accepted verbatim by every
    client mode, keeping these tests hermetic.
    """

    @staticmethod
    def documents(texts: list[str]):
        return [
            qdrant_client.models.SparseVector(indices=[0], values=[1.0])
            for _text in texts
        ]

    @staticmethod
    def query(_text: str):
        return qdrant_client.models.SparseVector(indices=[0], values=[1.0])


def test_the_points_of_one_document_go_out_in_requests_the_server_accepts() -> None:
    written: list[int] = []
    index = object.__new__(QdrantKnowledgeStore)
    index._client = SimpleNamespace(
        upsert=lambda *, points, **_write: written.append(len(points))
    )
    index._sparse_enabled = False
    chunks = ["Ein Satz."] * 200

    index._upsert_chunk_points(
        SimpleNamespace(id="kc", embedding_model="m", embedding_dim=2),
        "kd",
        "Titel",
        chunks,
        [[1.0, 0.0]] * 200,
        chunks,
    )

    assert sum(written) == 200
    assert max(written) <= _UPSERT_BATCH_POINTS


def _index(*, sparse: bool = False) -> QdrantVectorIndex:
    index = object.__new__(QdrantVectorIndex)
    index._client = qdrant_client.QdrantClient(location=":memory:")
    index._sparse_enabled = sparse
    index._bm25 = _SparseStub()
    return index


def _active_scope() -> VectorSearchScope:
    return VectorSearchScope(
        collection_id="kc_active",
        generation_id="gen_active",
        active_revision_ids=("rev_active",),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("hybrid", [False, True])
async def test_active_generation_and_revision_filter_before_ranking(
    hybrid: bool,
) -> None:
    index = _index(sparse=hybrid)
    await index.ensure_model(embedding_model="m", embedding_dim=2)
    await index.upsert(
        embedding_model="m",
        collection_id="kc_active",
        document_id="kd_active",
        vectors=[
            ChunkVector(
                "kch_active",
                (0.8, 0.2),
                text="active",
                generation_id="gen_active",
                revision_id="rev_active",
            ),
            ChunkVector(
                "kch_staged_generation",
                (1.0, 0.0),
                text="staged",
                generation_id="gen_staged",
                revision_id="rev_active",
            ),
            ChunkVector(
                "kch_staged_revision",
                (1.0, 0.0),
                text="staged",
                generation_id="gen_active",
                revision_id="rev_staged",
            ),
        ],
    )

    if hybrid:
        hits = await index.hybrid_search(
            embedding_model="m",
            query_text="active",
            query_embedding=[1.0, 0.0],
            scopes=[_active_scope()],
            top_k=3,
        )
    else:
        hits = await index.search(
            embedding_model="m",
            query_embedding=[1.0, 0.0],
            scopes=[_active_scope()],
            top_k=3,
        )

    assert [hit.chunk_id for hit in hits] == ["kch_active"]


@pytest.mark.asyncio
async def test_legacy_none_fields_are_exact_inside_mixed_scope() -> None:
    index = _index()
    await index.ensure_model(embedding_model="m", embedding_dim=2)
    await index.upsert(
        embedding_model="m",
        collection_id="kc_legacy",
        document_id="kd_legacy",
        vectors=[ChunkVector("kch_legacy", (1.0, 0.0))],
    )
    await index.upsert(
        embedding_model="m",
        collection_id="kc_active",
        document_id="kd_active",
        vectors=[
            ChunkVector(
                "kch_active",
                (0.8, 0.2),
                generation_id="gen_active",
                revision_id="rev_active",
            ),
            # Missing payload fields in a modern collection must not leak
            # through the OR branch created for the separate legacy scope.
            ChunkVector("kch_missing_modern_scope", (1.0, 0.0)),
        ],
    )
    await index.upsert(
        embedding_model="m",
        collection_id="kc_active",
        document_id="kd_compat",
        vectors=[
            ChunkVector(
                "kch_compat",
                (0.7, 0.3),
                generation_id="gen_active",
                revision_id=None,
            )
        ],
    )

    hits = await index.search(
        embedding_model="m",
        query_embedding=[1.0, 0.0],
        scopes=[
            VectorSearchScope(
                collection_id="kc_legacy",
                generation_id=None,
                legacy_document_ids=("kd_legacy",),
            ),
            VectorSearchScope(
                collection_id="kc_active",
                generation_id="gen_active",
                active_revision_ids=("rev_active",),
                legacy_document_ids=("kd_compat",),
            ),
        ],
        top_k=5,
    )

    assert {hit.chunk_id for hit in hits} == {
        "kch_legacy",
        "kch_active",
        "kch_compat",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("hybrid", [False, True])
async def test_migrated_payload_compatibility_is_chunk_exact(
    hybrid: bool,
) -> None:
    """Only migration-verified chunk ids admit pre-lineage payloads.

    Missing-lineage points in the same document and another document of the
    modern collection must remain excluded. Canonical Postgres hydration is
    responsible for the subsequent revision/span verification.
    """

    index = _index(sparse=hybrid)
    await index.ensure_model(embedding_model="m", embedding_dim=2)
    await index.upsert(
        embedding_model="m",
        collection_id="kc_active",
        document_id="kd_migrated",
        vectors=[ChunkVector("kch_migrated", (0.9, 0.1), text="migrated")],
    )
    await index.upsert(
        embedding_model="m",
        collection_id="kc_active",
        document_id="kd_migrated",
        vectors=[
            ChunkVector(
                "kch_same_document_unverified",
                (0.95, 0.05),
                text="unverified",
            )
        ],
    )
    await index.upsert(
        embedding_model="m",
        collection_id="kc_active",
        document_id="kd_other",
        vectors=[ChunkVector("kch_missing_lineage", (1.0, 0.0), text="other")],
    )
    await index.upsert(
        embedding_model="m",
        collection_id="kc_active",
        document_id="kd_active",
        vectors=[
            ChunkVector(
                "kch_active",
                (0.8, 0.2),
                text="active",
                generation_id="gen_active",
                revision_id="rev_active",
            )
        ],
    )
    scope = VectorSearchScope(
        collection_id="kc_active",
        generation_id="gen_active",
        active_revision_ids=("rev_active", "rev_migrated"),
        legacy_payload_chunk_ids=("kch_migrated",),
    )

    if hybrid:
        hits = await index.hybrid_search(
            embedding_model="m",
            query_text="active migrated",
            query_embedding=[1.0, 0.0],
            scopes=[scope],
            top_k=5,
        )
    else:
        hits = await index.search(
            embedding_model="m",
            query_embedding=[1.0, 0.0],
            scopes=[scope],
            top_k=5,
        )

    assert {hit.chunk_id for hit in hits} == {"kch_active", "kch_migrated"}


@pytest.mark.asyncio
async def test_scroll_returns_exact_chunk_scope_payload() -> None:
    index = _index()
    await index.ensure_model(embedding_model="m", embedding_dim=2)
    await index.upsert(
        embedding_model="m",
        collection_id="kc_active",
        document_id="kd_active",
        vectors=[
            ChunkVector(
                "kch_active",
                (1.0, 0.0),
                generation_id="gen_active",
                revision_id="rev_active",
            )
        ],
    )

    refs = await index.scroll_chunk_points(embedding_model="m")

    assert [(ref.chunk_id, ref.generation_id, ref.revision_id) for ref in refs] == [
        ("kch_active", "gen_active", "rev_active")
    ]


@pytest.mark.asyncio
async def test_generation_count_is_scoped_by_collection_and_generation() -> None:
    index = _index()
    await index.ensure_model(embedding_model="m", embedding_dim=2)
    for collection_id, document_id, chunk_id, generation_id in (
        ("kc_a", "kd_a", "kch_a1", "gen_target"),
        ("kc_a", "kd_a", "kch_a2", "gen_target"),
        ("kc_a", "kd_a", "kch_other_generation", "gen_other"),
        ("kc_b", "kd_b", "kch_other_collection", "gen_target"),
    ):
        await index.upsert(
            embedding_model="m",
            collection_id=collection_id,
            document_id=document_id,
            vectors=[
                ChunkVector(
                    chunk_id,
                    (1.0, 0.0),
                    generation_id=generation_id,
                    revision_id="rev",
                )
            ],
        )

    assert await index.count_generation(
        embedding_model="m",
        collection_id="kc_a",
        generation_id="gen_target",
    ) == 2
    await index.delete_generation(
        embedding_model="m",
        collection_id="kc_a",
        generation_id="gen_target",
    )
    assert await index.count_generation(
        embedding_model="m",
        collection_id="kc_a",
        generation_id="gen_target",
    ) == 0
    assert await index.count_generation(
        embedding_model="m",
        collection_id="kc_a",
        generation_id="gen_other",
    ) == 1
    assert await index.count_generation(
        embedding_model="m",
        collection_id="kc_b",
        generation_id="gen_target",
    ) == 1


@pytest.mark.asyncio
async def test_generation_document_cleanup_removes_unknown_points_only_in_scope(
) -> None:
    index = _index()
    await index.ensure_model(embedding_model="m", embedding_dim=2)
    for document_id, chunk_id, generation_id in (
        ("kd_retry", "kch_canonical", "gen_shadow"),
        ("kd_retry", "kch_unknown_orphan", "gen_shadow"),
        ("kd_other", "kch_other_document", "gen_shadow"),
        ("kd_retry", "kch_active", "gen_active"),
    ):
        await index.upsert(
            embedding_model="m",
            collection_id="kc_a",
            document_id=document_id,
            vectors=[
                ChunkVector(
                    chunk_id,
                    (1.0, 0.0),
                    generation_id=generation_id,
                    revision_id="rev",
                )
            ],
        )

    assert await index.count_generation_document(
        embedding_model="m",
        collection_id="kc_a",
        generation_id="gen_shadow",
        document_id="kd_retry",
    ) == 2
    await index.delete_generation_document(
        embedding_model="m",
        collection_id="kc_a",
        generation_id="gen_shadow",
        document_id="kd_retry",
    )
    assert await index.count_generation_document(
        embedding_model="m",
        collection_id="kc_a",
        generation_id="gen_shadow",
        document_id="kd_retry",
    ) == 0
    assert await index.count_generation(
        embedding_model="m",
        collection_id="kc_a",
        generation_id="gen_shadow",
    ) == 1
    assert await index.count_generation(
        embedding_model="m",
        collection_id="kc_a",
        generation_id="gen_active",
    ) == 1


class _CapturingClient:
    """Records upsert/query wire objects; server-side inference contract."""

    def __init__(self) -> None:
        self.upserts: list[dict] = []
        self.queries: list[dict] = []

    def upsert(self, **kwargs) -> None:
        self.upserts.append(kwargs)

    def collection_exists(self, _name: str) -> bool:
        return True

    def query_points(self, **kwargs):
        self.queries.append(kwargs)
        return SimpleNamespace(points=[])


def _document_index() -> tuple[QdrantVectorIndex, _CapturingClient]:
    index = object.__new__(QdrantVectorIndex)
    client = _CapturingClient()
    index._client = client
    index._sparse_enabled = True
    index._bm25 = _Bm25()
    return index, client


@pytest.mark.asyncio
async def test_upsert_sends_bm25_inference_document() -> None:
    index, client = _document_index()

    await index.upsert(
        embedding_model="m",
        collection_id="kc",
        document_id="kd",
        vectors=[
            ChunkVector(
                "kch",
                (1.0, 0.0),
                text="Die Verpflegungspauschale",
                generation_id="gen",
                revision_id="rev",
            )
        ],
    )

    sparse = client.upserts[0]["points"][0].vector["sparse"]
    assert isinstance(sparse, qdrant_client.models.Document)
    assert sparse.text == "Die Verpflegungspauschale"
    assert sparse.model == "Qdrant/bm25"
    assert sparse.options == {"language": "german", "max_token_len": 40}


@pytest.mark.asyncio
async def test_hybrid_search_sends_bm25_inference_document() -> None:
    index, client = _document_index()

    await index.hybrid_search(
        embedding_model="m",
        query_text="Verpflegungspauschale",
        query_embedding=[1.0, 0.0],
        scopes=[_active_scope()],
        top_k=3,
    )

    prefetch = client.queries[0]["prefetch"]
    assert prefetch[1].using == "sparse"
    document = prefetch[1].query
    assert isinstance(document, qdrant_client.models.Document)
    assert document.text == "Verpflegungspauschale"
    assert document.model == "Qdrant/bm25"
    assert document.options == {"language": "german", "max_token_len": 40}


@pytest.mark.parametrize("store_class", [QdrantVectorIndex, QdrantKnowledgeStore])
def test_searches_from_many_threads_share_the_stores_client_safely(monkeypatch, store_class) -> None:
    """Parallel knowledge runs search through the one client a store holds, from several threads
    at once. The client must hand each BM25 document to the server unchanged and never through
    state the threads share: a shared embedder there failed a parallel run with
    ``KeyError('Qdrant/bm25')``. Only the transport is stubbed; the client is the real one."""
    import inqtrix.knowledge.stores.qdrant_store as module

    monkeypatch.setattr(module, "_require_server_side_bm25", lambda _client, *, context: None)
    store = store_class(url="http://127.0.0.1:1")
    sent: list[object] = []

    def transport(**request):
        sent.append(request["prefetch"][0].query)
        return SimpleNamespace(points=[])

    monkeypatch.setattr(store._client._client, "query_points", transport)
    models = qdrant_client.models
    failures: list[str] = []

    def search() -> None:
        for _ in range(100):
            try:
                store._client.query_points(
                    collection_name="chunks",
                    prefetch=[
                        models.Prefetch(
                            query=store._bm25.query("Verpflegungspauschale"), using="sparse", limit=5
                        )
                    ],
                    query=models.FusionQuery(fusion=models.Fusion.RRF),
                    limit=5,
                )
            except Exception as exc:  # noqa: BLE001 - every failed search is counted
                failures.append(f"{type(exc).__name__}: {exc}")

    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)  # switch threads as often as a busy worker can
    try:
        threads = [threading.Thread(target=search) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        sys.setswitchinterval(interval)
    assert failures == [], f"{len(failures)} of 800 searches failed, e.g. {sorted(set(failures))[:3]}"
    assert len(sent) == 800
    assert {(type(document).__name__, document.model) for document in sent} == {("Document", "Qdrant/bm25")}


class _VersionClient:
    def __init__(self, version: str) -> None:
        self._version = version

    def info(self):
        return SimpleNamespace(version=self._version)


class _UnreachableClient:
    def info(self):
        raise ConnectionError("connection refused")


def test_bm25_gate_rejects_old_reachable_server() -> None:
    with pytest.raises(RuntimeError, match=r"1\.15\.3"):
        _require_server_side_bm25(
            _VersionClient("1.14.2"), context="QdrantVectorIndex"
        )


@pytest.mark.parametrize("version", ["1.15.3", "1.19.0"])
def test_bm25_gate_accepts_capable_server(version: str) -> None:
    _require_server_side_bm25(
        _VersionClient(version), context="QdrantVectorIndex"
    )


@pytest.mark.parametrize(
    "client", [_UnreachableClient(), _VersionClient("1.19.0-dev")]
)
def test_bm25_gate_warns_when_version_is_undeterminable(
    client, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        _require_server_side_bm25(client, context="QdrantVectorIndex")

    assert any(
        "Qdrant version could not be determined" in record.getMessage() for record in caplog.records
    )


def test_constructor_gates_only_when_sparse_enabled(monkeypatch) -> None:
    import inqtrix.knowledge.stores.qdrant_store as module

    class _NullClient:
        def __init__(self, **_kwargs) -> None:
            pass

    gated: list[str] = []
    monkeypatch.setattr(module, "_require_qdrant", lambda: (_NullClient, object()))
    monkeypatch.setattr(
        module,
        "_require_server_side_bm25",
        lambda _client, *, context: gated.append(context),
    )

    QdrantVectorIndex(url="http://unused.invalid", api_key="k", sparse="off")
    assert gated == []

    QdrantVectorIndex(url="http://unused.invalid", api_key="k")
    assert gated == ["QdrantVectorIndex"]


class _CreateLoses:
    """A client whose create fails after its first look found nothing."""

    def __init__(self, *, visible_afterwards: bool) -> None:
        self._looks = [False, visible_afterwards]
        self.indexed: list[str] = []

    def collection_exists(self, name: str) -> bool:
        return self._looks.pop(0)

    def create_collection(self, **kwargs: object) -> None:
        raise RuntimeError("the create failed")

    def create_payload_index(self, **kwargs: object) -> None:
        self.indexed.append(str(kwargs["field_name"]))


def test_a_create_lost_to_another_caller_counts_as_created() -> None:
    _client, models = _require_qdrant()
    client = _CreateLoses(visible_afterwards=True)

    _ensure_chunks_collection(
        client, models, name="race", embedding_dim=2, sparse_enabled=False
    )

    assert "collection_id" in client.indexed


def test_a_create_that_failed_for_itself_stays_loud() -> None:
    _client, models = _require_qdrant()
    client = _CreateLoses(visible_afterwards=False)

    with pytest.raises(RuntimeError, match="the create failed"):
        _ensure_chunks_collection(
            client, models, name="race", embedding_dim=2, sparse_enabled=False
        )

    assert client.indexed == []
