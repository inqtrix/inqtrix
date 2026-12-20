"""Native child failures retain stable types through the run store."""

from __future__ import annotations

from tests._workflows import workflow_of

import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Callable

from inqtrix.harness.contracts.budget import BudgetLimits, RootBudget

from inqtrix.harness.contracts.budget import BudgetMeter
import pytest

from inqtrix.harness.contracts.workflows import ChildOutcome
from inqtrix.harness.contracts.results import RunResult
from inqtrix.exceptions import (
    AgentPolicyDenied,
    AgentProviderTimeout,
    AgentRateLimited,
    AgentTimeout,
    AzureOpenAIAPIError,
)
from inqtrix.harness.contracts.errors import AgentCancelled, BudgetExhausted, AuthorizationRevoked
from inqtrix.execution_failures import classify_execution_failure
from inqtrix.runs.memory_store import RunStore
from inqtrix.services.run_service import RunService
from inqtrix.settings import AgentSettings
from tests._run_bodies import on_lane


@pytest.mark.parametrize(
    "module",
    ("inqtrix.execution_failures", "inqtrix.worker.loop"),
)
def test_failure_contract_modules_cold_import_without_service_cycle(
    module: str,
) -> None:
    """Worker failure typing must not depend on a lucky import order."""
    completed = subprocess.run(
        [sys.executable, "-c", f"import {module}"],
        capture_output=True,
        check=False,
        text=True,
    )

    assert completed.returncode == 0, completed.stderr


def test_kernel_loop_ceilings_classify_by_name() -> None:
    """The two kernel loop ceilings map onto stable codes WITHOUT the
    classifier importing langgraph or the kernel middleware (worker
    startup stays free of the optional agent extra)."""

    class GraphRecursionError(RuntimeError):
        pass

    class KernelToolBudgetExceeded(RuntimeError):
        pass

    assert (
        classify_execution_failure(GraphRecursionError("limit"))
        == "iteration_limit"
    )
    assert (
        classify_execution_failure(KernelToolBudgetExceeded("31 > 30"))
        == "tool_budget_exceeded"
    )


def test_explicit_failure_codes_beat_ambiguous_http_and_builtin_types() -> None:
    class StructuredCapabilityFailure(RuntimeError):
        code = "provider_error"
        http_status = 502

    assert (
        classify_execution_failure(StructuredCapabilityFailure())
        == "provider_error"
    )
    assert (
        classify_execution_failure(ValueError("internal bug"))
        == "server_error"
    )
    assert (
        classify_execution_failure(TypeError("internal bug"))
        == "server_error"
    )
    assert (
        classify_execution_failure(TimeoutError("local operation"))
        == "server_error"
    )
    assert (
        classify_execution_failure(AgentPolicyDenied("blocked"))
        == "policy_denied"
    )
    assert (
        classify_execution_failure(AuthorizationRevoked("share revoked"))
        == "authorization_revoked"
    )
    assert issubclass(AgentProviderTimeout, AgentTimeout)
    assert (
        classify_execution_failure(AgentProviderTimeout("request"))
        == "provider_timeout"
    )
    sdk_timeout = type("APITimeoutError", (RuntimeError,), {})()
    assert classify_execution_failure(sdk_timeout) == "provider_timeout"
    wrapped_timeout = AzureOpenAIAPIError(
        model="deployment",
        message="timed out",
        original=sdk_timeout,
    )
    assert classify_execution_failure(wrapped_timeout) == "provider_timeout"
    http_timeout = AzureOpenAIAPIError(
        model="deployment",
        status_code=408,
        message="request timeout",
    )
    assert classify_execution_failure(http_timeout) == "provider_timeout"


@pytest.mark.parametrize(
    ("original", "code"),
    [
        (ConnectionError("connection reset"), "temporary_transport"),
        (AzureOpenAIAPIError(model="deployment", status_code=503, message="unavailable"), "upstream_5xx"),
        (type("ReadTimeout", (RuntimeError,), {})(), "provider_timeout"),
        (None, "temporary_transport"),
    ],
    ids=["connection", "status", "timeout", "unnamed"],
)
def test_a_stream_broken_after_its_answer_began_is_typed_by_what_broke_it(original, code) -> None:
    """The retries of a turn whose stream broke ran out: the run fails with the code of the failure that broke the
    stream, and a break nothing names is a transport failure, never a server error."""
    from inqtrix.harness.contracts.errors import StreamInterrupted

    broken = StreamInterrupted("Azure call (chat) broke after its answer began.", original=original)

    assert classify_execution_failure(broken) == code


class _Registry:
    def __init__(self, algorithm: object) -> None:
        self._algorithm = algorithm

    def workflow(self, mode: str) -> object:
        return workflow_of(self._algorithm, mode)


