"""The exception lists of the architecture gates only shrink.

Each gate keeps a list of the places it tolerates for now. An entry added together
with its violation would pass its gate unseen, so the sizes are pinned here, apart
from the lists; for the async gate also the sum of the counts its entries tolerate, since one
entry may tolerate any number of violations. A cut that removes entries lowers the numbers here
in the same cut; a cut that raises one names its reason.
"""

from __future__ import annotations

import json

import pytest

from tests.architecture.async_exceptions import ASYNC_EXCEPTIONS
from tests.architecture.boundary_exceptions import BOUNDARY_EXCEPTIONS
from tests.architecture.tool_name_exceptions import (
    PYTHON_OPERATION_ID_LITERALS,
    PYTHON_TOOL_NAME_LITERALS,
    TEXT_TOOL_NAMES,
    WEB_TOOL_NAME_LITERALS,
)
from tests.contract.http_routes import HAND_CHECKED

PINNED = {
    "boundary exceptions": 75,
    "async exceptions": 56,
    "async violations the exceptions tolerate": 319,
    "transition seams of the tool host": 5,
    "lasting questions of the tool host": 5,
    "tool name literals in Python": 89,
    "tool names written by hand in texts": 5,
    "tool name literals in the interface": 55,
    "operation id literals in Python": 59,
    "http routes checked by hand": 75,
}
"""The size of every exception list, as it stands."""


def _literals(listed: dict[str, dict[str, int]]) -> int:
    return sum(sum(per_name.values()) for per_name in listed.values())


def test_the_exception_lists_only_shrink():
    pytest.importorskip("langgraph")
    from inqtrix.harness.runtime.tool_binding import TRANSITION_SEAMS
    from tests.architecture.test_transition_seams import LASTING_HOST_QUESTIONS

    current = {
        "boundary exceptions": len(BOUNDARY_EXCEPTIONS),
        "async exceptions": len(ASYNC_EXCEPTIONS),
        "async violations the exceptions tolerate": sum(entry.count for entry in ASYNC_EXCEPTIONS),
        "transition seams of the tool host": len(TRANSITION_SEAMS),
        "lasting questions of the tool host": len(LASTING_HOST_QUESTIONS),
        "tool name literals in Python": _literals(PYTHON_TOOL_NAME_LITERALS),
        "tool names written by hand in texts": _literals(TEXT_TOOL_NAMES),
        "tool name literals in the interface": _literals(WEB_TOOL_NAME_LITERALS),
        "operation id literals in Python": _literals(PYTHON_OPERATION_ID_LITERALS),
        "http routes checked by hand": len(json.loads(HAND_CHECKED.read_text(encoding="utf-8"))),
    }
    grown = {name: (PINNED[name], size) for name, size in current.items() if size > PINNED[name]}
    shrunk = {name: (PINNED[name], size) for name, size in current.items() if size < PINNED[name]}
    assert not grown, f"an exception list grew (pinned, now): {grown}; a new exception needs a reason the cut names"
    assert not shrunk, f"an exception list shrank (pinned, now): {shrunk}; lower the pinned size in the same cut"
