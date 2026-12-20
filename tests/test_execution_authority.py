"""Behavioral tests for effective-actor provider safepoints."""

from __future__ import annotations

from tests._workflows import workflow_of

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from inqtrix.harness.contracts.segments import CancelSignal, SegmentBinding
from inqtrix.harness.contracts.results import RunRequest, RunResult
from inqtrix.execution_authority import guard_provider_context, pinned_knowledge_collection_ids
from inqtrix.harness.contracts.errors import AuthorizationRevoked
from inqtrix.runs.memory_store import RunStore
from inqtrix.runs.records import RunHandle
from inqtrix.services.run_service import execute_run_request
from inqtrix.providers.base import (
    ChatTurn,
    LLMProvider,
    LLMResponse,
    ProviderContext,
    SearchProvider,
    StructuredLLMResponse,
)
from inqtrix.search_result import GroundedSearchResult
from inqtrix import aio
from tests._run_bodies import on_lane


class _RecordingLLM(LLMProvider):
    """Provider stub that records externally observable call boundaries."""

    selectable_models = ["reasoning-model"]
    context_window_tokens = 32_000

    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    def complete(self, prompt: str, **kwargs: Any) -> str:
        self.calls.append(f"llm:{prompt}")
        return "answer"

    def complete_with_metadata(
        self, prompt: str, **kwargs: Any
    ) -> LLMResponse:
        self.calls.append(f"metadata:{prompt}")
        return LLMResponse(content="answer")

    def complete_structured(
        self, prompt: str, **kwargs: Any
    ) -> StructuredLLMResponse:
        self.calls.append(f"structured:{prompt}")
        return StructuredLLMResponse(parsed={"ok": True})

    def chat(
        self, messages: list[dict[str, Any]], **kwargs: Any
    ) -> ChatTurn:
        self.calls.append("chat")
        return ChatTurn(text="answer")

    def supports_structured_output(self, *, model: str | None = None) -> bool:
        return True

    def supports_tool_calls(self, *, model: str | None = None) -> bool:
        return True

    def is_available(self) -> bool:
        return True


class _RecordingSearch(SearchProvider):
    """Search stub that records the real provider invocation."""

    search_model = "search-model"

    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    def search(self, query: str, **kwargs: Any) -> GroundedSearchResult:
        self.calls.append(f"search:{query}")
        return GroundedSearchResult(answer="result")

    def is_available(self) -> bool:
        return True


def _providers(calls: list[str]) -> ProviderContext:
    return ProviderContext(
        llm=_RecordingLLM(calls),
        search=_RecordingSearch(calls),
    )


@pytest.mark.parametrize(
    ("invoke", "provider_call"),
    [
        (lambda context: context.llm.complete("plain"), "llm:plain"),
        (
            lambda context: context.llm.complete_with_metadata("metered"),
            "metadata:metered",
        ),
        (
            lambda context: context.llm.complete_structured(
                "json", schema={}, schema_name="test"
            ),
            "structured:json",
        ),
        (lambda context: context.llm.chat([]), "chat"),
        (lambda context: context.search.search("query"), "search:query"),
    ],
)
def test_external_provider_calls_are_guarded_before_and_after(
    invoke: Any,
    provider_call: str,
) -> None:
    calls: list[str] = []
    guarded = guard_provider_context(
        _providers(calls), lambda: calls.append("check")
    )

    invoke(guarded)

    assert calls == ["check", provider_call, "check"]


def test_revocation_during_external_call_discards_its_return_value() -> None:
    calls: list[str] = []
    checks = 0

    def check() -> None:
        nonlocal checks
        checks += 1
        calls.append("check")
        if checks == 2:
            raise AuthorizationRevoked("share was revoked")

    guarded = guard_provider_context(_providers(calls), check)

    with pytest.raises(AuthorizationRevoked) as exc_info:
        guarded.llm.complete("in-flight")

    assert exc_info.value.code == "authorization_revoked"
    assert calls == ["check", "llm:in-flight", "check"]


def test_guard_preserves_provider_capability_metadata() -> None:
    guarded = guard_provider_context(_providers([]), lambda: None)

    assert guarded.llm.selectable_models == ["reasoning-model"]
    assert guarded.llm.context_window_tokens == 32_000
    assert guarded.llm.supports_structured_output()
    assert guarded.llm.supports_tool_calls()
    assert guarded.search.search_model == "search-model"


