"""The raster of gate decisions: every tool the kernel offers, in every autonomy mode, over a fixed matrix.

One cell is one question to the table the approval middleware receives: does this call wait for
an approval, given its arguments, the other calls of its turn and what the segment knows? The
cells of a tool stand in a fixed order, so the decisions of a mode are one string of ``0`` and
``1`` per tool. ``tests/fixtures/gate_decisions.json`` pins the expected decisions. Only calls
that can run in the current turn can ask for approval.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

from langchain_core.messages import AIMessage

from inqtrix.agents.kernel.deps import KernelDeps

MODES = ("strict", "balanced", "autonomous")
SEARCH_TOOL = "search_project_knowledge"
ARGS: dict[str, dict[str, Any]] = {
    "plain": {"query": "x"},
    "scoped": {"query": "x", "collection_ids": ["col_1"]},
    "scope-without-a-collection": {"query": "x", "collection_ids": []},
    "knowledge-batch": {"assignments": [{"objective": "o", "mode": "knowledge"}]},
    "research-batch": {"assignments": [{"objective": "o", "mode": "research"}]},
    "collaboration-document": {"document_id": "ed_collaboration"},
    "markdown-document": {"document_id": "ed_markdown"},
    "document-id-that-is-no-text": {"document_id": 7},
}
# The calls that stand next to the probed call in its turn.
TURNS: dict[str, tuple[str, ...]] = {
    "alone": (),
    "next-to-a-question": ("ask_user",),
    "next-to-a-child-call": ("run_web_research",),
    "next-to-a-question-and-a-child-call": ("ask_user", "run_web_research"),
}
READ_MODES = {"ed_collaboration": "collaboration", "ed_markdown": "markdown"}

Cell = tuple[str, dict[str, Any], tuple[str, ...], frozenset[str], bool]


def cells(tool: str) -> Iterator[Cell]:
    """The cells of *tool* in their fixed order: arguments, turn, grants, picked boundary."""
    grant_sets = (frozenset(), frozenset({tool}), frozenset({SEARCH_TOOL}), frozenset({tool, SEARCH_TOOL}))
    for (args_name, args), (turn_name, others), grants, picked in itertools.product(
        ARGS.items(), TURNS.items(), grant_sets, (False, True)
    ):
        label = f"{args_name}/{turn_name}/grants={'+'.join(sorted(grants)) or '-'}/picked={int(picked)}"
        yield label, args, (tool, *others), grants, picked


def gates(table: dict[str, Any] | None, cell: Cell) -> bool:
    """What *table* decides for the first call of the cell's turn, asked as the approval middleware asks."""
    _label, args, turn, grants, picked = cell
    entry = (table or {}).get(turn[0])
    if entry is None:
        return False
    when = entry.get("when")
    if when is None:
        return True
    calls = [
        {"id": f"call_{index}", "name": name, "args": args if index == 0 else {}, "type": "tool_call"}
        for index, name in enumerate(turn)
    ]
    request = SimpleNamespace(
        tool_call=calls[0],
        state={"messages": [AIMessage(content="", tool_calls=calls)]},
        runtime=gate_runtime(grants=grants, picked=picked, read_modes=READ_MODES),
    )
    return bool(when(request))



def gate_runtime(
    *, grants: Any = frozenset(), picked: bool = False, read_modes: Any = None, shown_gate: Any = None,
    not_asked: Any = (),
) -> SimpleNamespace:
    """The runtime an approval rule meets: a segment whose product holds these grants, scope and read documents.

    The state a rule reads is the product's own fold (``KernelDeps.gate_state``). *shown_gate* is the card
    of a resumed turn (``None``: a fresh turn); *not_asked* the set the segment holds calls back in, ``None``
    for a segment that cannot hold one back.
    """
    known = SimpleNamespace(
        tool_grants=frozenset(grants), knowledge_scope_explicit=picked, editor_read_modes=dict(read_modes or {})
    )
    product = SimpleNamespace(
        gate_state=lambda tool: KernelDeps.gate_state(known, tool),
        shown_gate=shown_gate,
        not_asked=set(not_asked) if not_asked is not None and not isinstance(not_asked, set) else not_asked,
    )
    return SimpleNamespace(context=SimpleNamespace(product=product, limits=SimpleNamespace(tool_caps={})))


def decisions(table_for: Callable[[str], dict[str, Any] | None], tools: list[str]) -> dict[str, Any]:
    """The raster of *tools* under the tables *table_for* gives per mode."""
    tables = {mode: table_for(mode) for mode in MODES}
    return {
        "cells_per_tool": sum(1 for _ in cells(tools[0])),
        "cell_order": (
            "arguments (plain, scoped, scope without a collection, knowledge batch, research batch, "
            "collaboration document, markdown document, document id that is no text), "
            "then turn (alone, next to a question, next to a child call, next to both), "
            "then grants (none, the tool, the knowledge search, both), then picked boundary"
        ),
        "decisions": {
            mode: {tool: "".join("1" if gates(tables[mode], cell) else "0" for cell in cells(tool)) for tool in tools}
            for mode in MODES
        },
    }


def kernel_tool_names() -> list[str]:
    """Every tool the kernel offers the model, generated or written by hand, in a fixed order."""
    from tests._catalog import kernel_tools

    return sorted(str(tool.name) for tool in kernel_tools(None))
