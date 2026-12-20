"""Run-service terminal typing independent of the execution backend."""

from __future__ import annotations

from tests._workflows import workflow_of

import logging
from types import SimpleNamespace

import pytest

from inqtrix.harness.contracts.results import RunResult
from inqtrix.harness.contracts.errors import AuthorizationRevoked
from inqtrix.services.run_service import execute_run_request
from inqtrix import aio
from inqtrix.harness.contracts.segments import CancelSignal


from inqtrix.harness.contracts.budget import BudgetMeter
from inqtrix.harness.contracts.errors import BudgetExhausted


class _Handle:
    run_id = "run-terminal-type"
    parked = False
    waiting_for = ""

    def __init__(self, *, cancelled: bool = False) -> None:
        self.cancel_event = CancelSignal()
        if cancelled:
            self.cancel_event.set()
        self.calls: list[tuple[str, str]] = []

    def emit(self, _event_type, _payload) -> None:
        return

    async def aemit(self, event_type, payload=None):
        self.emit(event_type, payload)

    def wait(self, _status) -> None:
        return

    async def cancel(self, reason: str) -> None:
        self.calls.append(("cancel", reason))

    async def fail(self, message: str, *, error_type: str, meter: str | None = None, detail_code: str = "") -> None:
        self.meter = meter
        self.calls.append((error_type, message))


class _Algorithm:
    def __init__(self, reason: str) -> None:
        self._reason = reason

    def run(self, _request, *, runtime, context) -> RunResult:
        del runtime
        if self._reason == "budget":
            raise BudgetExhausted(BudgetMeter.INPUT_TOKENS, 10, 11)
        return RunResult(
            answer="",
            raw={
                "answer": "",
                "usage": {},
                "result_state": {
                    "cancelled": True,
                    "cancel_reason": self._reason,
                },
            },
        )


class _CompletedAlgorithm:
    def run(self, _request, *, runtime, context) -> RunResult:
        del runtime, context
        return RunResult(
            answer="Done",
            raw={
                "answer": "Done",
                "usage": {},
                "result_state": {},
            },
        )



class _CompletedKnowledgeAlgorithm:
    def run(self, _request, *, runtime, context) -> RunResult:
        del runtime, context
        degradation = {
            "reason": "vector_candidate_stalled",
            "retrieval_mode": "dense",
            "stage": "vector_candidate_pool",
            "requested_candidate_pool": 40,
            "returned_candidate_pool": 6,
            "final_top_k": 4,
            "final_evidence_complete": False,
            "requested_top_k": 4,
            "returned_hits": 2,
            "candidate_cap": 64,
        }
        return RunResult(
            answer="Done",
            raw={
                "answer": "Done",
                "usage": {},
                "result_state": {
                    "knowledge_profile": {
                        "id": "standard",
                        "requested": "standard",
                        "auto_selected": False,
                        "auto_reason": "",
                        "degraded_stages": [],
                    },
                    "knowledge_gate": {
                        "enabled": True,
                        "sufficient": True,
                        "coverage": "full",
                        "rounds_used": 0,
                        "max_rounds": 1,
                    },
                    "knowledge_grounding": {
                        "enabled": True,
                        "marker": "_knowledge_grounding_parsed",
                        "status": "verified",
                        "failure_code": None,
                        "quotes_total": 1,
                        "quotes_verified": 1,
                        "quotes": [
                            {
                                "label": "K1",
                                "text": "private source text",
                                "verified": True,
                            }
                        ],
                    },
                    "knowledge_retrieval": {
                        "degradations": [degradation, dict(degradation)]
                    },
                    "knowledge_candidates": 6,
                    "knowledge_evidence_used": 2,
                    "queries": ["private question"],
                },
            },
        )



class _CompletedHandle(_Handle):
    def __init__(self, *, total_elapsed: float) -> None:
        super().__init__()
        self._total_elapsed = total_elapsed
        self.payload: dict | None = None
        self.snapshot: dict | None = None

    async def total_elapsed_seconds(self) -> float:
        return self._total_elapsed

    async def emit_answer(self, answer: str, **_kwargs) -> None:
        assert answer == "Done"

    async def complete(self, result: dict, snapshot=None) -> None:
        self.payload = result
        self.snapshot = snapshot


