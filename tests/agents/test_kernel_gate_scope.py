"""The knowledge gate names the collections it may reach.

A knowledge approval that asks about "the project's internal
collections" without naming a single one — while the run's boundary is
already pinned at submission and enforced server-side — makes the user
decide blind. That is
the defect; these tests pin that the card carries the names, that a
non-knowledge gate stays untouched, and that an unreadable catalog omits
the line instead of inventing one (No Silent Fallbacks).
"""

from __future__ import annotations

import dataclasses
import logging
from types import SimpleNamespace

import pytest

from inqtrix.agents.kernel.algorithm import _knowledge_scope_names
from inqtrix.harness import tool_presentations
from inqtrix.plugins.knowledge.operations import CollectionSummary, CollectionsListOutput
from inqtrix.harness.contracts.errors import AuthorizationRevoked
from tests._catalog import answering, declared_catalog
from tests.test_capabilities import ANON
from tests._process_loop import run_on_configured_loop


class _StubRegistry:
    """A plugin catalog whose collection listing returns a fixed, already scope-filtered list."""

    def __init__(self, names: list[str] | None = None, error: Exception | None = None):
        self._names = names or []
        self._error = error
        self.calls: list[tuple[str, dict]] = []
        self.catalog = answering({"knowledge.collections.list": self._list})

    async def _list(self, payload, _context) -> CollectionsListOutput:
        self.calls.append(("knowledge.collections.list", payload.model_dump()))
        if self._error is not None:
            raise self._error
        return CollectionsListOutput(collections=[
            CollectionSummary(id=f"kc_{index}", name=name, embedding_model="stub", document_count=0)
            for index, name in enumerate(self._names)
        ])


def _deps(registry: _StubRegistry | None) -> SimpleNamespace:
    return SimpleNamespace(plugin_registry=registry.catalog if registry is not None else None, execution=ANON)


KNOWLEDGE_ACTION = [{"tool": "search_project_knowledge", "args": {"query": "x"}}]


def _scope(deps, actions):
    """The card's knowledge line for *actions*, with the tools presented as the server declares them."""
    return run_on_configured_loop(_knowledge_scope_names(deps, actions, tool_presentations(declared_catalog())))


def test_knowledge_gate_names_its_collections_sorted():
    registry = _StubRegistry(["Vertraege", "EU-AI-Act-vec"])

    names = _scope(_deps(registry), KNOWLEDGE_ACTION)

    # Sorted so the approval payload stays replay-identical.
    assert names == ["EU-AI-Act-vec", "Vertraege"]
    assert registry.calls == [("knowledge.collections.list", {})]


def test_document_read_gate_carries_the_same_scope():
    registry = _StubRegistry(["EU-AI-Act-vec"])

    names = _scope(_deps(registry), [{"tool": "read_project_document", "args": {"document_id": "kd_1"}}])

    assert names == ["EU-AI-Act-vec"]


def test_non_knowledge_gate_asks_no_catalog_at_all():
    registry = _StubRegistry(["EU-AI-Act-vec"])

    names = _scope(_deps(registry), [{"tool": "web_instant", "args": {"query": "x"}}])

    assert names is None
    assert registry.calls == []


def test_empty_boundary_is_reported_as_empty_not_as_absent():
    """A run pinned to NOTHING is a real state and must stay visible —
    it is the difference between 'searches nothing' and 'we don't know'."""
    names = _scope(_deps(_StubRegistry([])), KNOWLEDGE_ACTION)

    assert names == []


def test_unreadable_catalog_omits_the_line_and_warns(caplog):
    registry = _StubRegistry(error=RuntimeError("catalog down"))

    with caplog.at_level(logging.WARNING, logger="inqtrix"):
        names = _scope(_deps(registry), KNOWLEDGE_ACTION)

    assert names is None
    assert any("Knowledge scope for approval" in record.message for record in caplog.records)


def test_missing_registry_omits_the_line():
    assert _scope(_deps(None), KNOWLEDGE_ACTION) is None


def _names(deps):
    return _scope(deps, KNOWLEDGE_ACTION)


def _hydrate(deps):
    from inqtrix.agents.kernel.algorithm import KernelAgentAlgorithm
    from tests._catalog import kernel_tooling

    deps.source_policy = SimpleNamespace(knowledge="available")
    deps.collection_catalog_loaded = False
    run_on_configured_loop(KernelAgentAlgorithm(
        control_store=None, checkpointer=None, platform=None, **kernel_tooling()
    )._hydrate_collection_catalog(deps))


def _count(deps):
    from inqtrix.agents.kernel.segment_host import KernelAnalysisSources, KernelSegmentHost

    # The kernel's segment context carries the kernel's host.
    deps.execution = dataclasses.replace(deps.execution, host=KernelSegmentHost(deps))
    return run_on_configured_loop(KernelAnalysisSources(3).collection_documents(deps.execution))


@pytest.mark.parametrize("read", [_names, _hydrate, _count], ids=["gate-card", "catalog-block", "analysis-population"])
def test_a_revoked_authority_ends_the_advisory_read_instead_of_being_swallowed(read):
    """The catalog is advisory, a lost authority is not: swallowed, the segment would work on until its next checkpoint."""
    registry = _StubRegistry(error=AuthorizationRevoked("the run lost its authority"))

    with pytest.raises(AuthorizationRevoked):
        read(_deps(registry))