class _RaisingAlgorithm:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    def run(self, _request, *, runtime, context) -> RunResult:
        del runtime, context
        raise self._exc


class _ReturnedFailureAlgorithm:
    def run(self, _request, *, runtime, context) -> RunResult:
        del runtime, context
        return RunResult(
            answer="Bitte spaeter erneut versuchen.",
            raw={
                "answer": "Bitte spaeter erneut versuchen.",
                "usage": {},
                "result_state": {
                    "_terminal_failure": {
                        "type": "rate_limited",
                        "message": "Provider rate limit exhausted.",
                    }
                },
            },
        )


def _wait_terminal(store: RunStore, run_id: str) -> dict:
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        summary = store.get(run_id)
        if summary["status"] in {"completed", "failed", "cancelled"}:
            return summary
        time.sleep(0.01)
    pytest.fail("native child did not reach a terminal state")


def _submit_child(algorithm: object) -> tuple[RunService, dict]:
    store = RunStore(
        max_concurrent=1,
        max_queue_size=2,
        completed_ttl_seconds=30,
        event_buffer_size=20,
    )
    service = RunService(
        registry=_Registry(algorithm),
        runtime=SimpleNamespace(
            settings=SimpleNamespace(
                quota=SimpleNamespace(max_tokens_per_run=0)
            )
        ),
        run_store=store,
    )
    parent = store.submit(
        mode="research",
        workflow_contract=1,
        question="Parent agent",
        stack_name="default",
        work=on_lane(lambda handle: handle.wait("waiting_for_input")),
        kind="agent",
        root_budget=RootBudget(tier="tief", limits=BudgetLimits()),
    )
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if store.get(parent["run_id"])["status"] == "waiting_for_input":
            break
        time.sleep(0.01)
    else:
        pytest.fail("native parent did not park before child submission")
    summary = service.submit(
        question="Research child",
        history="",
        messages=[],
        resolved=SimpleNamespace(
            mode="research",
            stack_name="",
            agent_overrides={},
            knowledge_filters={},
            providers=SimpleNamespace(),
            strategies=SimpleNamespace(),
            agent_settings=AgentSettings(),
        ),
        workspace_id="workspace-a",
        kind="agent_child",
        parent_run_id=parent["run_id"],
        root_run_id=parent["run_id"],
        parent_task_id="task-1",
        parent_task_attempt=1,
    )
    return service, _wait_terminal(store, str(summary["run_id"]))


@pytest.mark.parametrize(
    ("exception_factory", "status", "error_type"),
    [
        (
            lambda: AgentRateLimited("model-a", RuntimeError("429")),
            "failed",
            "rate_limited",
        ),
        (
            lambda: AgentProviderTimeout("provider request"),
            "failed",
            "provider_timeout",
        ),
        (
            lambda: AgentTimeout("run deadline"),
            "failed",
            "run_timeout",
        ),
        (
            lambda: ConnectionError("connection reset"),
            "failed",
            "temporary_transport",
        ),
        (
            lambda: AzureOpenAIAPIError(
                model="deployment", status_code=503, message="unavailable"
            ),
            "failed",
            "upstream_5xx",
        ),
        (
            lambda: AzureOpenAIAPIError(
                model="deployment", status_code=400, message="invalid"
            ),
            "failed",
            "provider_error",
        ),
        (
            lambda: BudgetExhausted(BudgetMeter.INPUT_TOKENS, 100, 101),
            "failed",
            "budget_exhausted",
        ),
        (
            lambda: AgentCancelled("client"),
            "cancelled",
            "cancelled",
        ),
    ],
    ids=[
        "rate-limit",
        "timeout",
        "run-timeout",
        "transport",
        "upstream-5xx",
        "provider-4xx",
        "token-budget",
        "client-cancel",
    ],
)
def test_native_child_terminal_type_reaches_the_parent_as_its_failure_code(
    exception_factory: Callable[[], Exception],
    status: str,
    error_type: str,
) -> None:
    service, child = _submit_child(_RaisingAlgorithm(exception_factory()))

    assert child["status"] == status
    if status == "failed":
        if error_type == "budget_exhausted":
            assert child["error"]["meter"] == "input_tokens"
        assert child["error"]["type"] == error_type
    else:
        assert child["error"] is None

    assert ChildOutcome.from_row(child["run_id"], child).stop_reason == error_type


def test_returned_graph_rate_limit_marker_cannot_complete_native_child() -> None:
    service, child = _submit_child(_ReturnedFailureAlgorithm())

    assert child["status"] == "failed"
    assert child["error"]["type"] == "rate_limited"
    assert ChildOutcome.from_row(child["run_id"], child).stop_reason == "rate_limited"
