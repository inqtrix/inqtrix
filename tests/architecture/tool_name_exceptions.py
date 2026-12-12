"""Where a tool name or an operation id still stands as a literal: the old switches, which only shrink.

Until every switch over a tool name or an operation id moves into the manifests of the
operations, each file keeps the count it has here, per name. A file that gains a literal is
a new switch, which belongs in the manifest; a file that loses one shrinks its count here in
the same change, so the list never claims more than the code holds. A name in a module-level
constant counts at every place that reads the constant, and a name that takes the place of
another in the same file changes two counts.
"""

from __future__ import annotations

PYTHON_TOOL_NAME_LITERALS: dict[str, dict[str, int]] = {
    "agents/document_table.py": {"analyze_document": 1},
    "agents/kernel/algorithm.py": {
        "analyze_document": 1,
        "ask_user": 1,
        "delegate_batch": 2,
        "search_project_knowledge": 1,
        "web_instant": 1,
        "write_canvas": 1,
        "write_todos": 1,
    },
    "agents/kernel/compaction.py": {"ask_user": 1, "load_skill": 1, "read_canvas": 2},
    "agents/kernel/deps.py": {
        "read_canvas": 1,
        "read_context": 1,
        "search_context": 1,
        "search_project_knowledge": 1,
        "web_instant": 1,
    },
    "agents/kernel/model_recovery.py": {"read_canvas": 2},
    "agents/kernel/projections/children.py": {"run_web_research": 1, "search_project_knowledge": 1},
    "agents/kernel/projections/documents.py": {"analyze_document": 1},
    "agents/kernel/projections/editor.py": {"read_editor_document": 1, "search_editor_document": 1},
    "agents/kernel/projections/knowledge.py": {"search_project_knowledge": 1},
    "agents/kernel/projections/reports.py": {"read_research_report": 1},
    "agents/kernel/projections/web_research.py": {"web_instant": 1},
    "agents/kernel/tool_host.py": {
        "analyze_document": 1,
        "ask_user": 1,
        "cite_document_passages": 1,
        "delegate_batch": 1,
        "load_skill": 1,
        "propose_editor_patch": 1,
        "read_canvas": 1,
        "read_context": 1,
        "read_editor_document": 1,
        "read_evidence": 1,
        "read_project_document": 1,
        "read_research_report": 1,
        "run_web_research": 1,
        "search_context": 1,
        "search_editor_document": 1,
        "search_project_knowledge": 1,
        "web_instant": 1,
        "write_canvas": 1,
    },
    "agents/kernel/transcript.py": {
        "analyze_document": 1,
        "cite_document_passages": 1,
        "delegate_batch": 1,
        "load_skill": 1,
        "propose_editor_patch": 1,
        "read_editor_document": 1,
        "read_project_document": 1,
        "search_editor_document": 1,
        "search_project_knowledge": 1,
    },
    "agents/work_profiles.py": {
        "read_canvas": 1,
        "read_context": 1,
        "read_editor_document": 1,
        "read_evidence": 1,
        "read_project_document": 1,
        "search_editor_document": 1,
    },
    "agents/limit_contract.py": {"delegate_batch": 1},
    "agents/source_policy.py": {
        "analyze_document": 1,
        "cite_document_passages": 2,
        "delegate_batch": 3,
        "read_project_document": 1,
        "run_web_research": 1,
        "search_project_knowledge": 1,
        "web_instant": 1,
    },
    "agents/tier_policy.py": {"analyze_document": 1, "ask_user": 1, "delegate_batch": 1, "run_web_research": 1},
    "content/skills.py": {
        # The closed vocabulary is a hand list until the skill catalog reads it from the manifests.
        "delegate_batch": 1,
        "propose_editor_patch": 1,
        "read_context": 1,
        "read_editor_document": 1,
        "read_project_document": 1,
        "run_web_research": 1,
        "search_context": 1,
        "search_editor_document": 1,
        "search_project_knowledge": 1,
        "web_instant": 1,
        "write_canvas": 1,
    },
    "harness/contracts/ports.py": {"web_instant": 1},
    "storage/migrations/versions/0030_agent_control.py": {"web_instant": 1},
}
"""Per file under ``src/inqtrix``, outside the plugins: string constants that are a tool name, and reads of a constant that holds one."""

