"""Every event type the code sends stands in the event catalog, and none of them is retired.

The scan reads every call that sends a run event (``emit``, ``aemit``, ``emit_run_event``, ``event_sink``,
``aevent_sink``) and takes its type where the code names it: a string literal or a ``*_EVENT`` constant of
``inqtrix.harness.contracts.events``. A type the catalog does not know would raise at the emitter, and so would
a type the catalog keeps only for stored runs (``retired_in``); this test finds both before a run does.
"""

from __future__ import annotations

import ast
from pathlib import Path

import inqtrix.harness.contracts.events as core_events
from inqtrix.harness.contracts.events import CORE_EVENT_TYPES
from tests._catalog import declared_catalog

SRC = Path(__file__).resolve().parents[2] / "src" / "inqtrix"
DESK = Path(__file__).resolve().parents[2] / "apps" / "research-desk" / "src"
MIGRATIONS = SRC / "storage" / "migrations" / "versions"
SENDERS = frozenset({"emit", "aemit", "emit_run_event", "event_sink", "aevent_sink"})
ENDED_TYPES = ("inqtrix.output_text.delta",)
"""Types the contract ended without keeping them for stored runs: a migration deleted their stored rows, and only that
migration names them still."""
DELETING_MIGRATION = MIGRATIONS / "0110_drop_output_text_delta.py"
CONSTANTS = {name: value for name, value in vars(core_events).items() if name.endswith("_EVENT") and isinstance(value, str)}


def _called_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _event_type(arg: ast.expr) -> str | None:
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith("inqtrix."):
        return arg.value
    name = arg.id if isinstance(arg, ast.Name) else arg.attr if isinstance(arg, ast.Attribute) else None
    return CONSTANTS.get(name) if name else None


def emitted_types() -> dict[str, list[str]]:
    """Each type a sender names, with the places that send it."""
    found: dict[str, list[str]] = {}
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or _called_name(node) not in SENDERS:
                continue
            for arg in node.args[:2]:
                event_type = _event_type(arg)
                if event_type is not None:
                    found.setdefault(event_type, []).append(f"{path.relative_to(SRC)}:{node.lineno}")
                    break
    return found


def test_every_type_the_code_sends_stands_in_the_catalog() -> None:
    catalog = declared_catalog().event_catalog()
    unknown = {event_type: places for event_type, places in emitted_types().items() if event_type not in catalog}

    assert unknown == {}


def test_no_sender_names_a_retired_type() -> None:
    """The activity and the research nodes' events stay in the catalog for stored runs; no code sends them."""
    declared = declared_catalog()
    specs = [*CORE_EVENT_TYPES, *(spec for manifest in declared.plugins() for spec in manifest.events)]
    retired = {spec.event_type for spec in specs if spec.retired_in is not None}

    assert retired == {"inqtrix.agent.activity", "inqtrix.node.started", "inqtrix.node.finished", "inqtrix.node.failed"}
    assert {event_type: places for event_type, places in emitted_types().items() if event_type in retired} == {}


def test_a_type_the_contract_ended_is_named_nowhere_in_the_code_or_the_desk() -> None:
    """A published answer's text once went out as stored ``inqtrix.output_text.delta`` rows; it goes out as transient
    frames now, and a migration deleted the stored rows. Neither the catalog nor any file of the server or of the
    desk names the type, the deleting migration aside: a sender would write rows no reader takes, a reader would wait
    for rows that never come."""
    files = [path for path in sorted(SRC.rglob("*.py")) if MIGRATIONS not in path.parents]
    files += [path for path in sorted(DESK.rglob("*")) if path.suffix in {".ts", ".tsx"}]
    assert len(files) > 1000, "the scan reads neither the server nor the desk"
    named: dict[str, list[str]] = {}
    for path in files:
        content = path.read_text(encoding="utf-8")
        found = [event_type for event_type in ENDED_TYPES if event_type in content]
        if found:
            named[str(path.relative_to(SRC.parents[1]))] = found
    catalog = declared_catalog().event_catalog()

    assert named == {}
    assert [event_type for event_type in ENDED_TYPES if event_type in catalog] == []
    # The spelling the scan looks for is the one the deleting migration holds: a search that finds nothing proves
    # something only where it would find what is there.
    deleting = DELETING_MIGRATION.read_text(encoding="utf-8")
    assert [event_type for event_type in ENDED_TYPES if event_type not in deleting] == []


def test_the_scan_finds_the_senders_it_claims_to_read() -> None:
    found = emitted_types()

    assert len(found) >= 40
    # A constant, a literal and a plugin's type.
    assert {
        "inqtrix.agent.tool.started",
        "inqtrix.node.model_resolution",
        "inqtrix.knowledge.grounding.checked",
    } <= set(found)
