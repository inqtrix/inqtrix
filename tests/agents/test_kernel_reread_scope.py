"""A cleared tool result points only to a tool the run may call now.

A skill's tool list refuses a call at the call, not in the offer: the model is still offered a
tool it may not use. A placeholder that named such a tool would point the model at a call that
is refused, and the cleared result would stay out of reach while the skill is active.

The tests hold the function both stages ask, compaction and the recovery of a model call; by
decision there is no test per stage.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("langchain")

from inqtrix.harness.runtime.compaction import reread_scope  # noqa: E402
from inqtrix.agents.kernel.deps import KernelDeps  # noqa: E402
from tests._catalog import kernel_segment  # noqa: E402

OFFERED_TOOLS = [
    {"name": "read_project_document"},
    {"name": "search_project_knowledge"},
    {"name": "read_canvas"},
    {"name": "read_context"},
]


def _offered(deps: KernelDeps) -> SimpleNamespace:
    """A model call that offers the four tools, in the segment of *deps*."""
    return SimpleNamespace(tools=OFFERED_TOOLS, runtime=SimpleNamespace(context=deps.segment_context()))


def _deps() -> KernelDeps:
    deps = KernelDeps(
        run_id="run_reread", control=None, platform=None, llm=None,
        model=None, reasoning_effort=None, timeout=1.0,
    )
    kernel_segment(deps)
    return deps


def test_without_a_skill_every_offered_tool_is_a_way_back():
    scope = reread_scope(_offered(_deps()))

    assert scope.tools == {"read_project_document", "search_project_knowledge", "read_canvas", "read_context"}


def test_a_tool_an_active_skill_refuses_is_no_way_back():
    deps = _deps()
    deps.allowed_tool_union = {"search_project_knowledge"}

    scope = reread_scope(_offered(deps))

    # The archive's reader stays free under every restriction; the document reader does not.
    assert "read_project_document" not in scope.tools
    assert {"search_project_knowledge", "read_canvas"} <= scope.tools
    assert scope.archive_prefix == deps.context_archive_prefix


def test_the_check_has_no_side_effect(caplog):
    """The scope is asked at every model call: a refused tool writes no warning there."""
    deps = _deps()
    deps.allowed_tool_union = {"search_project_knowledge"}
    caplog.clear()

    with caplog.at_level("WARNING"):
        scope = reread_scope(_offered(deps))

    assert "read_project_document" not in scope.tools
    assert caplog.records == []
