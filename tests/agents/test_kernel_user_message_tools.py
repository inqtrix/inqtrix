"""The kernel's first message names its tools as the catalog declares them, and says the same as before.

The prose names a generated tool by its operation (``{tool:canvas.read}``), as the system prompt
does; each server-authored piece is rendered from the catalog, while what the user wrote stays as
written, braces included. The messages of every branch that names a tool are the same, byte for
byte, as when the names were written by hand, and no sentence of the module names a generated tool
by hand, also in a branch no case reaches.
"""

from __future__ import annotations

import ast
import datetime
import json
import re
from pathlib import Path

import pytest

from inqtrix.agents import prompts
from inqtrix.agents.prompts import build_canvas_context_section, build_kernel_user_message
from inqtrix.harness.contracts.results import CanvasComment, CanvasContext
from inqtrix.prompt_language import AnswerLanguage
from tests._catalog import declared_tool_names
from tests._process_loop import run_on_configured_loop
from tests.agents._agent_helpers import awaited

FROZEN = Path(__file__).resolve().parents[1] / "fixtures" / "kernel_user_messages.json"
LANG = AnswerLanguage("de", "detected")
CATALOG = ({"collection_id": "kc_1", "name": "Verträge", "document_count": 3},)
REPORTS = ({"run_id": "run_report_1", "title": "Marktbericht", "question": "Wie steht der Markt?"},)
PLACEHOLDER = re.compile(r"\{tool:[a-z0-9_.]+\}")


def _cases(tool_names) -> dict[str, dict]:
    canvas = build_canvas_context_section(CanvasContext(artifact_id="art_1", revision=2), tool_names=tool_names)
    return {
        "deep": dict(depth="deep", tier="tief", prior_evidence_count=2, collection_catalog=CATALOG),
        "schnell": dict(tier="schnell"),
        "schnell_released": dict(tier="schnell", collection_catalog=CATALOG, knowledge_scope_picked=True),
        "gruendlich": dict(tier="gruendlich"),
        "gruendlich_skill_canvas": dict(tier="gruendlich", skill_form="canvas"),
        "canvas_context": dict(canvas_context_section=canvas),
        "editor_target": dict(target_document_id="ed_1"),
        "reports_and_sources": dict(attached_reports=REPORTS, context_sources_available=True),
    }


def _messages(tool_names, question: str = "Was gilt?") -> dict[str, str]:
    return {
        name: build_kernel_user_message(question, tool_names=tool_names, answer_language=LANG, **options)
        for name, options in _cases(tool_names).items()
    }


@pytest.fixture(autouse=True)
def _fixed_day(monkeypatch):
    monkeypatch.setattr(prompts, "today", lambda time_zone="": datetime.date(2026, 12, 3))


def test_every_branch_says_what_it_said_when_the_names_were_written_by_hand():
    """A change here is a change of what the model reads, and such a change needs its own measurement."""
    assert _messages(declared_tool_names()) == json.loads(FROZEN.read_text(encoding="utf-8"))


def test_no_generated_tool_is_named_by_hand():
    names = declared_tool_names()
    renamed = {operation: f"{tool}_renamed" for operation, tool in names.items()}

    messages = _messages(renamed)

    written = sorted({
        tool for text in messages.values() for tool in names.values() if re.search(rf"\b{tool}\b", text)
    })
    assert written == []
    assert any("read_canvas_renamed" in text for text in messages.values())


def test_what_the_user_wrote_stays_as_written_braces_included():
    question = "Was bedeutet {tool:web.search.instant} und {tool:no.such.operation}?"

    message = build_kernel_user_message(question, tool_names=declared_tool_names(), answer_language=LANG)

    assert message.endswith(f"Assignment:\n{question}")


