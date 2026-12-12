"""The approval card names what a call reads: every target, uncut, a document under its title.

A call that reads a project document asked "may I read a document?" without saying which one.
The operation declares the arguments that name its targets (``Presentation.target_args``); the
kernel writes their values into the approval row, a document under the title the run's evidence
holds, a field as the model sent it, and the card lists them beside the request's text.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("langchain")

from inqtrix.agents.kernel.algorithm import _gate_targets  # noqa: E402
from inqtrix.agents.kernel.deps import KernelDeps  # noqa: E402
from inqtrix.harness import tool_presentations
from inqtrix.harness.registry import _manifest_errors  # noqa: E402
from inqtrix.providers.base import ChatTurn, ToolCallRequest  # noqa: E402
from tests._catalog import declared_catalog, kernel_tools  # noqa: E402

PRESENTATIONS = tool_presentations(declared_catalog())


def _deps() -> KernelDeps:
    deps = KernelDeps(
        run_id="run_targets", control=None, platform=None, llm=None,
        model=None, reasoning_effort=None, timeout=1.0,
    )
    deps.evidence_refs = {
        "kref_1": {"document_id": "kd_pilot", "title": "Betriebsanweisung Pilot", "label": "K1"},
        "kref_2": {"document_id": "kd_untitled", "title": "", "label": "K2"},
    }
    deps.attached_report_titles = {"run_report": "Marktbericht Klimaanlagen"}
    return deps


def test_a_document_read_names_its_document_by_the_title_the_run_holds():
    targets = _gate_targets(PRESENTATIONS["read_project_document"], {"document_id": "kd_pilot", "offset": 4}, _deps())

    assert targets == ["Betriebsanweisung Pilot"]


def test_a_document_the_run_holds_no_title_for_stays_as_sent():
    deps = _deps()
    presentation = PRESENTATIONS["read_project_document"]

    assert _gate_targets(presentation, {"document_id": "kd_elsewhere"}, deps) == ["kd_elsewhere"]
    assert _gate_targets(presentation, {"document_id": "kd_untitled"}, deps) == ["kd_untitled"]


def test_an_analysis_lists_its_documents_by_title_and_its_fields_as_sent():
    args = {
        "document_ids": ["kd_pilot", "kd_elsewhere"],
        "objective": "Sonderregeln des Pilotbetriebs herausziehen",
        "fields": ["Kosten", "Freigabe durch die Leitung"],
    }

    targets = _gate_targets(PRESENTATIONS["analyze_document"], args, _deps())

    assert targets == ["Betriebsanweisung Pilot", "kd_elsewhere", "Kosten", "Freigabe durch die Leitung"]


def test_a_long_target_reaches_the_card_whole():
    """The card shows what the user consents to: a target is never clipped like a row's preview."""
    field = "Welche Sonderregel gilt für den Pilotbetrieb im Werk Nord, wenn die Leitung nicht erreichbar ist? " * 8

    assert _gate_targets(PRESENTATIONS["analyze_document"], {"document_ids": [], "fields": [field]}, _deps()) == [field]
    assert len(field) > 600


def test_a_report_read_names_the_attached_report_by_its_title():
    targets = _gate_targets(PRESENTATIONS["read_research_report"], {"report_id": "run_report"}, _deps())

    assert targets == ["Marktbericht Klimaanlagen"]


def test_a_call_without_declared_targets_names_none():
    deps = _deps()

    assert _gate_targets(PRESENTATIONS["web_instant"], {"query": "kd_pilot"}, deps) == []
    assert _gate_targets(None, {"document_id": "kd_pilot"}, deps) == []


@pytest.mark.parametrize("value", ["", "   ", None, 7, ["", None, 3]], ids=["empty", "blank", "none", "number", "list"])
def test_a_value_that_names_nothing_is_no_target(value):
    assert _gate_targets(PRESENTATIONS["analyze_document"], {"document_ids": value, "fields": value}, _deps()) == []


def test_the_targets_of_every_tool_are_arguments_of_that_tool():
    """A target that names no argument would leave the card silent: the catalog refuses it."""
    declared = {name for name, presentation in PRESENTATIONS.items() if presentation.target_args}
    assert declared == {"analyze_document", "load_skill", "read_project_document", "read_research_report"}

    tool_args = {tool.name: set(tool.args) for tool in kernel_tools(declared_catalog())}
    for name in declared:
        assert set(PRESENTATIONS[name].target_args) <= tool_args[name], name
    assert set(PRESENTATIONS["analyze_document"].target_args) == {"document_ids", "fields"}


def test_the_catalog_refuses_a_target_that_names_no_argument_of_its_tool():
    (manifest,) = [manifest for manifest in declared_catalog().plugins() if manifest.plugin_id == "knowledge"]
    spec = next(spec for spec in manifest.operations if spec.operation_id == "knowledge.document.read")
    wrong = replace(spec, presentation=replace(spec.presentation, target_args=("document_id", "document")))
    broken = replace(manifest, operations=tuple(wrong if item is spec else item for item in manifest.operations))

    assert _manifest_errors(manifest) == []
    assert _manifest_errors(broken) == [
        "operation 'knowledge.document.read': the targets ['document'] are no arguments of its tool"
    ]


