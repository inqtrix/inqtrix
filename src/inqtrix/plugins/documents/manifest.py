"""The manifest of the documents plugin: one operation, the analysis of whole project documents.

The plugin reads its documents through the knowledge operations (:mod:`inqtrix.plugins.documents.ports`),
so it needs the ports of the knowledge plugin beside its own: without that plugin no read reaches a document.
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any

from inqtrix.harness import EventPhaseReporter, phase_progress, phase_rows
from inqtrix.harness.contracts.errors import BudgetExhausted
from inqtrix.harness.contracts.results import RunRequest, RunResult
from inqtrix.harness.contracts.workflows import ResumeMode, WorkflowDefinition, WorkflowPhase
from inqtrix.observability.otel import phase_span
from inqtrix.harness.contracts.budget import BudgetPurpose
from inqtrix.harness.contracts.evidence import SourceKind
from inqtrix.harness.contracts.operations import (
    ApprovalRule,
    Effect,
    ExecutionKind,
    GateMode,
    IconKey,
    OperationSpec,
    Presentation,
    TargetKind,
)
from inqtrix.harness.contracts.plugins import PLUGIN_CONTRACT_VERSION, PluginFactory, PluginManifest
from inqtrix.plugins.documents.operations import (
    AnalysisJob,
    DocumentAnalysisInput,
    DocumentAnalysisOutput,
    analyze_document_tool,
    build_analyze_handler,
)
from inqtrix.plugins.documents.ports import AnalysisSourcesPort
from inqtrix.plugins.documents.sweep import ANALYSIS_NODE, ANALYSIS_PROGRESS, analyse_documents
from inqtrix.version import __display_version__

PLUGIN_ID = "documents"
REQUIRES: tuple[str, ...] = ("analysis_sources", "knowledge")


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
                budget_purpose=BudgetPurpose.EXTRACTION,
                version=2,
                summary="Read whole project documents window by window and answer named fields from verified passages.",
                input_model=DocumentAnalysisInput,
                output_model=DocumentAnalysisOutput,
                effect=Effect.READ,
                idempotent=True,
                execution_kind=ExecutionKind.WORKFLOW,
                approval=ApprovalRule(strict=GateMode.GATE, balanced=GateMode.FREE, autonomous=GateMode.FREE),
                handler=build_analyze_handler(sources),
                presentation=Presentation(
                    label_key="agent.tools.analyzeDocument",
                    icon_key=IconKey.DOCUMENT,
                    gate_context=frozenset({"knowledge_scope"}),
                    target_args=(("document_ids", TargetKind.DOCUMENT), ("fields", TargetKind.FIELD)),
                    progress=ANALYSIS_PROGRESS,
                    phase_hint="read_evidence",
                ),
                model_tool=analyze_document_tool(sources),
                source_kind=SourceKind.KNOWLEDGE,
            ),
        ),
    )


def _build(ports: Any) -> PluginManifest:
    return build_manifest(ports.analysis_sources)


FACTORY = PluginFactory(plugin_id=PLUGIN_ID, requires=REQUIRES, build=_build)


_READING = WorkflowPhase(
    phase_id="document_analysis", label_key="agent.phases.readEvidence",
    routing_node=ANALYSIS_NODE, budget_purpose=BudgetPurpose.EXTRACTION,
)


@dataclass(frozen=True)
class DocumentAnalysisRunner:
    """One read-only child. A new attempt starts from its pinned request."""

    sources: AnalysisSourcesPort
    open_segment: Any

    async def run(self, request: RunRequest, *, runtime: Any, context: Any) -> RunResult:
        """Read and verify windows once, retaining a partial reading at a budget boundary."""
        job = AnalysisJob.model_validate(request.workflow_input)
        ctx = await self.open_segment(request, context)
        # A cancelled task leaves a phase unfinished. The scope that bound the live
        # context must still exit on this task, including on worker shutdown.
        progress_scope = (
            ctx.progress.bind("phase", _READING.phase_id, operation_id="documents.analyze")
            if ctx.progress is not None else phase_progress(None)(_READING.phase_id)
        )
        with progress_scope as reporter:
            phases = EventPhaseReporter(
                (_READING,), emit=phase_rows(ctx.events.emit), span=phase_span, progress=lambda _: nullcontext(reporter),
            )
            with phases.phase(_READING.phase_id) as progress:
                outcome = await analyse_documents(
                    ctx, self.sources, progress=progress, objective=request.question, criteria=job.fields,
                    documents=[(doc, "") for doc in job.document_ids], window_limit=job.windows,
                    collection_documents=await self.sources.collection_documents(ctx),
                )
                state: dict[str, Any] = {}
                if isinstance(outcome.halted, BudgetExhausted):
                    if not any(d.windows_analysed and not d.failure for d in outcome.report.documents):
                        raise outcome.halted
                    state["stop_reason"] = outcome.halted.meter.value
        await ctx.events.flush()
        state["phases"] = phases.snapshot()
        # The parent labels the verified source sections. Free model claims and duplicate
        # quote text never leave this segment.
        output = {
            "report": outcome.report.model_dump(mode="json", exclude={"findings": {"__all__": {"claim", "quote"}}}),
            "evidence": outcome.evidence,
            "opened": outcome.opened,
            "halted": outcome.halted is not None,
        }
        return RunResult(answer="", raw={"result_state": state, "workflow_output": output})


def document_workflow(sources: AnalysisSourcesPort, open_segment: Any) -> WorkflowDefinition:
    """The internal analysis workflow available to a kernel with project knowledge."""
    return WorkflowDefinition(
        workflow_id="document_analysis", contract_version=1, display_name="Document analysis",
        supports_chat_completions=False, root_allowed=False, resume=ResumeMode.RESTART,
        input_model=AnalysisJob, research_metrics=False, phases=(_READING,), terminal_node=_READING.phase_id,
        runner=DocumentAnalysisRunner(sources, open_segment),
    )