def test_persisted_knowledge_scope_is_immutable_and_missing_fails_closed() -> None:
    assert pinned_knowledge_collection_ids(
        {"collection_ids": ["kc_a", "kc_b", "kc_a"]},
        scoped_principal=True,
    ) == frozenset({"kc_a", "kc_b"})
    assert pinned_knowledge_collection_ids(
        {"collection_ids": []}, scoped_principal=True
    ) == frozenset()
    assert pinned_knowledge_collection_ids(
        {}, scoped_principal=True
    ) == frozenset()
    assert pinned_knowledge_collection_ids(
        {}, scoped_principal=False
    ) is None


@pytest.mark.parametrize(
    "invalid_scope",
    ["kc_a", [""], [1]],
)
def test_malformed_persisted_knowledge_scope_fails_loudly(
    invalid_scope: object,
) -> None:
    with pytest.raises(RuntimeError, match="list of IDs"):
        pinned_knowledge_collection_ids(
            {"collection_ids": invalid_scope},
            scoped_principal=True,
        )


# --- Safepoint frequency ------------------------------------------------- #
#
# Event emission is no safepoint (docs/architecture/agent-platform.md): an
# authority check per event, or per part of a published answer, would cost an
# actor probe, a row-locking store check and the pinned-dependency probe each,
# after the answer was already produced. The checks stand at their own
# explicit call sites: the admission and the two publication boundaries.


def _stub_providers() -> ProviderContext:
    """Providers the guard can decorate (it wraps llm and search)."""
    calls: list[str] = []
    return ProviderContext(
        llm=_RecordingLLM(calls), search=_RecordingSearch(calls)
    )


class _StubAlgorithm:
    """Minimal algorithm returning one fixed answer."""

    def __init__(self, answer: str) -> None:
        self._answer = answer


    def run(self, request: Any, *, runtime: Any, context: Any) -> Any:
        context.event_sink("inqtrix.progress.message", {"message": "working"})
        return RunResult(answer=self._answer, raw={"answer": self._answer, "usage": {}, "result_state": {}})


def _running_run() -> tuple[RunStore, str, RunHandle]:
    """A store with one run held in `running`, plus a handle onto it.

    The work closure parks on an Event so the store does not auto-complete
    the run before the body under test has emitted into it.
    """
    store = RunStore(
        max_concurrent=1,
        max_queue_size=2,
        completed_ttl_seconds=30,
        event_buffer_size=10_000,
    )
    release = threading.Event()
    summary = store.submit(
        mode="research",
        workflow_contract=1,
        question="q",
        stack_name="default",
        work=on_lane(lambda handle: release.wait(5)),
    )
    run_id = str(summary["run_id"])
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if store.get(run_id)["status"] == "running":
            break
        time.sleep(0.01)
    else:  # pragma: no cover - the store failed to dispatch
        pytest.fail("run did not reach running")
    _RELEASES.append((release, store))
    return store, run_id, RunHandle(store, run_id, CancelSignal())


def _segment_checking(check: Callable[[], None]) -> SegmentBinding:
    """The segment a dispatch starts, whose awaited probe runs *check*."""

    async def authority() -> None:
        check()

    return SegmentBinding(
        segment_id="segment-1",
        attempt=1,
        fence_attempt=None,
        authority=authority,
        note_loaded_skills=lambda revisions: None,
    )


_RELEASES: list[tuple[threading.Event, RunStore]] = []


@pytest.fixture(autouse=True)
def _release_parked_work():
    """Let every parked work closure finish, whatever the test did."""
    yield
    while _RELEASES:
        event, store = _RELEASES.pop()
        event.set()
        aio.call_from_thread(store.aclose())


