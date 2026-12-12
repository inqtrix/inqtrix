"""The research child as a generated tool: the kernel's checks before the call and its report after it.

``run_web_research`` comes from the builtin workflow operation ``web.research``. The kernel still
admits the call (the window of recent sources, the server's profile) and writes what the model
reads; a tier that takes the tool away is refused by its guard, with the hint of its manifest.
"""

from __future__ import annotations

import pytest

pytest.importorskip("langchain")

from inqtrix.agents.kernel.deps import KernelDeps, set_kernel_deps  # noqa: E402
from inqtrix.exceptions import AgentPolicyDenied  # noqa: E402
from inqtrix.harness.contracts.events import ACTIVITY_EVENT  # noqa: E402
from inqtrix.harness.contracts.workflows import CHILD_RUNS_UNAVAILABLE  # noqa: E402
from tests._catalog import bound_kernel_tools, kernel_segment  # noqa: E402
from tests._process_loop import run_on_configured_loop


def _deps(events: list | None = None) -> KernelDeps:
    deps = KernelDeps(
        run_id="run_research", control=None, platform=None, llm=None,
        model=None, reasoning_effort=None, timeout=1.0,
    )
    if events is not None:
        deps.event_sink = lambda kind, payload: events.append((kind, payload))
    kernel_segment(deps)
    set_kernel_deps(deps)
    return deps


def _research(question: str = "Marktlage Klimaanlagen 2026"):
    tools = {tool.name: tool for tool in bound_kernel_tools()}
    return tools["run_web_research"].invoke({
        "type": "tool_call", "name": "run_web_research", "id": "call_research", "args": {"question": question},
    })


def test_a_tier_that_takes_the_tool_away_refuses_before_the_kernels_own_check():
    """The tier's refusal comes first, as it always did: no second text, no activity row of the research child."""
    events: list = []
    deps = _deps(events)
    deps.tier = "schnell"
    try:
        message = _research()
    finally:
        set_kernel_deps(None)

    assert (message.status, message.content) == (
        "error",
        "Tool blocked: Tool run_web_research is not available in the tier 'schnell' — use the existing results. "
        "Mention this restriction in the answer.",
    )
    assert [row for kind, row in events if kind == ACTIVITY_EVENT] == []


def test_a_research_call_whose_child_does_not_start_is_no_use_of_the_web():
    deps = _deps()
    deps.web_research_profile = "compact"
    try:
        message = _research()
    finally:
        set_kernel_deps(None)

    # Without child runs the call starts nothing and fails visibly; no use of the web is counted.
    assert (message.status, message.content) == ("error", f"Tool unavailable: {CHILD_RUNS_UNAVAILABLE}")
    assert deps.tool_use_counts.get("web", 0) == 0


def test_a_tier_that_takes_web_research_away_names_the_hint_of_its_manifest():
    """The check per assignment of a batch reads the hint where the tool declares it."""
    deps = _deps()
    deps.tier = "schnell"
    try:
        with pytest.raises(AgentPolicyDenied) as refused:
            run_on_configured_loop(deps.require_tool_allowed("run_web_research"))
    finally:
        set_kernel_deps(None)

    assert str(refused.value) == "Tool run_web_research is not available in the tier 'schnell' — use the existing results."
