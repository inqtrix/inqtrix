"""``propose_editor_patch`` generated from ``editor.patch.propose``: the read before, and the material it keeps.

The kernel checks before the call that the run read the document and works on its target, and
hands the operation the revision it read. Every answer that reached the document, a refusal and
a failure included, keeps the document as a dependency of the transcript: the anchors of the
call quote it.
"""

from __future__ import annotations

from typing import Any

import pytest

from inqtrix.agents.context_sources import MATERIAL_DEPENDENCIES
from inqtrix.agents.kernel.deps import set_kernel_deps
from tests._catalog import answering, bound_kernel_tools
from tests.agents.test_kernel_editor_collaboration import HOST, _EDITS, _editor_doubles, _tool_deps

pytest.importorskip("langchain")

_MATERIAL = {"editor_documents": [{"document_id": "ed_md", "comment_ids": []}]}


def _invoke(name: str, arguments: dict[str, Any], call_id: str) -> Any:
    tool = next(tool for tool in bound_kernel_tools() if tool.name == name)
    return tool.invoke({"type": "tool_call", "name": name, "args": arguments, "id": call_id})


@pytest.fixture
def proposals():
    calls: list[dict[str, Any]] = []
    deps = _tool_deps(answering(_editor_doubles(HOST, calls), host=HOST))
    yield calls, deps
    set_kernel_deps(None)


def test_a_proposal_before_any_read_fails_and_keeps_the_document_it_quotes(proposals) -> None:
    calls, _deps = proposals

    unread = _invoke("propose_editor_patch", {"document_id": "ed_md", "edits": _EDITS}, "call_unread")

    assert unread.status == "error"
    assert unread.content == (
        "Tool error (editor.read_required): read the document ed_md first with read_editor_document or "
        "search_editor_document — read first, then propose."
    )
    assert unread.artifact[MATERIAL_DEPENDENCIES] == _MATERIAL
    assert calls == []


def test_a_proposal_to_another_document_than_the_target_fails_and_keeps_it(proposals) -> None:
    calls, deps = proposals
    deps.target_document_id = "ed_collab"

    wrong = _invoke("propose_editor_patch", {"document_id": "ed_md", "edits": _EDITS}, "call_wrong")

    assert wrong.status == "error"
    assert wrong.content.startswith("Tool error (editor.wrong_target): this assignment targets the editor document ed_collab")
    assert wrong.artifact[MATERIAL_DEPENDENCIES] == _MATERIAL
    assert calls == []


def test_a_proposal_after_the_read_carries_the_revision_read_and_keeps_the_document(proposals) -> None:
    calls, _deps = proposals
    _invoke("read_editor_document", {"document_id": "ed_md"}, "call_read")

    proposed = _invoke(
        "propose_editor_patch", {"document_id": "ed_md", "edits": _EDITS, "summary": "Ein Satz."}, "call_propose"
    )

    assert proposed.status == "success"
    assert proposed.content == (
        "Patch pch_counted with 1 changes proposed (document ed_md, status pending). The user reviews it in the editor."
    )
    assert proposed.artifact[MATERIAL_DEPENDENCIES] == _MATERIAL
    assert [(call["document_id"], call["expected_revision"], call["summary"]) for call in calls] == [
        ("ed_md", 3, "Ein Satz."),
    ]