def _execute(handle: _Handle, *, reason: str) -> None:
    aio.call_from_thread(execute_run_request(
        handle,
        workflow=workflow_of(_Algorithm(reason)),
        run_request=SimpleNamespace(),
        resolved=SimpleNamespace(
            providers=SimpleNamespace(),
            strategies=SimpleNamespace(),
            agent_settings=SimpleNamespace(),
        ),
        runtime=SimpleNamespace(
            settings=SimpleNamespace(
                quota=SimpleNamespace(max_tokens_per_run=500)
            )
        ),
        principal=None,
    ))


def test_token_budget_cancellation_is_a_typed_failure() -> None:
    handle = _Handle()

    _execute(handle, reason="budget")

    assert handle.meter == "input_tokens"
    assert handle.calls == [
        (
            "budget_exhausted",
            "Budget exhausted: input_tokens.",
        )
    ]


def test_client_cancel_wins_even_when_a_global_token_cap_is_active() -> None:
    handle = _Handle(cancelled=True)

    _execute(handle, reason="budget")

    assert handle.calls == [("cancel", "client_requested_cancel")]


def test_exported_elapsed_time_keeps_the_full_resumed_run_duration() -> None:
    handle = _CompletedHandle(total_elapsed=240.25)

    aio.call_from_thread(execute_run_request(
        handle,
        workflow=workflow_of(_CompletedAlgorithm()),
        run_request=SimpleNamespace(mode="research"),
        resolved=SimpleNamespace(
            providers=SimpleNamespace(),
            strategies=SimpleNamespace(),
            agent_settings=SimpleNamespace(),
        ),
        runtime=SimpleNamespace(
            settings=SimpleNamespace(
                quota=SimpleNamespace(max_tokens_per_run=500)
            )
        ),
        principal=None,
    ))

    assert handle.payload is not None
    assert handle.payload["metrics"]["elapsed_seconds"] == 240.25


def test_rejected_completion_fence_does_not_publish_scores(monkeypatch) -> None:
    class RejectedHandle(_CompletedHandle):
        async def complete(self, result, snapshot=None):
            self.terminal_landed = False

    handle = RejectedHandle(total_elapsed=1.0)
    recorded = []
    monkeypatch.setattr("inqtrix.observability.trace_scores.record_run_scores", lambda *a, **k: recorded.append((a, k)))
    aio.call_from_thread(execute_run_request(
        handle, workflow=workflow_of(_CompletedAlgorithm()), run_request=SimpleNamespace(mode="research"),
        resolved=SimpleNamespace(providers=SimpleNamespace(), strategies=SimpleNamespace(), agent_settings=SimpleNamespace()),
        runtime=SimpleNamespace(settings=SimpleNamespace(quota=SimpleNamespace(max_tokens_per_run=0))),
        principal=None,
    ))
    assert handle.payload is None
    assert recorded == []


def test_completed_knowledge_result_persists_safe_receipt_and_snapshot() -> None:
    handle = _CompletedHandle(total_elapsed=4.5)

    aio.call_from_thread(execute_run_request(
        handle,
        workflow=workflow_of(_CompletedKnowledgeAlgorithm(), "knowledge"),
        run_request=SimpleNamespace(mode="knowledge"),
        resolved=SimpleNamespace(
            providers=SimpleNamespace(),
            strategies=SimpleNamespace(),
            agent_settings=SimpleNamespace(),
        ),
        runtime=SimpleNamespace(
            settings=SimpleNamespace(
                quota=SimpleNamespace(max_tokens_per_run=500)
            )
        ),
        principal=None,
    ))

    assert handle.payload is not None
    assert handle.snapshot is not None
    assert handle.payload["knowledge_profile"] == {
        "id": "standard",
        "requested": "standard",
        "auto_selected": False,
        "degraded_stages": [],
    }
    assert "auto_reason" not in handle.payload["knowledge_profile"]
    assert "quotes" not in handle.payload["knowledge_grounding"]
    assert "queries" not in handle.payload
    assert len(handle.payload["knowledge_retrieval"]["degradations"]) == 1
    assert handle.snapshot["knowledge_retrieval"] == (
        handle.payload["knowledge_retrieval"]
    )
    # A completed run's last snapshot says it is done, whatever its engine kept in its state.
    assert (handle.snapshot["done"], handle.snapshot["progress_estimate"]) == (True, 1.0)
    assert handle.snapshot["knowledge_evidence_used"] == 2