WEB_TOOL_NAME_LITERALS: dict[str, dict[str, int]] = {
    "features/agent/demo.ts": {
        "analyze_document": 2,
        "ask_user": 1,
        "delegate_batch": 6,
        "load_skill": 1,
        "propose_editor_patch": 2,
        "read_evidence": 1,
        "read_project_document": 1,
        "run_web_research": 3,
        "search_project_knowledge": 2,
        "web_instant": 3,
        "write_canvas": 3,
    },
    "features/agent/demoOperationDescriptors.ts": {
        "analyze_document": 1,
        "ask_user": 1,
        "cite_document_passages": 1,
        "delegate_batch": 1,
        "load_skill": 1,
        "propose_editor_patch": 1,
        "read_canvas": 1,
        "read_context": 1,
        "read_editor_document": 1,
        "read_evidence": 1,
        "read_project_document": 1,
        "read_research_report": 1,
        "run_web_research": 1,
        "search_context": 1,
        "search_editor_document": 1,
        "search_project_knowledge": 1,
        "web_instant": 1,
        "write_canvas": 1,
    },
    "features/agent/demoSessions.ts": {"search_project_knowledge": 1},
    "features/agent/followTarget.ts": {"write_canvas": 1},
    "features/agent/model.ts": {"write_canvas": 1},
    "features/agent/retiredMissionRun.fixture.ts": {"web_instant": 4},
    "features/agent/runPresentation.ts": {"write_todos": 1},
    "features/agent/types.ts": {"propose_editor_patch": 1},
    "features/researchRuns/types.ts": {"read_research_report": 1},
    "features/skills/demoSkills.ts": {"search_project_knowledge": 1, "write_canvas": 1},
}
"""Per file under ``apps/research-desk/src``, outside the tests: quoted tool names, a name quoted in a comment too."""

PYTHON_OPERATION_ID_LITERALS: dict[str, dict[str, int]] = {
    "agents/kernel/algorithm.py": {"knowledge.collections.list": 2},
    "agents/kernel/middleware.py": {"knowledge.search": 2},
    "agents/kernel/segment_host.py": {
        "knowledge.collections.list": 1,
        "knowledge.document.cite": 1,
        "knowledge.document.read": 1,
    },
    "agents/kernel/tool_host.py": {
        "agent.delegate": 3,
        "canvas.read": 3,
        "canvas.write": 2,
        "context.read": 3,
        "context.search": 2,
        "documents.analyze": 3,
        "editor.document.read": 3,
        "editor.document.search": 3,
        "editor.patch.propose": 4,
        "evidence.read": 3,
        "interaction.ask_user": 3,
        "knowledge.document.cite": 3,
        "knowledge.document.read": 3,
        "knowledge.search": 2,
        "research.report.read": 3,
        "skills.load": 1,
        "web.research": 3,
        "web.search.instant": 2,
    },
    "agents/telemetry.py": {"web.search.instant": 1},
    "server/routers/capabilities.py": {"knowledge.search": 1, "web.search.instant": 1},
}
"""Per file under ``src/inqtrix``, outside the plugins: string constants that are an operation id, and reads of a constant that holds one."""

TEXT_TOOL_NAMES: dict[str, dict[str, int]] = {
    # The pointer to a section of the run archive, which compaction and the archive write
    # themselves: it names the canvas reader by hand.
    "agents/context_archive.py": {"read_canvas": 2},
    "agents/kernel/compaction.py": {"read_canvas": 3},
}
"""Per file under ``src/inqtrix``, outside the plugins: texts the model reads that name a generated tool by hand."""
