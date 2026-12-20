"""The generalized pairing invariant for sliced embedding submission.

``embed_in_slices`` may split, pace, and resubmit however it likes —
these tests only accept implementations for which vector ``i`` provably
belongs to text ``i`` for every input shape, and for which a failure
never yields a partial result. A deterministic text→vector fake makes
any shift, gap, or swap visible regardless of the internal plan, so the
whole class of silent misalignment bugs stays caught even if the
slicing strategy changes later.
"""

from __future__ import annotations

import hashlib
import time
from types import SimpleNamespace

import pytest

from inqtrix.knowledge.embedding_batches import (
    embed_in_slices,
    plan_embedding_slices,
)
from inqtrix.providers.embeddings import EmbeddingProviderError


def _vector_for(text: str) -> list[float]:
    """Deterministic per-text vector so any misalignment is visible."""
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return [digest[0] / 255, digest[1] / 255]


def _texts(count: int) -> list[str]:
    """Unique texts with slightly varying lengths to shift boundaries."""
    return [f"text-{i:04d}-" + "x" * (40 + (i % 7)) for i in range(count)]


class _RateLimited(Exception):
    """Duck-typed OpenAI-SDK 429 (classification is attribute-based)."""

    status_code = 429

    def __init__(self, message: str, retry_after: str | None = None) -> None:
        super().__init__(message)
        if retry_after is not None:
            self.response = SimpleNamespace(
                headers={"retry-after": retry_after}
            )


def _rate_limit_error(retry_after: str | None = None) -> EmbeddingProviderError:
    wrapped = EmbeddingProviderError("Embedding call failed: rate limit")
    wrapped.__cause__ = _RateLimited("429", retry_after=retry_after)
    return wrapped


# ---------------------------------------------------------------- #
# Plan properties
# ---------------------------------------------------------------- #


@pytest.mark.parametrize("count", [0, 1, 2, 3, 10, 97, 430])
@pytest.mark.parametrize("max_chars", [50, 120, 1_000, 1_000_000])
def test_plan_covers_every_position_exactly_once_in_order(
    count: int, max_chars: int
) -> None:
    texts = _texts(count)

    plan = plan_embedding_slices(texts, max_chars=max_chars)

    covered = [i for part in plan for i in range(part.start, part.stop)]
    assert covered == list(range(len(texts)))
    for part in plan:
        batch = texts[part]
        assert len(batch) >= 1
        assert len(batch) == 1 or sum(map(len, batch)) <= max_chars


def test_plan_never_splits_a_single_oversized_text() -> None:
    plan = plan_embedding_slices(["y" * 300_000], max_chars=100_000)

    assert plan == [slice(0, 1)]


def test_plan_rejects_a_non_positive_budget() -> None:
    with pytest.raises(ValueError, match="max_chars"):
        plan_embedding_slices(["a"], max_chars=0)


# ---------------------------------------------------------------- #
# The pairing invariant, parametrized over shapes
# ---------------------------------------------------------------- #


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 1, 2, 3, 10, 97, 430])
async def test_slicing_preserves_text_vector_pairing(count: int) -> None:
    """vectors[i] must equal f(texts[i]) for all i, whatever the plan."""
    texts = _texts(count)
    requests: list[list[str]] = []

    def fake_embed(batch: list[str]) -> list[list[float]]:
        requests.append(list(batch))
        return [_vector_for(text) for text in batch]

    vectors = await embed_in_slices(texts, embed_fn=fake_embed, max_chars=200)

    assert vectors == [_vector_for(text) for text in texts]
    # every input travelled exactly once, in order, within budget
    assert [text for batch in requests for text in batch] == texts
    for batch in requests:
        assert len(batch) == 1 or sum(map(len, batch)) <= 200


@pytest.mark.asyncio
async def test_empty_input_makes_zero_requests() -> None:
    def fake_embed(batch: list[str]) -> list[list[float]]:
        raise AssertionError("no request expected for empty input")

    assert await embed_in_slices([], embed_fn=fake_embed) == []


@pytest.mark.asyncio
async def test_a_provider_count_drift_is_a_loud_contract_violation() -> None:
    """Defense in depth: a short slice result must never publish quietly."""
    texts = _texts(4)

    def fake_embed(batch: list[str]) -> list[list[float]]:
        return [_vector_for(text) for text in batch][:-1]

    with pytest.raises(EmbeddingProviderError, match="mismatch"):
        await embed_in_slices(texts, embed_fn=fake_embed, max_chars=100)


