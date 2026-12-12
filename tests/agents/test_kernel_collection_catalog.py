"""The kernel run knows WHICH collections it may search.

The mission engine has listed its collections in the planner prompt
since day one; the kernel had nothing. It searched blind — rephrasing
queries instead of narrowing to a named collection — while its own tool
docstring promised "projektweit in allem Sichtbaren", which the run's
pinned boundary contradicts. These tests pin the three states the block
must distinguish: named collections, an explicitly EMPTY boundary, and
an unreadable catalog (block omitted, never a false emptiness).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from inqtrix.agents.prompts import build_kernel_user_message
from inqtrix.prompt_language import resolve_answer_language
from tests._catalog import declared_tool_names, kernel_tooling
from tests._process_loop import run_on_configured_loop

CATALOG = [
    {"name": "EU-AI-Act-vec", "collection_id": "kc_a7be", "document_count": 11},
    {"name": "Vertraege", "collection_id": "kc_1234", "document_count": 3},
]


def test_message_names_every_admitted_collection_with_its_id():
    message = build_kernel_user_message("Frage?", tool_names=declared_tool_names(), collection_catalog=CATALOG, answer_language=resolve_answer_language("Frage?"))

    assert "Knowledge collections released for this run" in message
    assert "- EU-AI-Act-vec -> kc_a7be (11 documents)" in message
    assert "- Vertraege -> kc_1234 (3 documents)" in message


def test_message_states_the_scope_rule_the_tool_actually_follows():
    """The old docstring promised a project-wide sweep; the run is
    pinned. The rule must match reality or the model narrows wrongly."""
    message = build_kernel_user_message("Frage?", tool_names=declared_tool_names(), collection_catalog=CATALOG, answer_language=resolve_answer_language("Frage?"))

    assert "without collection_ids" in message
    assert "EXACTLY this release" in message


def test_empty_boundary_is_stated_not_hidden():
    message = build_kernel_user_message("Frage?", tool_names=declared_tool_names(), collection_catalog=[], answer_language=resolve_answer_language("Frage?"))

    assert "no collection released for this run" in message
    # ... and it tells the model that searching anyway is pointless.
    assert "NO project knowledge" in message
    assert "do not search for it" in message
    assert "Mention the absence only when the assignment demands project knowledge" in message
    assert "say so openly" not in message


def test_unreadable_catalog_omits_the_block_entirely():
    """None must never render as "no collections" — that would make an
    infrastructure failure look like an empty knowledge base."""
    message = build_kernel_user_message("Frage?", tool_names=declared_tool_names(), collection_catalog=None, answer_language=resolve_answer_language("Frage?"))

    assert "Knowledge collections released" not in message
    assert "no collection released" not in message


class _Collections:
    """The knowledge service as the catalog operation reads it: what the given visibility may see."""

    def __init__(self) -> None:
        self.read_with: list[Any] = []

    async def list_collections(self, *, visible_to: Any) -> list[Any]:
        self.read_with.append(visible_to)
        return [SimpleNamespace(id="kc_a7be", name="EU-AI-Act-vec", embedding_model="stub", document_count=11)]


def test_the_kernel_lists_its_collections_before_the_model_loop_binds_the_segment():
    """The first message is built before the segment binds its deps for the model loop.

    The catalog comes from ``knowledge.collections.list``; the knowledge plugin asks the
    kernel's segment host for the actor's visibility, and the host reads the segment the
    call is bound to. A catalog read outside that binding failed, the kernel omitted the
    block, and the model searched without knowing its collections.
    """
    from inqtrix.agents.kernel.algorithm import KernelAgentAlgorithm
    from inqtrix.agents.kernel.deps import bound_kernel_deps, set_kernel_deps
    from inqtrix.agents.kernel.segment_host import KernelSegmentHost
    from tests._catalog import catalog
    from tests.harness.dispatch_probe import segment

    service = _Collections()
    deps = SimpleNamespace(
        plugin_registry=catalog(host=KernelSegmentHost(), knowledge=service),
        execution=segment(),
        visible_to="visibility of the actor",
        source_policy=SimpleNamespace(knowledge="available"),
        collection_catalog_loaded=False,
        collection_catalog=None,
    )
    algorithm = KernelAgentAlgorithm(
        control_store=None, checkpointer=None, platform=None, **kernel_tooling()
    )
    outer = bound_kernel_deps()
    set_kernel_deps(None)  # No model loop runs: nothing binds this segment.
    try:
        run_on_configured_loop(algorithm._hydrate_collection_catalog(deps))
    finally:
        set_kernel_deps(outer)

    assert deps.collection_catalog == (
        {"collection_id": "kc_a7be", "name": "EU-AI-Act-vec", "document_count": 11},
    )
    assert service.read_with == ["visibility of the actor"]


def test_a_server_without_the_knowledge_plugin_has_no_collections_and_nothing_failed(caplog):
    """A server without knowledge builds no knowledge plugin; its runs have no collections.

    The run's source policy names knowledge available by default, and the deployment decides
    whether the plugin exists. Asking the catalog of such a server logged a warning with a stack
    trace in every run and left the model without the rule that the run has no project knowledge.
    """
    import logging

    from inqtrix.agents.kernel.algorithm import KernelAgentAlgorithm
    from inqtrix.agents.kernel.segment_host import KernelSegmentHost
    from tests._catalog import catalog
    from tests.harness.dispatch_probe import segment

    deps = SimpleNamespace(
        plugin_registry=catalog(host=KernelSegmentHost()),
        execution=segment(),
        visible_to=None,
        source_policy=SimpleNamespace(knowledge="available"),
        collection_catalog_loaded=False,
        collection_catalog=None,
    )
    algorithm = KernelAgentAlgorithm(
        control_store=None, checkpointer=None, platform=None, **kernel_tooling()
    )
    caplog.clear()  # The catalog's own notes on the plugins it did not build are not the run's.
    with caplog.at_level(logging.WARNING, logger="inqtrix"):
        run_on_configured_loop(algorithm._hydrate_collection_catalog(deps))

    assert deps.collection_catalog == ()
    assert [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING] == []


def test_the_search_tool_description_no_longer_promises_a_project_wide_sweep():
    """The description IS the model's contract for the argument; a false
    promise there is a silent scope lie. The search tool's description lives
    in the knowledge plugin's manifest; the kernel's own tools keep none."""
    from pathlib import Path

    from inqtrix.agents.kernel import projections
    from inqtrix.plugins.knowledge.manifest import KNOWLEDGE_SEARCH_TOOL

    source = "".join(
        path.read_text(encoding="utf-8") for path in sorted(Path(projections.__file__).parent.glob("*.py"))
    )

    assert "project-wide" not in source
    assert "project-wide" not in KNOWLEDGE_SEARCH_TOOL.description
    assert 'the list "Knowledge collections released for this run"' in KNOWLEDGE_SEARCH_TOOL.description
