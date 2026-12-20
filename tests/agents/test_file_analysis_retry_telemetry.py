"""A provider retry during a document analysis lives in its call's liveness, under its own node.

The analysis reads a document window by window, each window one structured
answer of the segment's model port; a slow provider retries such a call, and
the call's progress counts the retry as numbers, never as a row or a sentence.
The port books what each call cost and names its route once.
"""

from __future__ import annotations

import pytest
import time
from typing import Any

from inqtrix.agents.control_memory import MemoryAgentControlStore
from inqtrix.agents.kernel.deps import KernelDeps
from inqtrix.agents.kernel.segment_ports import KernelModelPort
from inqtrix.harness.contracts.progress import LivenessCount, bind_liveness
from inqtrix.plugins.documents.sweep import ANALYSIS_NODE, WindowExtraction
from inqtrix.providers import base
from inqtrix.providers.attempts import call_with_retries
from inqtrix.providers.base import StructuredLLMResponse
from inqtrix.providers.gateway import ModelGateway
from inqtrix.settings import AgentPlatformSettings, ModelSettings
from tests._process_loop import run_on_configured_loop
from tests.agents._agent_helpers import record_events


class _WindowRetryLLM:
    """A provider whose every window call fails once and is sent again, through the one retry loop of a provider."""

    manages_provider_attempts = True

    models = ModelSettings(reasoning_model="base", tier_mid_model="mid")

    def supports_structured_output(self, *, model: str | None = None) -> bool:
        return True

    async def acomplete_structured(self, prompt: str, *, schema_name: str, **kwargs: Any) -> StructuredLLMResponse:
        del prompt, kwargs
        failed = False

        async def send(_settlement) -> StructuredLLMResponse:
            nonlocal failed
            if schema_name == "WindowExtraction" and not failed:
                failed = True
                raise RuntimeError("provider timeout")
            from inqtrix.providers.attempts import AttemptUsage

            _settlement.usage = AttemptUsage(7, 5)
            return StructuredLLMResponse(
                parsed={"findings": [], "more_relevant": False},
                content='{"findings": [], "more_relevant": false}',
                prompt_tokens=7,
                completion_tokens=5,
            )

        return await call_with_retries(
            send,
            provider_label="Probe",
            model="mid",
            operation="complete_structured",
            deadline=time.monotonic() + 5.0,
            outer_deadline=None,
            timeout_label="Probe",
            transient_for=lambda _exc: True,
        )


@pytest.mark.usefixtures("standalone_provider_calls")
def test_two_window_calls_count_their_retries_in_the_calls_liveness_book_their_usage_and_name_their_route_once(
    monkeypatch, standalone_provider_calls,
):
    monkeypatch.setattr(base, "_retry_delay_seconds", lambda *_args: 0.0)
    llm = _WindowRetryLLM()
    events: list[tuple[str, dict[str, Any]]] = []
    deps = KernelDeps(
        run_id="run_retry", control=MemoryAgentControlStore(), platform=AgentPlatformSettings(), llm=llm,
        model=None, reasoning_effort=None, timeout=5.0,
    )
    deps.model_gateway = ModelGateway(llm, models=llm.models, platform=deps.platform, timeout_seconds=5.0)
    record_events(deps, events)
    port = KernelModelPort(deps)
    count = LivenessCount()

    async def two_windows() -> list[Any]:
        route = port.route(ANALYSIS_NODE)
        # The call's scope, as dispatch binds it for the handler that asks the port.
        with bind_liveness(count):
            return [await port.complete_structured(route, f"window {n}", schema=WindowExtraction) for n in (1, 2)]

    outcomes = run_on_configured_loop(two_windows())

    assert [outcome.value for outcome in outcomes] == [WindowExtraction(findings=[], more_relevant=False)] * 2
    assert (count.provider_calls, count.retries) == (4, 2)
    assert [kind for kind, _ in events] == ["inqtrix.node.model_resolution"]
    assert [payload["node"] for _, payload in events] == ["agent_file_analysis"]
    assert standalone_provider_calls.measured == [(7, 5), (7, 5)]