def test_agent_cancelled_exception_terminalizes_as_client_cancel() -> None:
    """An algorithm raising AgentCancelled ends as a CANCELLED run."""
    from inqtrix.harness.contracts.errors import AgentCancelled
    from inqtrix.execution_failures import terminate_native_run

    handle = _Handle()

    error_type = aio.call_from_thread(terminate_native_run(handle, AgentCancelled("stop")))

    assert error_type == "client_requested_cancel"
    assert handle.calls == [("cancel", "client_requested_cancel")]


# --------------------------------------------------------------------- #
# One start and one end line per execution segment
# --------------------------------------------------------------------- #


def _segments(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if " segment " in record.getMessage()]


def _run(handle, algorithm, *, mode: str = "research", answer_publisher=None) -> None:
    aio.call_from_thread(execute_run_request(
        handle,
        workflow=workflow_of(algorithm, mode),
        run_request=SimpleNamespace(mode=mode, question="", ui_language=""),
        resolved=SimpleNamespace(
            providers=SimpleNamespace(),
            strategies=SimpleNamespace(),
            agent_settings=SimpleNamespace(),
        ),
        runtime=SimpleNamespace(
            settings=SimpleNamespace(quota=SimpleNamespace(max_tokens_per_run=500))
        ),
        principal=None,
        answer_publisher=answer_publisher,
    ))


class _RaisingAlgorithm:
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    def run(self, _request, *, runtime, context) -> RunResult:
        del runtime, context
        raise self._exc


class _TerminalFailureAlgorithm:
    def run(self, _request, *, runtime, context) -> RunResult:
        del runtime, context
        return RunResult(
            answer="",
            raw={
                "answer": "",
                "usage": {},
                "result_state": {
                    "_terminal_failure": {"type": "evidence_unavailable", "message": "zzmarker7"}
                },
            },
        )


@pytest.mark.parametrize(
    ("handle", "algorithm", "expected"),
    [
        (_Handle(), _Algorithm("budget"), "status=failed, failure_code=budget_exhausted, error_type=BudgetExhausted"),
        (_Handle(cancelled=True), _Algorithm("budget"), "status=cancelled"),
        (_Handle(), _Algorithm("user_stopped"), "status=cancelled"),
        (_CompletedHandle(total_elapsed=1.0), _CompletedAlgorithm(), "status=completed"),
    ],
    ids=["budget", "client-cancel", "other-cancel", "completed"],
)
def test_each_exit_writes_one_start_and_one_end_line(
    caplog: pytest.LogCaptureFixture, handle, algorithm, expected: str
) -> None:
    with caplog.at_level(logging.INFO, logger="inqtrix"):
        _run(handle, algorithm)

    started, ended = _segments(caplog)
    assert started == f"Run {handle.run_id} segment started (mode=research)."
    assert ended.startswith(f"Run {handle.run_id} segment ended ({expected}, mode=research, seconds=")


def test_a_parked_segment_ends_as_parked(caplog: pytest.LogCaptureFixture) -> None:
    handle = _Handle()
    handle.parked = True

    with caplog.at_level(logging.INFO, logger="inqtrix"):
        _run(handle, _Algorithm("user_stopped"))

    started, ended = _segments(caplog)
    assert "status=parked" in ended


