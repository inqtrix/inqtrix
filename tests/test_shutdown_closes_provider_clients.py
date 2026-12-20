"""At shutdown the serving process closes every HTTP client its providers built on its loop."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from inqtrix.providers.rerankers import CohereRerank
from inqtrix.server.app import close_provider_clients


def test_shutdown_closes_the_client_of_the_knowledge_reranker() -> None:
    """The reranker of the knowledge builds its own client; the shutdown reaches it like the model's."""
    reranker = CohereRerank(api_key="test-key", base_url="https://rerank.invalid", default_model="rerank-test")

    async def serve_and_stop():
        client = reranker._async_client()
        container = SimpleNamespace(
            providers=SimpleNamespace(llm=None, search=None),
            stacks=None,
            knowledge_service=SimpleNamespace(knowledge=SimpleNamespace(reranker=reranker)),
        )
        await close_provider_clients(container)
        return client

    client = asyncio.run(serve_and_stop())

    assert client.is_closed


def test_shutdown_closes_the_embedding_client():
    from inqtrix.providers.embeddings import OpenAICompatibleEmbeddings

    embeddings = OpenAICompatibleEmbeddings(api_key="test-key", base_url="https://embed.invalid")
    container = SimpleNamespace(knowledge_service=SimpleNamespace(knowledge=SimpleNamespace(embeddings=embeddings)))
    asyncio.run(close_provider_clients(container))
    assert embeddings._client.is_closed()
