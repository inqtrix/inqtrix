"""The approval card names what a call reads: every target, uncut, a document under its title.

A call that reads a project document asked "may I read a document?" without saying which one.
The operation declares the arguments that name its targets (``Presentation.target_args``); the
kernel writes their values into the approval row, a document under the title the run's evidence
holds, a field as the model sent it, and the card lists them beside the request's text. Each
argument declares its kind, and a value is looked up only where that kind lives: an evidence id
under a document argument is no document.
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


def _target(kind: str, label: str) -> dict[str, str]:
    return {"kind": kind, "label": label}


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

    assert targets == [_target("document", "Betriebsanweisung Pilot")]


def test_a_document_the_run_holds_no_title_for_stays_as_sent():
    deps = _deps()
    presentation = PRESENTATIONS["read_project_document"]

    assert _gate_targets(presentation, {"document_id": "kd_elsewhere"}, deps) == [_target("document", "kd_elsewhere")]
    assert _gate_targets(presentation, {"document_id": "kd_untitled"}, deps) == [_target("document", "kd_untitled")]


def test_an_analysis_lists_its_documents_by_title_and_its_fields_as_sent():
    args = {
        "document_ids": ["kd_pilot", "kd_elsewhere"],
        "objective": "Sonderregeln des Pilotbetriebs herausziehen",
        "fields": ["Kosten", "Freigabe durch die Leitung"],
    }

    targets = _gate_targets(PRESENTATIONS["analyze_document"], args, _deps())

    assert targets == [
        _target("document", "Betriebsanweisung Pilot"),
        _target("document", "kd_elsewhere"),
        _target("field", "Kosten"),
        _target("field", "Freigabe durch die Leitung"),
    ]


def test_a_long_target_reaches_the_card_whole():
    """The card shows what the user consents to: a target is never clipped like a row's preview."""
    field = "Welche Sonderregel gilt für den Pilotbetrieb im Werk Nord, wenn die Leitung nicht erreichbar ist? " * 8

    assert _gate_targets(PRESENTATIONS["analyze_document"], {"document_ids": [], "fields": [field]}, _deps()) == [
        _target("field", field)
    ]
    assert len(field) > 600


def test_a_report_read_names_the_attached_report_by_its_title():
    targets = _gate_targets(PRESENTATIONS["read_research_report"], {"report_id": "run_report"}, _deps())

    assert targets == [_target("report", "Marktbericht Klimaanlagen")]


def test_a_value_is_looked_up_only_where_its_kind_lives():
    """An evidence id, a report or a skill under a document argument, or a document under a report
    argument, names no title of that kind: the card shows it as sent, never a title the server
    would not find under it."""
    deps = _deps()
    deps.offered_skills = {"sk_brief": "Kurzbrief"}
    read = PRESENTATIONS["read_project_document"]

    assert _gate_targets(read, {"document_id": "kref_1"}, deps) == [_target("document", "kref_1")]
    assert _gate_targets(read, {"document_id": "run_report"}, deps) == [_target("document", "run_report")]
    assert _gate_targets(read, {"document_id": "sk_brief"}, deps) == [_target("document", "sk_brief")]
    assert _gate_targets(PRESENTATIONS["read_research_report"], {"report_id": "kd_pilot"}, deps) == [
        _target("report", "kd_pilot")
    ]


def test_an_editor_proposal_names_the_document_by_the_title_its_read_found():
    deps = _deps()
    deps.editor_read_titles = {"ed_quarter": "Quartalsbericht"}
    propose = PRESENTATIONS["propose_editor_patch"]

    assert _gate_targets(propose, {"document_id": "ed_quarter", "edits": []}, deps) == [
        _target("editor_document", "Quartalsbericht")
    ]
    assert _gate_targets(propose, {"document_id": "ed_unread", "edits": []}, deps) == [
        _target("editor_document", "ed_unread")
    ]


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
    assert declared == {
        "analyze_document", "load_skill", "propose_editor_patch", "read_project_document", "read_research_report",
        "read_editor_document", "search_editor_document", "read_canvas", "write_canvas", "read_context",
    }

    tool_args = {tool.name: set(tool.args) for tool in kernel_tools(declared_catalog())}
    for name in declared:
        assert {arg for arg, _kind in PRESENTATIONS[name].target_args} <= tool_args[name], name
    assert dict(PRESENTATIONS["analyze_document"].target_args) == {
        "document_ids": "document", "fields": "field"
    }


def test_the_catalog_refuses_a_target_that_names_no_argument_of_its_tool():
    (manifest,) = [manifest for manifest in declared_catalog().plugins() if manifest.plugin_id == "knowledge"]
    spec = next(spec for spec in manifest.operations if spec.operation_id == "knowledge.document.read")
    wrong = replace(spec, presentation=replace(spec.presentation, target_args=(("document_id", "document"), ("document", "document"))))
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
            ({"document_id": "doc_long"}, [_target("document", "Langes Dokument")]),
            ({"document_id": "doc_other"}, [_target("document", "doc_other")]),
        ]
        decided = client.post(f"/v1/runs/{run_id}/approvals/{card['approval_id']}", json={"decision": "reject"})
        assert decided.status_code == 200, decided.text
        wait_status(client, run_id, {"completed"})


