"""The manifests declare what the kernel does today: the same operations, gates and sources.

Until the gates and the source counters read the catalog, the kernel's own tables
decide. A manifest that freed a call the kernel gates, or counted a source the kernel
does not, would change the behavior on the day those tables move into the catalog.
"""

from __future__ import annotations

import json

import pytest
from pydantic import BaseModel

from inqtrix.agents.kernel.deps import SOURCE_RECEIPT_TOOLS
from inqtrix.agents.kernel.transcript import MATERIAL_TOOLS
from inqtrix.agents.source_policy import (
    KNOWLEDGE_TOOL_NAMES,
    UNCOUNTED_SOURCE_TOOLS,
    WEB_TOOL_NAMES,
)
from inqtrix.content.skills import SKILL_ALLOWED_TOOLS
from inqtrix.harness import PluginRegistry
from inqtrix.harness.contracts.evidence import SourceKind
from inqtrix.harness.contracts.operations import HandlerContext, InvocationStatus, TrustedArtifact
from inqtrix.plugins import PluginPorts, bootstrap

SERVICES = {
    "segment_host": object(),
    "context_sources": object(),
    "knowledge": object(),
    "search": object(),
    "editor_documents": object(),
    "editor_patches": object(),
}
# The kernel tool that reaches each operation today; the collection list has none.
TOOL_OF = {
    "context.read": "read_context",
    "context.search": "search_context",
    "knowledge.collections.list": None,
    "knowledge.search": "search_project_knowledge",
    "knowledge.document.read": "read_project_document",
    "knowledge.document.cite": "cite_document_passages",
    "web.search.instant": "web_instant",
    "editor.document.read": "read_editor_document",
    "editor.document.search": "search_editor_document",
    "editor.patch.propose": "propose_editor_patch",
}
# The operations whose handler lives in their plugin or in the harness: they wrap no capability of
# the catalog.
OWN_HANDLER_TOOL_OF = {
    "canvas.write": "write_canvas",
    "canvas.read": "read_canvas",
    "research.report.read": "read_research_report",
    "web.research": "run_web_research",
    "agent.delegate": "delegate_batch",
    "evidence.read": "read_evidence",
    "interaction.ask_user": "ask_user",
}


@pytest.fixture(scope="module")
def operations():
    registry = PluginRegistry()
    bootstrap(registry, PluginPorts(**SERVICES))
    return {spec.operation_id: spec for spec in registry.operations()}


def test_the_manifests_declare_every_operation_once(operations):
    assert set(operations) == set(TOOL_OF) | set(OWN_HANDLER_TOOL_OF)
    assert all(operations[operation_id].version == 1 for operation_id in TOOL_OF)


def test_the_declared_sources_match_the_kernel_source_lists(operations):
    for operation_id, tool in {**TOOL_OF, **OWN_HANDLER_TOOL_OF}.items():
        spec = operations[operation_id]
        assert (spec.source_kind is SourceKind.KNOWLEDGE) == (tool in KNOWLEDGE_TOOL_NAMES), operation_id
        assert (spec.source_kind is SourceKind.WEB) == (tool in WEB_TOOL_NAMES), operation_id
        if spec.source_kind is not None:
            assert spec.counts_source_use == (tool not in UNCOUNTED_SOURCE_TOOLS), operation_id


def test_manifest_matches_legacy_name_lists(operations):
    """The generated tools declare what the kernel's name lists say of them, while those lists decide.

    A skill may restrict exactly the tools of its vocabulary, a message carries material
    exactly where the transcript takes it, and a source receipt exactly where a resumed
    segment reads one.
    """
    tools = {spec.model_tool.name: spec.model_tool for spec in operations.values() if spec.model_tool is not None}

    assert sorted(tools) == [
        "ask_user", "cite_document_passages", "delegate_batch", "propose_editor_patch", "read_canvas", "read_context",
        "read_editor_document",
        "read_evidence", "read_project_document", "read_research_report", "run_web_research", "search_context",
        "search_editor_document",
        "search_project_knowledge",
        "web_instant", "write_canvas",
    ]
    for name, tool in tools.items():
        assert tool.skill_restrictable == (name in SKILL_ALLOWED_TOOLS), name
        assert (TrustedArtifact.MATERIAL_DEPENDENCIES in tool.trusted_artifacts) == (name in MATERIAL_TOOLS), name
        assert (TrustedArtifact.SOURCE_RECEIPT in tool.trusted_artifacts) == (name in SOURCE_RECEIPT_TOOLS), name


def test_no_model_tool_takes_a_set_as_an_argument(operations):
    """The digest that names a call reads the arguments in their JSON form, and a set has no
    order there that holds across processes; a call would get another name on its next attempt."""
    for spec in operations.values():
        if spec.model_tool is None:
            continue
        for model in {spec.model_tool.args_model or spec.input_model, spec.input_model}:
            assert '"uniqueItems": true' not in json.dumps(model.model_json_schema()), (spec.operation_id, model.__name__)


class _Probe(BaseModel):
    text: str = ""


@pytest.mark.asyncio
@pytest.mark.parametrize("plugin", ["context", "knowledge", "editor", "web_research"])
async def test_a_plugins_operation_runs_its_handler_with_the_call_context(plugin):
    import importlib

    as_operation = importlib.import_module(f"inqtrix.plugins.{plugin}.operations").as_operation
    seen = []

    async def handler(payload, context):
        seen.append((payload, context))
        return _Probe(text="answer")

    context, payload = object(), _Probe(text="question")

    result = await as_operation(handler)(payload, HandlerContext(ctx=context, invocation=object(), progress=object()))

    assert seen == [(payload, context)]
    assert result.status is InvocationStatus.COMPLETED
    assert result.output == _Probe(text="answer")
    # The tool that calls the operation still renders the output for the model.
    assert result.model_text == ""
