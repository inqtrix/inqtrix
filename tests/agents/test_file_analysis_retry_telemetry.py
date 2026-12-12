"""A provider retry during a document analysis is visible, under its own node.

The analysis reads a document window by window, each window one structured
answer of the segment's model port; a slow provider retries such a call, and
the reader sees that on the file-analysis step and in the execution phase.
The port books what each call cost and names its route once.
"""

from __future__ import annotations

from typing import Any

from inqtrix.agents.control_memory import MemoryAgentControlStore
from inqtrix.agents.kernel.deps import KernelDeps
from inqtrix.agents.kernel.segment_ports import KernelModelPort
from inqtrix.harness.contracts.events import ACTIVITY_EVENT
from inqtrix.plugins.documents.sweep import ANALYSIS_NODE, WindowExtraction
from inqtrix.providers.attempts import report_retry
from inqtrix.providers.base import StructuredLLMResponse, sync_twin
from inqtrix.providers.gateway import ModelGateway
from inqtrix.settings import AgentPlatformSettings, ModelSettings
from tests._process_loop import run_on_configured_loop
from tests.agents._agent_helpers import record_events

NOTICE = {
    "attempt": 1, "max_attempts": 3, "delay_seconds": 0.25,
    "error_code": "provider_timeout", "operation": "complete_structured",
}


class _WindowRetryLLM:
    """A provider with only the sync call that reports one transient retry on every window call."""

    models = ModelSettings(reasoning_model="base", tier_mid_model="mid")

    def supports_structured_output(self, *, model: str | None = None) -> bool:
        return True

    def complete_structured(self, prompt: str, *, schema_name: str, **kwargs: Any) -> StructuredLLMResponse:
        del prompt, kwargs
        if schema_name == "WindowExtraction":
            report_retry("model", dict(NOTICE))
        return StructuredLLMResponse(
            parsed={"findings": [], "more_relevant": False},
            content='{"findings": [], "more_relevant": false}',
            prompt_tokens=7,
            completion_tokens=5,
        )

    async def acomplete_structured(self, prompt: str, **kwargs: Any) -> StructuredLLMResponse:
        # Served on the provider lane: the retry is reported from a thread of that lane.
        return await sync_twin(self, "complete_structured", prompt, **kwargs)


def test_two_window_calls_surface_their_retries_book_their_usage_and_name_their_route_once():
    llm = _WindowRetryLLM()
    events: list[tuple[str, dict[str, Any]]] = []
    deps = KernelDeps(
        run_id="run_retry", control=MemoryAgentControlStore(), platform=AgentPlatformSettings(), llm=llm,
        model=None, reasoning_effort=None, timeout=5.0,
    )
    deps.model_gateway = ModelGateway(llm, models=llm.models, platform=deps.platform, timeout_seconds=5.0)
    record_events(deps, events)
    port = KernelModelPort(deps)

    async def two_windows() -> list[Any]:
        route = port.route(ANALYSIS_NODE)
        return [await port.complete_structured(route, f"window {n}", schema=WindowExtraction) for n in (1, 2)]

    outcomes = run_on_configured_loop(two_windows())

    assert [outcome.value for outcome in outcomes] == [WindowExtraction(findings=[], more_relevant=False)] * 2
    retries = [payload for kind, payload in events if kind == ACTIVITY_EVENT]
    assert len(retries) == 2 and {row["phase"] for row in retries} == {"execution"}
    assert [payload["node"] for kind, payload in events if kind == "inqtrix.node.model_resolution"] == [
        "agent_file_analysis"
    ]
    assert deps.usage == {"prompt_tokens": 14, "completion_tokens": 10}