@pytest.mark.parametrize(
    ("exc", "terminal", "expected"),
    [
        (
            RuntimeError("zzmarker7"),
            "server_error",
            "status=failed, failure_code=server_error, error_type=RuntimeError",
        ),
        (None, "cancel", "status=cancelled"),
        (
            AuthorizationRevoked("zzmarker7"),
            "authorization_revoked",
            "status=failed, failure_code=authorization_revoked, error_type=AuthorizationRevoked",
        ),
    ],
    ids=["exception", "agent-cancelled", "authorization-revoked"],
)
def test_an_exception_ends_its_segment_by_its_class(
    caplog: pytest.LogCaptureFixture, exc, terminal: str, expected: str
) -> None:
    """The frame writes the end of a body that raised itself, by the exception's class."""
    from inqtrix.harness.contracts.errors import AgentCancelled

    raised = exc if exc is not None else AgentCancelled("stop")
    handle = _Handle()
    with caplog.at_level(logging.INFO, logger="inqtrix"):
        _run(handle, _RaisingAlgorithm(raised))

    started, ended = _segments(caplog)
    assert [kind for kind, _detail in handle.calls] == [terminal]
    assert expected in ended
    assert "zzmarker7" not in ended


def test_a_terminal_failure_ends_its_segment_with_its_type(caplog: pytest.LogCaptureFixture) -> None:
    handle = _Handle()
    with caplog.at_level(logging.INFO, logger="inqtrix"):
        _run(handle, _TerminalFailureAlgorithm())

    started, ended = _segments(caplog)
    assert [kind for kind, _detail in handle.calls] == ["evidence_unavailable"]
    assert "status=failed, failure_code=evidence_unavailable" in ended
    assert "zzmarker7" not in ended


class _MalformedFailureAlgorithm:
    def run(self, _request, *, runtime, context) -> RunResult:
        del runtime, context
        return RunResult(answer="", raw={"answer": "", "usage": {}, "result_state": {"_terminal_failure": "oops"}})


def test_a_malformed_returned_failure_fails_the_run_as_a_server_error() -> None:
    """The run service reads a returned failure where the chat routes read it: a marker it cannot read
    fails closed, never as a completed run."""
    handle = _Handle()
    _run(handle, _MalformedFailureAlgorithm())
    assert [kind for kind, _detail in handle.calls] == ["server_error"]


def test_a_returned_failure_without_a_message_keeps_its_type() -> None:
    """A marker that names its type but carries no text fails the run with that type and a general message."""

    class _Unexplained:
        def run(self, _request, *, runtime, context) -> RunResult:
            del runtime, context
            marker = {"type": "rate_limited", "message": ""}
            return RunResult(answer="", raw={"answer": "", "usage": {}, "result_state": {"_terminal_failure": marker}})

    handle = _Handle()
    _run(handle, _Unexplained())
    [(kind, message)] = handle.calls
    assert (kind, bool(message.strip())) == ("rate_limited", True)


def test_a_publication_failure_ends_its_segment_with_its_code(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # An agent run without an answer publisher cannot publish its answer.
    with caplog.at_level(logging.INFO, logger="inqtrix"):
        _run(_CompletedHandle(total_elapsed=1.0), _CompletedAlgorithm(), mode="agent_kernel")

    started, ended = _segments(caplog)
    assert started.endswith("segment started (mode=agent_kernel).")
    assert "status=failed, failure_code=answer_publication_unavailable" in ended


class _FencedPublisher:
    """A publisher whose publication a stop fenced off, as the durable store does."""

    async def publish(self, _handle, _answer, **_fields) -> None:
        from inqtrix.harness.contracts.errors import AgentCancelled

        raise AgentCancelled("The run was stopped while its answer was published.")


def test_a_stop_during_the_answers_publication_cancels_and_logs_no_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A stop can land after the body returned, while the frame publishes the answer. The
    run ends cancelled, and nothing logs a stop as a failed run."""
    handle = _CompletedHandle(total_elapsed=1.0)
    with caplog.at_level(logging.INFO, logger="inqtrix"):
        _run(handle, _CompletedAlgorithm(), mode="agent_kernel", answer_publisher=_FencedPublisher())

    started, ended = _segments(caplog)
    assert handle.calls == [("cancel", "client_requested_cancel")]
    assert "status=cancelled" in ended
    errors = [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]
    assert errors == []
