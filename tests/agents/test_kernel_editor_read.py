"""The editor readers generated from their operations: what the kernel still checks before a read or a search.

A role run reads only a document its parent released, a run with a target document reads only that
target, and a search text has between 2 and 300 characters. A refusal of a role keeps its words; a
wrong target and a malformed search text keep theirs and carry the failure status every generated
tool gives a failure.
"""

from __future__ import annotations

from typing import Any

import pytest

from inqtrix.agents.kernel.deps import set_kernel_deps
from inqtrix.agents.work_profiles import resolve_work_profile
from tests._catalog import bound_kernel_tools, catalog
from tests.agents.test_kernel_editor_collaboration import HOST, _ModeDocuments, _tool_deps

pytest.importorskip("langchain")


def _invoke(name: str, arguments: dict[str, Any], call_id: str = "call_editor") -> Any:
    tool = next(tool for tool in bound_kernel_tools() if tool.name == name)
    return tool.invoke({"type": "tool_call", "name": name, "args": arguments, "id": call_id})


@pytest.fixture
def deps():
    deps = _tool_deps(catalog(host=HOST, editor_documents=_ModeDocuments()))
    yield deps
    set_kernel_deps(None)


def test_a_run_with_a_target_document_reads_and_searches_only_that_target(deps) -> None:
    deps.target_document_id = "ed_md"

    read = _invoke("read_editor_document", {"document_id": "ed_collab"})
    search = _invoke("search_editor_document", {"document_id": "ed_collab", "query": "Kennwert"}, "call_search")
    target = _invoke("read_editor_document", {"document_id": "ed_md"}, "call_target")

    wrong = (
        "Tool error (editor.wrong_target): this assignment targets the editor document ed_md — "
        "work only with this document, not with ed_collab."
    )
    assert (read.status, read.content) == ("error", wrong)
    assert (search.status, search.content) == ("error", wrong)
    assert target.status == "success" and target.content.startswith("[editor_read:ed_md@")
    assert deps.editor_read_receipts == {"ed_md": deps.editor_read_receipts["ed_md"]}


def test_a_search_text_outside_its_length_fails_with_its_old_words(deps) -> None:
    short = _invoke("search_editor_document", {"document_id": "ed_collab", "query": " a "}, "call_short")
    long = _invoke("search_editor_document", {"document_id": "ed_collab", "query": "x" * 301}, "call_long")

    assert (short.status, short.content) == (
        "error", "Tool error (editor.search_query_invalid): the search text needs at least 2 characters.",
    )
    assert (long.status, long.content) == (
        "error", "Tool error (editor.search_query_invalid): the search text is limited to 300 characters.",
    )
    assert not deps.editor_read_receipts


def test_a_role_run_reads_no_editor_document_outside_its_handover(deps) -> None:
    deps.work_profile = resolve_work_profile("review")

    read = _invoke("read_editor_document", {"document_id": "ed_collab"})

    assert read.content.startswith("Tool blocked: This source is not part of your handover.")
    assert read.status == "error"
    assert not deps.editor_read_receipts