def test_what_was_stored_stays_as_written_in_every_section_braces_included():
    """Titles, names and comments are stored text: a placeholder in them is never rendered, an unknown one never fails."""
    names = declared_tool_names()
    written = "{tool:web.search.instant} und {tool:no.such.operation}"
    comment = CanvasComment(artifact_id="art_1", revision=2, quote="Absatz", comment=f"Kommentar {written}")
    canvas = build_canvas_context_section(
        CanvasContext(artifact_id="art_1", revision=2, comments=(comment,)), tool_names=names
    )

    message = build_kernel_user_message(
        "Was gilt?",
        tool_names=names,
        answer_language=LANG,
        artifact_registry=({"artifact_id": "art_1", "revision": 2, "updated_by": "user", "title": f"Titel {written}"},),
        attached_reports=({"report_id": "run_report_1", "title": f"Bericht {written}", "question": "Wie steht der Markt?"},),
        collection_catalog=({"collection_id": "kc_1", "name": f"Sammlung {written}", "document_count": 3},),
        canvas_context_section=canvas,
    )

    for text in (f"Titel {written}", f"Bericht {written}", f"Sammlung {written}", f"Kommentar {written}"):
        assert text in message, text


def test_no_sentence_of_the_module_names_a_generated_tool_by_hand():
    """Also the branches no case above reaches. A bare string statement (a docstring) and a comment never reach the model."""
    tree = ast.parse(Path(prompts.__file__).read_bytes())
    docstrings = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    texts = [
        PLACEHOLDER.sub("", node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings
    ]

    # An operation id such as interaction.ask_user is no tool name.
    written = sorted({
        tool for text in texts for tool in declared_tool_names().values() if re.search(rf"(?<![.\w]){tool}\b", text)
    })

    assert written == []


def test_the_quick_tier_asks_to_search_the_collections_only_where_the_user_released_them():
    """In the quick tier an attached collection went unread: the line let the model use project
    knowledge only when the assignment named collections. A boundary nobody picked, an empty one
    and an unreadable catalog keep that line."""
    names = declared_tool_names()
    released = "search the collections the user released for this run"

    def message(**options):
        return build_kernel_user_message("Was gilt?", tool_names=names, answer_language=LANG, tier="schnell", **options)

    assert released in message(collection_catalog=CATALOG, knowledge_scope_picked=True)
    for options in (
        dict(collection_catalog=CATALOG),
        dict(collection_catalog=(), knowledge_scope_picked=True),
        dict(knowledge_scope_picked=True),
    ):
        text = message(**options)
        assert released not in text, options
        assert "use project knowledge only when the assignment explicitly references collections" in text, options


@pytest.mark.parametrize("picked", [True, False])
def test_the_kernel_hands_the_users_pick_to_the_quick_tier_line(picked):
    """The first message reads the pick from the segment; dropped on its way there, the quick tier
    would tell the model to leave the collections the user released alone."""
    from types import SimpleNamespace

    from inqtrix.agents.kernel.algorithm import KernelAgentAlgorithm
    from tests._catalog import declared_catalog

    algorithm = KernelAgentAlgorithm.__new__(KernelAgentAlgorithm)
    algorithm._tool_catalog = declared_catalog()
    algorithm._hydrate_session_context = lambda request, deps: awaited(None)
    algorithm._hydrate_collection_catalog = lambda deps: awaited(None)
    algorithm._skills_context = lambda deps: awaited("")
    request = SimpleNamespace(
        response_form="", tool_directives=(), canvas_context=None, document_id="",
        report_requirement="", attached_reports=(),
    )
    deps = SimpleNamespace(
        question="Was gilt?", answer_language=LANG, session_history="", artifact_registry=(),
        last_response_form="", prior_evidence_count=0, memory_briefing="", autonomy="", depth="",
        tier="schnell", collection_catalog=CATALOG, knowledge_scope_explicit=picked,
        context_sources_available=False, skills=[], attached_skills=(), time_zone="",
    )

    message = run_on_configured_loop(algorithm._user_message(request, deps))

    assert ("search the collections the user released for this run" in message) is picked