def _execute_with_counting_check(answer: str) -> tuple[int, list[dict[str, Any]]]:
    """Run one request, returning the check count and the emitted events."""
    store, run_id, handle = _running_run()
    checks: list[int] = []

    def check() -> None:
        checks.append(1)

    aio.call_from_thread(execute_run_request(
        handle,
        workflow=workflow_of(_StubAlgorithm(answer)),
        run_request=RunRequest(mode="research", question="q"),
        resolved=SimpleNamespace(
            providers=_stub_providers(),
            strategies=SimpleNamespace(),
            agent_settings=SimpleNamespace(),
        ),
        runtime=SimpleNamespace(
            settings=SimpleNamespace(
                quota=SimpleNamespace(max_tokens_per_run=0)
            )
        ),
        principal=None,
        authority_check=check,
        segment=_segment_checking(check),
    ))
    return len(checks), store.subscribe(run_id).replay


def test_authority_checks_do_not_scale_with_answer_length() -> None:
    # The answer is ONE final-publication boundary, not one per word. This is
    # the anti-regression test for the whole defect: it goes red the moment a
    # per-event or per-chunk check comes back, without pinning a magic number.
    short_checks, short_events = _execute_with_counting_check("one two three")
    long_checks, long_events = _execute_with_counting_check(
        " ".join(f"w{i}" for i in range(5_000))
    )

    assert short_checks == long_checks
    # Both answers WERE published, each with its own size: otherwise the test
    # would pass on a broken publication that skipped its answer.
    def _published_bytes(events: list[dict[str, Any]]) -> int:
        return next(e["data"]["bytes"] for e in events if e["type"] == "inqtrix.answer.ready")

    assert _published_bytes(long_events) > _published_bytes(short_events) > 0


def test_a_finished_answer_leaves_its_size_and_no_row_of_its_text() -> None:
    """A finished answer is published as one bracket in the run's log.

    ``inqtrix.answer.started`` and ``inqtrix.answer.ready`` with the answer's
    UTF-8 size stand next to each other; no row of the log carries the text,
    which the result keeps whole and the live answer stream sends to viewers.
    """
    answer = " ".join(f"Wort{i} Größe" for i in range(3_000))
    _checks, events = _execute_with_counting_check(answer)
    types = [e["type"] for e in events]

    assert types.index("inqtrix.answer.ready") == types.index("inqtrix.answer.started") + 1
    assert not [e["type"] for e in events if "Wort2999" in str(e["data"])]
    ready = next(e["data"] for e in events if e["type"] == "inqtrix.answer.ready")
    assert ready["bytes"] == len(answer.encode("utf-8"))


def test_event_emission_costs_no_authority_check() -> None:
    # Event emission is not a documented safepoint: it produces no external
    # effect a check could recall, so neither the sink nor RunHandle.emit
    # checks per graph event. The checks are exactly the admission and the
    # two publication boundaries.
    checks, events = _execute_with_counting_check("one two three")
    assert any(e["type"] == "inqtrix.progress.message" for e in events)
    assert checks == 3


def test_revocation_before_publication_publishes_nothing_of_the_answer() -> None:
    # Fail closed at the publication boundary: nothing of a revoked actor's
    # answer reaches the event stream.
    store, run_id, handle = _running_run()

    def _revoked() -> None:
        raise AuthorizationRevoked("actor is gone")

    with pytest.raises(AuthorizationRevoked):
        aio.call_from_thread(execute_run_request(
            handle,
            workflow=workflow_of(_StubAlgorithm("secret answer")),
            run_request=RunRequest(mode="research", question="q"),
            resolved=SimpleNamespace(
                providers=_stub_providers(),
                strategies=SimpleNamespace(),
                agent_settings=SimpleNamespace(),
            ),
            runtime=SimpleNamespace(
                settings=SimpleNamespace(
                    quota=SimpleNamespace(max_tokens_per_run=0)
                )
            ),
            principal=None,
            authority_check=_revoked,
            segment=_segment_checking(_revoked),
        ))
    events = store.subscribe(run_id).replay
    assert not [
        e for e in events if e["type"].startswith("inqtrix.answer.")
    ]