def test_a_skill_load_names_the_skill_by_the_label_the_run_offered_it_under():
    deps = _deps()
    deps.offered_skills = {"sk_brief": "Kurzbrief"}
    presentation = PRESENTATIONS["load_skill"]

    assert _gate_targets(presentation, {"skill_id": "sk_brief"}, deps) == [_target("skill", "Kurzbrief")]
    assert _gate_targets(presentation, {"skill_id": "sk_unlisted"}, deps) == [_target("skill", "sk_unlisted")]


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
    from inqtrix.agents.control_memory import MemoryAgentControlStore
    from inqtrix.harness.contracts.segments import CheckpointView

    algorithm._control = MemoryAgentControlStore()
    checkpoint = CheckpointView(values={"messages": ["the first segment"]})

    held = run_on_configured_loop(algorithm._restore(SimpleNamespace(), SimpleNamespace(), deps, checkpoint))

    assert held is None
    assert deps.offered_skills == {"sk_brief": "Kurzbrief"}


class _Documents:
    """The document store of a segment, by id and title."""

    def __init__(self, titles: dict[str, str]) -> None:
        self.titles = titles

    async def get(self, artifact_id: str, *, require_revision: int | None = None):
        from types import SimpleNamespace

        from inqtrix.harness.contracts.ports import ArtifactNotFound

        if artifact_id not in self.titles:
            raise ArtifactNotFound(artifact_id)
        return SimpleNamespace(title=self.titles[artifact_id])


def _titled_deps(**ports):
    """Deps whose card reads the titles the run does not hold through the ports of its segment."""
    from types import SimpleNamespace

    deps = _deps()
    deps.execution = SimpleNamespace(**ports)
    return deps


def _card(tool, args, deps):
    """The targets the approval card of one call of *tool* names, with the titles read when it is made."""
    from inqtrix.agents.kernel.algorithm import _target_titles
    from tests._process_loop import run_on_configured_loop

    titles = run_on_configured_loop(_target_titles(deps, [{"tool": tool, "args": args}], PRESENTATIONS))
    return _gate_targets(PRESENTATIONS[tool], args, deps, titles)


@pytest.mark.parametrize(("tool", "argument", "kind"), [
    ("read_editor_document", "document_id", "editor_document"),
    ("search_editor_document", "document_id", "editor_document"),
    ("read_canvas", "artifact_id", "canvas_document"),
    ("write_canvas", "artifact_id", "canvas_document"),
    ("read_context", "source_id", "context_source"),
])
def test_the_editor_readers_the_canvas_tools_and_the_source_read_name_their_target(tool, argument, kind):
    assert [(name, target.value) for name, target in PRESENTATIONS[tool].target_args] == [(argument, kind)]


def test_a_canvas_document_is_named_by_the_title_its_store_holds():
    deps = _titled_deps(artifacts=_Documents({"art_memo": "Marktmemo"}))

    assert _card("read_canvas", {"artifact_id": "art_memo"}, deps) == [_target("canvas_document", "Marktmemo")]


def test_a_new_canvas_document_is_named_by_the_title_its_call_gives_it():
    args = {"artifact_id": "art_new", "title": "Entwurf Q3", "content_markdown": "# Q3"}

    assert _card("write_canvas", args, _titled_deps(artifacts=_Documents({}))) == [_target("canvas_document", "Entwurf Q3")]


def test_a_read_of_the_runs_own_archive_names_no_document():
    from inqtrix.harness.contracts.sources import archive_prefix

    deps = _titled_deps(artifacts=_Documents({}))

    assert _card("read_canvas", {"artifact_id": f"{archive_prefix(deps.run_id)}_1"}, deps) == []


def test_a_conversation_source_is_named_by_the_title_its_catalogue_gives_it():
    class Sources:
        async def source_titles(self, context):
            return {"src_answer": "Frühere Antwort"}

    deps = _titled_deps()
    deps.source_service = Sources()

    assert _card("read_context", {"source_id": "src_answer"}, deps) == [_target("context_source", "Frühere Antwort")]


def test_an_editor_document_the_run_has_not_read_is_read_for_its_title():
    class Sources:
        def __init__(self) -> None:
            self.asked: list[str] = []

        async def editor_title(self, context, document_id):
            self.asked.append(document_id)
            return "Rahmenvertrag"

    deps = _titled_deps()
    deps.source_service = Sources()
    deps.editor_read_titles = {"ed_read": "Gelesener Bericht"}

    assert _card("read_editor_document", {"document_id": "ed_contract"}, deps) == [
        _target("editor_document", "Rahmenvertrag")
    ]
    assert _card("search_editor_document", {"document_id": "ed_read", "query": "Frist"}, deps) == [
        _target("editor_document", "Gelesener Bericht")
    ]
    # A title the run holds from its own read is not read again.
    assert deps.source_service.asked == ["ed_contract"]


def test_a_title_that_cannot_be_read_leaves_the_target_as_sent_and_a_lost_authority_ends_the_run():
    from inqtrix.harness.contracts.errors import AuthorizationRevoked

    class Failing:
        def __init__(self, error: Exception) -> None:
            self.error = error

        async def get(self, artifact_id: str, *, require_revision: int | None = None):
            raise self.error

    down = _titled_deps(artifacts=Failing(RuntimeError("store down")))
    assert _card("read_canvas", {"artifact_id": "art_memo"}, down) == [_target("canvas_document", "art_memo")]
    with pytest.raises(AuthorizationRevoked):
        _card("read_canvas", {"artifact_id": "art_memo"}, _titled_deps(artifacts=Failing(AuthorizationRevoked("gone"))))
