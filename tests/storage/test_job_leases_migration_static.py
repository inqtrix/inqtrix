"""The revision that gives a worker's claim of a run, an indexing job and a deletion its lease, read without a database."""

from __future__ import annotations

import importlib

import sqlalchemy as sa

from inqtrix.storage.deletions_orm import deletion_operations
from inqtrix.storage.indexing_orm import indexing_jobs
from inqtrix.storage.runs_orm import runs

REVISION = "0109_job_leases"
PREVIOUS = "0108_artifact_revision_status"
HELD = {
    "runs": "('running')",
    "indexing_jobs": "('running', 'cancelling')",
    "deletion_operations": "('running')",
}
"""Each table with the statuses of a row a worker holds."""


def _migration():
    return importlib.import_module(f"inqtrix.storage.migrations.versions.{REVISION}")


def test_revision_adds_lease_columns_and_marks_running_rows_expired(monkeypatch) -> None:
    migration = _migration()
    steps: list[tuple[str, str, object]] = []
    monkeypatch.setattr(migration.op, "add_column", lambda table, column: steps.append(("add", table, column)))
    monkeypatch.setattr(migration.op, "execute", lambda statement: steps.append(("execute", str(statement), None)))

    migration.upgrade()

    assert (migration.revision, migration.down_revision) == (REVISION, PREVIOUS)
    expected: list[tuple[str, str]] = []
    for table, held in HELD.items():
        expected += [
            ("add", table),
            ("execute", f"UPDATE {table} SET lease_until = date_part('epoch', now()) WHERE status IN {held}"),
        ]
    assert [step[:2] for step in steps] == expected
    for _kind, _table, column in steps[::2]:
        assert isinstance(column, sa.Column) and column.name == "lease_until"
        assert isinstance(column.type, sa.Float)
        assert (column.nullable, column.server_default) == (True, None)


def test_the_downgrade_drops_the_lease_columns(monkeypatch) -> None:
    migration = _migration()
    dropped: list[tuple[str, str]] = []
    monkeypatch.setattr(migration.op, "drop_column", lambda table, name: dropped.append((table, name)))

    migration.downgrade()

    assert dropped == [(table, "lease_until") for table in reversed(HELD)]


def test_the_table_models_name_the_same_column_and_no_index_on_it() -> None:
    """An index on the lease would turn every renewal into an update of that index."""
    for table in (runs, indexing_jobs, deletion_operations):
        column = table.c.lease_until
        assert isinstance(column.type, sa.Float)
        assert (column.nullable, column.server_default) == (True, None)
        assert [index.name for index in table.indexes if "lease_until" in index.columns] == []
