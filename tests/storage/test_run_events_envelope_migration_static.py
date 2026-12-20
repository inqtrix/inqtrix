"""The revision that gives the rows of a run's log their envelope and the stored child rows their place, read without a database."""

from __future__ import annotations

import importlib
from types import SimpleNamespace

import sqlalchemy as sa

from inqtrix.harness.contracts.events import CHILD_PROGRESS_EVENT
from inqtrix.runs.shared import child_progress_payload, event_catalog
from inqtrix.storage.runs_orm import run_events

REVISION = "0107_run_events_envelope_v2"
PREVIOUS = "0106_runs_terminal_finished"
ENVELOPE = ("schema_version", "segment_id", "attempt", "invocation_id")
PLACE_KEYS = ("path", "depth", "parent_invocation_id")
"""The keys a new child row carries; a stored one gets them and ``origin_sequence``."""
TREE_KEYS = (*PLACE_KEYS, "origin_sequence")


def _migration():
    return importlib.import_module(f"inqtrix.storage.migrations.versions.{REVISION}")


class _Bind:
    """The migration's connection: it keeps each statement and says how many rows one changed."""

    def __init__(self, executed: list[str]) -> None:
        self.executed = executed

    def execute(self, statement: object) -> SimpleNamespace:
        self.executed.append(str(statement))
        return SimpleNamespace(rowcount=3)


def test_the_revision_follows_the_terminal_runs_revision() -> None:
    migration = _migration()
    assert (migration.revision, migration.down_revision) == (REVISION, PREVIOUS)


def test_the_upgrade_adds_a_version_with_a_constant_default_and_three_open_columns(monkeypatch) -> None:
    migration = _migration()
    added: list[tuple[str, sa.Column]] = []
    monkeypatch.setattr(migration.op, "add_column", lambda table, column: added.append((table, column)))
    monkeypatch.setattr(migration.op, "get_bind", lambda: _Bind([]))

    migration.upgrade()

    assert [(table, column.name) for table, column in added] == [("run_events", name) for name in ENVELOPE]
    version = added[0][1]
    assert isinstance(version.type, sa.SmallInteger)
    assert (version.nullable, str(version.server_default.arg)) == (False, "1")
    assert all(column.nullable and column.server_default is None for _table, column in added[1:])
    assert [type(column.type) for _table, column in added[1:]] == [sa.Text, sa.Integer, sa.Text]


def test_the_upgrade_places_only_the_stored_child_rows_that_lack_a_place(monkeypatch) -> None:
    migration = _migration()
    executed: list[str] = []
    monkeypatch.setattr(migration.op, "add_column", lambda table, column: None)
    monkeypatch.setattr(migration.op, "get_bind", lambda: _Bind(executed))

    migration.upgrade()

    (statement,) = executed
    assert statement.lstrip().startswith("UPDATE run_events")
    assert f"WHERE type = '{CHILD_PROGRESS_EVENT}'" in statement
    assert "AND NOT data::jsonb ? 'path'" in statement
    assert "'path', jsonb_build_array(data::jsonb -> 'child_run_id')" in statement
    assert "'depth', 1" in statement
    assert "'origin_sequence', NULL" in statement
    assert "WHEN data::jsonb ->> 'task_id' IS NULL THEN '{}'::jsonb" in statement
    assert "'parent_invocation_id', split_part(data::jsonb ->> 'task_id', ':', 1)" in statement
    assert ")::json" in statement


def test_a_new_child_row_carries_the_keys_the_upgrade_gives_a_stored_one() -> None:
    migration = _migration()
    projected = child_progress_payload(
        event_catalog(),
        child_run_id="run_child",
        parent_task_id="call_9:0",
        run_status="running",
        event_type="inqtrix.run.started",
        payload={},
    )

    assert {key: projected[key] for key in PLACE_KEYS} == {
        "path": ["run_child"],
        "depth": 1,
        "parent_invocation_id": "call_9",
    }
    assert all(f"'{key}'" in migration._PLACE_CHILD_ROWS_SQL for key in TREE_KEYS)


def test_the_table_model_names_the_same_columns() -> None:
    columns = {column.name: column for column in run_events.columns}
    version = columns["schema_version"]
    assert isinstance(version.type, sa.SmallInteger)
    assert (version.nullable, str(version.server_default.arg)) == (False, "1")
    assert [(columns[name].nullable, type(columns[name].type)) for name in ENVELOPE[1:]] == [
        (True, sa.Text),
        (True, sa.Integer),
        (True, sa.Text),
    ]


def test_the_downgrade_takes_exactly_the_four_keys_from_the_child_rows_then_drops_the_columns(monkeypatch) -> None:
    migration = _migration()
    steps: list[tuple[str, str]] = []
    monkeypatch.setattr(migration.op, "execute", lambda statement: steps.append(("execute", str(statement))))
    monkeypatch.setattr(migration.op, "drop_column", lambda table, name: steps.append(("drop", f"{table}.{name}")))

    migration.downgrade()

    (kind, statement), *drops = steps
    assert kind == "execute"
    assert f"WHERE type = '{CHILD_PROGRESS_EVENT}'" in statement
    assert "AND data::jsonb ? 'path'" in statement
    assert statement.count(" - '") == len(TREE_KEYS)
    assert all(f" - '{key}'" in statement for key in TREE_KEYS)
    assert drops == [("drop", f"run_events.{name}") for name in reversed(ENVELOPE)]