# ---------------------------------------------------------------- #
# Failure semantics: whole result or none, no work after a failure
# ---------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_failure_mid_plan_yields_no_partial_result_and_stops() -> None:
    texts = _texts(10)
    requests: list[list[str]] = []

    def fake_embed(batch: list[str]) -> list[list[float]]:
        requests.append(list(batch))
        if len(requests) == 3:
            raise EmbeddingProviderError("deterministic validation failure")
        return [_vector_for(text) for text in batch]

    with pytest.raises(EmbeddingProviderError):
        await embed_in_slices(texts, embed_fn=fake_embed, max_chars=100)

    assert len(requests) == 3


@pytest.mark.asyncio
async def test_non_rate_limit_errors_propagate_without_any_wait() -> None:
    """5xx/timeout keep today's immediate dependency-pause path."""

    class _Unavailable(Exception):
        status_code = 503

    waits: list[tuple[int, int]] = []

    def fake_embed(batch: list[str]) -> list[list[float]]:
        wrapped = EmbeddingProviderError("Embedding call failed: upstream")
        wrapped.__cause__ = _Unavailable("503")
        raise wrapped

    started = time.monotonic()
    with pytest.raises(EmbeddingProviderError):
        await embed_in_slices(
            _texts(3),
            embed_fn=fake_embed,
            max_chars=100,
            on_wait=lambda current, total: waits.append((current, total)),
        )

    assert waits == []
    assert time.monotonic() - started < 2.0


# ---------------------------------------------------------------- #
# The transport owns retries. Slicing keeps its progress and cancellation.
# ---------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_slicing_never_restarts_a_provider_that_exhausted_its_wait():
    failure = _rate_limit_error("0.001")
    inputs = []

    def exhausted(batch):
        inputs.append(batch)
        raise failure

    with pytest.raises(EmbeddingProviderError) as caught:
        await embed_in_slices(["one"], embed_fn=exhausted)
    assert caught.value is failure
    assert inputs == [["one"]]


@pytest.mark.asyncio
@pytest.mark.usefixtures("standalone_provider_calls")
async def test_batch_callback_reports_one_based_progress_and_resumes(monkeypatch):
    from tests.test_providers_embeddings import _provider

    monkeypatch.setattr("inqtrix.providers.base._retry_delay_seconds", lambda *_: 0.01)
    texts = _texts(6)
    batches = []
    waits = []
    requests = []

    def respond(_model, batch):
        requests.append(batch)
        if len(requests) == 2:
            raise _RateLimited("busy")
        return SimpleNamespace(data=[SimpleNamespace(index=i, embedding=_vector_for(t)) for i, t in enumerate(batch)])

    provider, _ = _provider(respond)
    result = await embed_in_slices(
        texts, embed_fn=provider.embed_documents, max_chars=120,
        on_batch=lambda current, total: batches.append((current, total)),
        on_wait=lambda current, total: waits.append((current, total)),
    )
    assert result == [_vector_for(text) for text in texts]
    assert len(requests) == 4 and requests[1] == requests[2] == texts[2:4]
    assert batches == [(1, 3), (2, 3), (2, 3), (3, 3)]
    assert waits == [(2, 3)]


@pytest.mark.asyncio
@pytest.mark.usefixtures("standalone_provider_calls")
async def test_cancel_during_a_wait_raises_the_callers_exception(monkeypatch):
    from tests.test_providers_embeddings import _provider

    monkeypatch.setattr("inqtrix.providers.base._retry_delay_seconds", lambda *_: 2)
    waits = []

    class Cancelled(Exception):
        pass

    def cancel_check():
        if waits:
            raise Cancelled()

    def refuse(_model, batch):
        raise _RateLimited("busy")

    provider, client = _provider(refuse)
    started = time.monotonic()
    with pytest.raises(Cancelled):
        await embed_in_slices(
            ["one"], embed_fn=provider.embed_documents, cancel_check=cancel_check,
            on_wait=lambda *args: waits.append(args),
        )
    assert time.monotonic() - started < 1
    assert len(client.embeddings.calls) == 1
