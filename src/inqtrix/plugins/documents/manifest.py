"""The manifest of the documents plugin: one operation, the analysis of whole project documents.

The plugin reads its documents through the knowledge operations (:mod:`inqtrix.plugins.documents.ports`),
so it needs the ports of the knowledge plugin beside its own: without that plugin no read reaches a document.
"""

from __future__ import annotations

from typing import Any

from inqtrix.harness.contracts.evidence import SourceKind
from inqtrix.harness.contracts.operations import (
    ApprovalRule,
    Effect,
    ExecutionKind,
    GateMode,
    IconKey,
    OperationSpec,
    Presentation,
)
from inqtrix.harness.contracts.plugins import PLUGIN_CONTRACT_VERSION, PluginFactory, PluginManifest
from inqtrix.plugins.documents.operations import (
    DocumentAnalysisInput,
    DocumentAnalysisOutput,
    analyze_document_tool,
    build_analyze_handler,
)
from inqtrix.plugins.documents.ports import AnalysisSourcesPort
from inqtrix.version import __display_version__

PLUGIN_ID = "documents"
REQUIRES: tuple[str, ...] = ("analysis_sources", "knowledge", "segment_host")


def build_manifest(sources: AnalysisSourcesPort) -> PluginManifest:
    """The documents plugin over the port *sources*."""
    return PluginManifest(
        plugin_id=PLUGIN_ID,
        version=__display_version__,
        contract_version=PLUGIN_CONTRACT_VERSION,
        namespaces=("documents",),
        requires=REQUIRES,
        operations=(
            OperationSpec(
                operation_id="documents.analyze",
                version=1,
                summary="Read whole project documents window by window and answer named fields from verified passages.",
                input_model=DocumentAnalysisInput,
                output_model=DocumentAnalysisOutput,
                effect=Effect.READ,
                idempotent=True,
                execution_kind=ExecutionKind.INLINE,
                approval=ApprovalRule(strict=GateMode.GATE, balanced=GateMode.FREE, autonomous=GateMode.FREE),
                handler=build_analyze_handler(sources),
                presentation=Presentation(
                    label_key="agent.tools.analyzeDocument",
                    icon_key=IconKey.DOCUMENT,
                    gate_context=frozenset({"knowledge_scope"}),
                    target_args=("document_ids", "fields"),
                ),
                model_tool=analyze_document_tool(sources),
                source_kind=SourceKind.KNOWLEDGE,
            ),
        ),
    )


def _build(ports: Any) -> PluginManifest:
    return build_manifest(ports.analysis_sources)


FACTORY = PluginFactory(plugin_id=PLUGIN_ID, requires=REQUIRES, build=_build)
