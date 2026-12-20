"""The revision that indexes the end time of terminal runs, read without a database."""

from __future__ import annotations

import importlib

from inqtrix.runs.shared import TERMINAL_RUN_STATUS_VALUES
from inqtrix.storage.runs_orm import runs

REVISION = "0106_runs_terminal_finished"
PREVIOUS = "0105_account_model_provider"
PREDICATE = "status IN ('cancelled', 'completed', 'failed')"


def _migration():
    return importlib.import_module(f"inqtrix.storage.migrations.versions.{REVISION}")


def test_the_revision_follows_the_model_provider_revision() -> None:
    migration = _migration()
    assert (migration.revision, migration.down_revision) == (REVISION, PREVIOUS)


def test_the_upgrade_indexes_the_end_time_of_terminal_runs_only(monkeypatch) -> None:
    migration = _migration()
    created: list[tuple[str, str, list[str], str]] = []
    monkeypatch.setattr(
        migration.op,
        "create_index",
        lambda name, table, columns, postgresql_where: created.append(
            (name, table, columns, str(postgresql_where))
        ),
    )

    migration.upgrade()

    assert created == [("ix_runs_terminal_finished", "runs", ["finished_at"], PREDICATE)]
    assert set(migration.TERMINAL_STATUSES) == TERMINAL_RUN_STATUS_VALUES


def test_the_table_model_names_the_same_index() -> None:
    index = next(index for index in runs.indexes if index.name == "ix_runs_terminal_finished")
    assert [column.name for column in index.columns] == ["finished_at"]
    assert str(index.dialect_options["postgresql"]["where"]) == PREDICATE


def test_the_downgrade_drops_the_index(monkeypatch) -> None:
    migration = _migration()
    dropped: list[tuple[str, str]] = []
    monkeypatch.setattr(
        migration.op, "drop_index", lambda name, table_name: dropped.append((name, table_name))
    )

    migration.downgrade()

    assert dropped == [("ix_runs_terminal_finished", "runs")]
