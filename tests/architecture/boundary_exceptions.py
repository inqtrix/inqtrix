"""Known layer violations: a ratchet that only shrinks, down to empty."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BoundaryException:
    """One edge the layer table forbids, and why it still does.

    Where the import stands is the scanner's to say: the check names the file and
    line it read, so the list holds nothing that a moved import could make stale.
    """

    importer: str
    imported: str
    reason: str


BOUNDARY_EXCEPTIONS: tuple[BoundaryException, ...] = (
    BoundaryException(
        "inqtrix.agents.checkpoint_guard",
        "inqtrix.runs.ports",
        "product code still reaches infrastructure directly",
    ),
    BoundaryException(
        "inqtrix.agents.checkpointing",
        "inqtrix.core.constants",
        "product code still reaches application code directly",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.algorithm",
        "inqtrix.core.context",
        "product code still reaches application code directly",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.algorithm",
        "inqtrix.runs.shared",
        "product code still reaches infrastructure directly",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.state",
        "langchain.agents.middleware",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.state",
        "langchain_core.messages",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.state",
        "langgraph.channels.delta",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.state",
        "langgraph.graph.message",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.projections.editor",
        "inqtrix.project.editor_ports",
        "product code still reaches application code directly",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.projections.editor",
        "inqtrix.project.editor_search",
        "product code still reaches application code directly",
    ),
    BoundaryException(
        "inqtrix.agents.skills_runtime",
        "inqtrix.core.constants",
        "product code still reaches application code directly",
    ),
    BoundaryException(
        "inqtrix.agents.skills_runtime",
        "inqtrix.services.skill_service",
        "product code still reaches application code directly",
    ),
    BoundaryException(
        "inqtrix.agents.source_policy",
        "inqtrix.execution_authority",
        "product code still reaches application code directly",
    ),
    BoundaryException(
        "inqtrix.evidence",
        "inqtrix.agents.evidence",
        "an engine still uses a helper that lives in product code",
    ),
    BoundaryException(
        "inqtrix.exceptions",
        "inqtrix.providers.base",
        "a base module still reaches an engine",
    ),
    BoundaryException(
        "inqtrix.knowledge.algorithm",
        "inqtrix.core.context",
        "an engine still reaches application code",
    ),
    BoundaryException(
        "inqtrix.knowledge.algorithm",
        "inqtrix.prompts",
        "an engine still reaches into another engine",
    ),
    BoundaryException(
        "inqtrix.knowledge.contextualize",
        "inqtrix.prompts",
        "an engine still reaches into another engine",
    ),
    BoundaryException(
        "inqtrix.knowledge.decompose",
        "inqtrix.prompts",
        "an engine still reaches into another engine",
    ),
    BoundaryException(
        "inqtrix.knowledge.gate",
        "inqtrix.prompts",
        "an engine still reaches into another engine",
    ),
    BoundaryException(
        "inqtrix.knowledge.source_cleanup",
        "inqtrix.storage.source_authority",
        "an engine still reaches infrastructure",
    ),
    BoundaryException(
        "inqtrix.observability.semconv",
        "inqtrix.harness.contracts.telemetry",
        "the base catalog of span names re-exports the names an operation call writes, which its contract owns",
    ),
    BoundaryException(
        "inqtrix.plugins.editor.operations",
        "inqtrix.project.editor_patch_ports",
        "a plugin's handler still reaches application code directly",
    ),
    BoundaryException(
        "inqtrix.plugins.editor.operations",
        "inqtrix.project.editor_ports",
        "a plugin's handler still reaches application code directly",
    ),
    BoundaryException(
        "inqtrix.plugins.editor.operations",
        "inqtrix.project.editor_search",
        "a plugin's handler still reaches application code directly",
    ),
    BoundaryException(
        "inqtrix.plugins.editor.operations",
        "inqtrix.services.editor_patch_service",
        "a plugin's handler still reaches application code directly",
    ),
    BoundaryException(
        "inqtrix.plugins.editor.operations",
        "inqtrix.services.editor_persistence_service",
        "a plugin's handler still reaches application code directly",
    ),
    BoundaryException(
        "inqtrix.plugins.knowledge.operations",
        "inqtrix.services.knowledge_service",
        "a plugin's handler still reaches application code directly",
    ),
    BoundaryException(
        "inqtrix.providers.anthropic",
        "inqtrix.state",
        "an engine still reaches into another engine",
    ),
    BoundaryException(
        "inqtrix.providers.azure",
        "inqtrix.state",
        "an engine still reaches into another engine",
    ),
    BoundaryException(
        "inqtrix.providers.bedrock",
        "inqtrix.state",
        "an engine still reaches into another engine",
    ),
    BoundaryException(
        "inqtrix.providers.rerankers",
        "inqtrix.prompts",
        "an engine still reaches into another engine",
    ),
    BoundaryException(
        "inqtrix.quote_limits",
        "inqtrix.knowledge.grounding",
        "a base module still reaches an engine",
    ),
    BoundaryException(
        "inqtrix.research.web_research",
        "inqtrix.agents.source_policy",
        "an engine still uses a helper that lives in product code",
    ),
    BoundaryException(
        "inqtrix.research.web_research",
        "inqtrix.core.context",
        "an engine still reaches application code",
    ),
    BoundaryException(
        "inqtrix.runs.indexing_memory",
        "inqtrix.indexing_failures",
        "infrastructure still reaches an engine",
    ),
    BoundaryException(
        "inqtrix.runs.indexing_memory",
        "inqtrix.knowledge.contextualize",
        "infrastructure still reaches an engine",
    ),
    BoundaryException(
        "inqtrix.runtime_logging",
        "inqtrix.scoring",
        "observability still reaches an engine",
    ),
    BoundaryException(
        "inqtrix.services.editor_assist_service",
        "inqtrix.server.editor_instructions",
        "run and editor types still live in the composition layer",
    ),
    BoundaryException(
        "inqtrix.services.editor_assist_service",
        "inqtrix.server.editor_suggestions",
        "run and editor types still live in the composition layer",
    ),
    BoundaryException(
        "inqtrix.services.editor_assist_service",
        "inqtrix.server.reference_documents",
        "run and editor types still live in the composition layer",
    ),
    BoundaryException(
        "inqtrix.settings",
        "inqtrix.report_profiles",
        "a base module still reaches an engine",
    ),
    BoundaryException(
        "inqtrix.storage.agent_control_postgres",
        "inqtrix.agents.artifact_lines",
        "infrastructure still uses a helper that lives in product code",
    ),
    BoundaryException(
        "inqtrix.storage.agent_control_postgres",
        "inqtrix.agents.context_archive",
        "infrastructure still uses a helper that lives in product code",
    ),
    BoundaryException(
        "inqtrix.agents.checkpointing",
        "langgraph.checkpoint.memory",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.checkpointing",
        "langgraph.checkpoint.postgres.aio",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.checkpointing",
        "langgraph.checkpoint.serde.event_hooks",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.checkpointing",
        "langgraph.checkpoint.serde.jsonplus",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.harness",
        "langchain.agents",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.harness",
        "langchain.agents.middleware",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.algorithm",
        "langchain.agents.structured_output",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.algorithm",
        "langgraph.errors",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.algorithm",
        "langgraph.types",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.chat_bridge",
        "langchain_core.exceptions",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.chat_bridge",
        "langchain_core.language_models.chat_models",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.chat_bridge",
        "langchain_core.messages",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.chat_bridge",
        "langchain_core.outputs",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.chat_bridge",
        "langchain_core.utils.function_calling",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.middleware",
        "langchain.agents.middleware",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.middleware",
        "langchain.agents.middleware.types",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.middleware",
        "langchain_core.messages",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.middleware",
        "langgraph.errors",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.middleware",
        "langgraph.types",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.compaction",
        "langchain.agents.middleware",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.compaction",
        "langchain.agents.middleware.types",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.compaction",
        "langchain_core.messages",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.compaction",
        "langchain_core.messages.utils",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.compaction",
        "langchain_core.utils.function_calling",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.compaction",
        "langgraph.types",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.model_recovery",
        "langchain.agents.middleware.types",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.model_recovery",
        "langchain.agents.structured_output",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.model_recovery",
        "langchain_core.messages",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.model_recovery",
        "langchain_core.messages.utils",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.model_recovery",
        "langgraph.types",
        "the framework stays behind the runtime adapter once it exists",
    ),
    BoundaryException(
        "inqtrix.agents.kernel.projections.common",
        "langchain_core.tools",
        "the framework stays behind the runtime adapter once it exists",
    ),
)