def test_revocation_after_publication_never_completes_the_run() -> None:
    # The load-bearing half of the final-publication boundary: the
    # post-emit check must still stop the run from completing,
    # so a revoked actor's result payload never persists.
    store, run_id, handle = _running_run()
    calls: list[int] = []

    def _revoke_on_second() -> None:
        calls.append(1)
        if len(calls) >= 3:
            raise AuthorizationRevoked("actor revoked mid-run")

    # The frame writes the end itself: the revocation fails the run.
    aio.call_from_thread(execute_run_request(
        handle,
        workflow=workflow_of(_StubAlgorithm("one two three")),
        run_request=RunRequest(mode="research", question="q"),
        resolved=SimpleNamespace(
            providers=_stub_providers(),
            strategies=SimpleNamespace(),
            agent_settings=SimpleNamespace(),
        ),
        runtime=SimpleNamespace(
            settings=SimpleNamespace(
                quota=SimpleNamespace(max_tokens_per_run=0)
            )
        ),
        principal=None,
        authority_check=_revoke_on_second,
        segment=_segment_checking(_revoke_on_second),
    ))
    run = store.get(run_id)
    assert (run["status"], run["error"]["type"]) == ("failed", AuthorizationRevoked.code)


class _AsyncRecordingLLM(_RecordingLLM):
    """Provider stub with async twins of its own, as the built-in adapters have."""

    async def acomplete(self, prompt: str, **kwargs: Any) -> str:
        self.calls.append(f"async llm:{prompt}")
        return "answer"

    async def acomplete_with_metadata(self, prompt: str, **kwargs: Any) -> LLMResponse:
        self.calls.append(f"async metadata:{prompt}")
        return LLMResponse(content="answer")

    async def acomplete_structured(self, prompt: str, **kwargs: Any) -> StructuredLLMResponse:
        self.calls.append(f"async structured:{prompt}")
        return StructuredLLMResponse(parsed={"ok": True})

    async def achat(self, messages: list[dict[str, Any]], **kwargs: Any) -> ChatTurn:
        self.calls.append("async chat")
        return ChatTurn(text="answer")


@pytest.mark.parametrize(
    ("invoke", "provider_call"),
    [
        (lambda llm: llm.acomplete("plain"), "async llm:plain"),
        (lambda llm: llm.acomplete_with_metadata("metered"), "async metadata:metered"),
        (lambda llm: llm.acomplete_structured("json", schema={}, schema_name="test"), "async structured:json"),
        (lambda llm: llm.achat([]), "async chat"),
    ],
)
def test_an_awaited_call_stays_on_the_providers_async_path_between_the_awaited_probes(
    invoke: Any,
    provider_call: str,
) -> None:
    """An awaited call must not go back to a provider thread to run the sync method there."""
    calls: list[str] = []

    async def probe() -> None:
        calls.append("probe")

    guarded = guard_provider_context(
        ProviderContext(llm=_AsyncRecordingLLM(calls), search=_RecordingSearch(calls)),
        lambda: calls.append("check"),
        acheck=probe,
    )

    asyncio.run(invoke(guarded.llm))

    assert calls == ["probe", provider_call, "probe"]


class _AwaitingAlgorithm:
    """Awaits one model call of the run's provider, as the kernel's gateway does."""

    def run(self, request: Any, *, runtime: Any, context: Any) -> Any:
        asyncio.run(context.providers.llm.achat([]))
        return RunResult(answer="answer", raw={"answer": "answer", "usage": {}, "result_state": {}})


def test_the_run_service_guards_an_awaited_call_with_the_segments_awaited_probe() -> None:
    """The segment's awaited probe guards the call, not the sync probe on a provider thread."""
    _store, _run_id, handle = _running_run()
    calls: list[str] = []

    async def probe() -> None:
        calls.append("probe")

    aio.call_from_thread(execute_run_request(
        handle,
        workflow=workflow_of(_AwaitingAlgorithm()),
        run_request=RunRequest(mode="research", question="q"),
        resolved=SimpleNamespace(
            providers=ProviderContext(llm=_AsyncRecordingLLM(calls), search=_RecordingSearch(calls)),
            strategies=SimpleNamespace(),
            agent_settings=SimpleNamespace(),
        ),
        runtime=SimpleNamespace(settings=SimpleNamespace(quota=SimpleNamespace(max_tokens_per_run=0))),
        principal=None,
        authority_check=lambda: calls.append("check"),
        segment=SegmentBinding(
            segment_id="segment-1",
            attempt=1,
            fence_attempt=None,
            authority=probe,
            note_loaded_skills=lambda revisions: None,
        ),
    ))

    at = calls.index("async chat")
    assert calls[at - 1 : at + 2] == ["probe", "async chat", "probe"]