def test_the_strict_card_names_the_document_a_read_opens_by_its_title(monkeypatch):
    """Live through the run: the search brings the document in, and the read's card names it by its title."""
    from tests.agents.test_kernel_read_tools_policy import (
        RecordingSearch,
        ScriptedToolLLM,
        _install_degraded_knowledge_search,
        _pending_tool_approval,
        _submit,
        _text_turn,
        _tool_turn,
        make_client,
        wait_status,
    )

    read = ChatTurn(
        text="",
        tool_calls=(
            ToolCallRequest(id="call_read", name="read_project_document", arguments={"document_id": "doc_long"}),
            ToolCallRequest(id="call_read_other", name="read_project_document", arguments={"document_id": "doc_other"}),
        ),
        finish_reason="tool_calls",
        model="high-model",
        prompt_tokens=10,
        completion_tokens=5,
        raw=None,
    )
    llm = ScriptedToolLLM(
        [
            _tool_turn("call_search", "search_project_knowledge", {"query": "interne Belege", "collection_ids": ["col_1"]}),
            read,
            _text_turn("Ohne die Lesung beantwortet."),
        ]
    )
    _install_degraded_knowledge_search(monkeypatch)
    client = make_client(llm, RecordingSearch())
    with client:
        run_id = _submit(client, autonomy="strict")
        wait_status(client, run_id, {"waiting_for_approval"})
        search = _pending_tool_approval(client, run_id)
        assert "targets" not in search["payload"]["actions"][0]
        decided = client.post(f"/v1/runs/{run_id}/approvals/{search['approval_id']}", json={"decision": "approve"})
        assert decided.status_code == 200, decided.text

        wait_status(client, run_id, {"waiting_for_approval"})
        card = _pending_tool_approval(client, run_id)
        assert [(action["args"], action["targets"]) for action in card["payload"]["actions"]] == [
            ({"document_id": "doc_long"}, ["Langes Dokument"]),
            ({"document_id": "doc_other"}, ["doc_other"]),
        ]
        decided = client.post(f"/v1/runs/{run_id}/approvals/{card['approval_id']}", json={"decision": "reject"})
        assert decided.status_code == 200, decided.text
        wait_status(client, run_id, {"completed"})


def test_a_skill_load_names_the_skill_by_the_label_the_run_offered_it_under():
    deps = _deps()
    deps.offered_skills = {"sk_brief": "Kurzbrief"}
    presentation = PRESENTATIONS["load_skill"]

    assert _gate_targets(presentation, {"skill_id": "sk_brief"}, deps) == ["Kurzbrief"]
    assert _gate_targets(presentation, {"skill_id": "sk_unlisted"}, deps) == ["sk_unlisted"]


def test_the_skill_catalog_remembers_the_label_of_every_skill_it_offers():
    from inqtrix.agents.kernel.algorithm import KernelAgentAlgorithm
    from inqtrix.auth.permissions import AccessMode, ResourceAccess
    from inqtrix.settings import AgentPlatformSettings
    from tests._catalog import declared_tool_names
    from tests._process_loop import run_on_configured_loop
    from tests.agents.test_continued_segment_reads import _deps as reader_deps
    from tests.agents.test_skills_runtime import _record

    class Visible:
        async def list_visible(self, *, tenant_id, visible_to):
            del tenant_id, visible_to
            return [(_record(id="sk_brief", label="Kurzbrief"), ResourceAccess(AccessMode.UNSCOPED))]

    algorithm = KernelAgentAlgorithm.__new__(KernelAgentAlgorithm)
    algorithm._platform = AgentPlatformSettings()
    deps = reader_deps(narrowed=False, skill_service=Visible(), tool_names=declared_tool_names())

    catalog = run_on_configured_loop(algorithm._skills_context(deps))

    assert "(sk_brief)" in catalog
    assert deps.offered_skills == {"sk_brief": "Kurzbrief"}


def test_a_resumed_segment_remembers_the_skills_it_may_offer():
    """A resumed segment builds no catalog, yet its approval card still names a skill load by its label."""
    from types import SimpleNamespace

    from inqtrix.agents.kernel.algorithm import KernelAgentAlgorithm
    from inqtrix.auth.permissions import AccessMode, ResourceAccess
    from inqtrix.settings import AgentPlatformSettings
    from tests._catalog import declared_tool_names
    from tests._process_loop import run_on_configured_loop
    from tests.agents.test_continued_segment_reads import _deps as reader_deps
    from tests.agents.test_skills_runtime import _record

    class Visible:
        async def list_visible(self, *, tenant_id, visible_to):
            del tenant_id, visible_to
            return [(_record(id="sk_brief", label="Kurzbrief"), ResourceAccess(AccessMode.UNSCOPED))]

    algorithm = KernelAgentAlgorithm.__new__(KernelAgentAlgorithm)
    algorithm._platform = AgentPlatformSettings()
    deps = reader_deps(narrowed=False, skill_service=Visible(), tool_names=declared_tool_names())
    checkpoint = SimpleNamespace(values={"messages": ["the first segment"]}, tasks=())

    reentry = run_on_configured_loop(algorithm._graph_input(SimpleNamespace(), "run_shared", checkpoint, deps))

    assert reentry is None
    assert deps.offered_skills == {"sk_brief": "Kurzbrief"}
