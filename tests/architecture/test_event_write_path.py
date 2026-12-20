"""No code writes a run's event log except the event sink (and the one-off data takeover).

Every insert into the durable log is made by ``append_events`` in ``runs/event_sink.py``, which the stores'
flush and their state transitions call: that is where the sequence is allocated, the companion rows are
expanded and the child projection is written in the same transaction. A second writer would skip one of these.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "inqtrix"
ALLOWED = frozenset({"runs/event_sink.py", "storage/migrate.py"})


def _names_run_events(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id == "run_events" or (
        isinstance(node, ast.Attribute) and node.attr == "run_events"
    )


def _writers() -> dict[str, list[int]]:
    """The source files that insert into the run log, with the lines that do."""
    found: dict[str, list[int]] = {}
    for path in sorted(SRC.rglob("*.py")):
        relative = path.relative_to(SRC).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            inserts = (
                isinstance(node, ast.Call)
                and (
                    (
                        isinstance(node.func, (ast.Name, ast.Attribute))
                        and getattr(node.func, "id", getattr(node.func, "attr", "")) in {"insert", "pg_insert"}
                        and any(_names_run_events(arg) for arg in node.args)
                    )
                    or (
                        isinstance(node.func, ast.Attribute)
                        and node.func.attr == "insert"
                        and _names_run_events(node.func.value)
                    )
                )
            )
            raw = (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value.lstrip().upper().startswith("INSERT INTO RUN_EVENTS")
            )
            if inserts or raw:
                found.setdefault(relative, []).append(node.lineno)
    return found


def test_no_writer_of_the_run_log_bypasses_the_event_sink() -> None:
    writers = _writers()

    assert {path: lines for path, lines in writers.items() if path not in ALLOWED} == {}


def test_the_scan_sees_the_writers_it_claims_to_read() -> None:
    assert set(_writers()) == ALLOWED
