"""The revision that deletes the stored rows of a published answer's text, read without a database."""

from __future__ import annotations

import importlib
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from inqtrix.storage.migration_contract import SCHEMA_HEAD_REVISION

REVISION = "0110_drop_output_text_delta"
PREVIOUS = "0109_job_leases"
TEXT_ROW = "inqtrix.output_text.delta"
"""The type of the rows the revision deletes, as the code before it stored them."""
RUNS = ("run_a", "run_b", "run_c", "run_d", "run_e")


def _migration():
    return importlib.import_module(f"inqtrix.storage.migrations.versions.{REVISION}")


class _Bind:
    """The migration's connection over five runs: it pages the run ids after a cursor and counts two text rows per run."""

    def __init__(self) -> None:
        self.executed: list[tuple[str, dict[str, Any]]] = []

    def execute(self, statement: object, parameters: dict[str, Any] | None = None) -> Any:
        sql, values = " ".join(str(statement).split()), dict(parameters or {})
        self.executed.append((sql, values))
        if sql.startswith("SELECT run_id FROM runs"):
            return [(run_id,) for run_id in RUNS if run_id > values["after"]][: values["batch"]]
        if sql.startswith("DELETE FROM run_events"):
            return SimpleNamespace(rowcount=2 * len(values["run_ids"]))
        raise AssertionError(f"the revision ran a statement it has no need of: {sql}")


def test_the_revision_follows_the_lease_revision_and_precedes_session_inputs() -> None:
    migration = _migration()
    assert (migration.revision, migration.down_revision) == (REVISION, PREVIOUS)
    successor = importlib.import_module("inqtrix.storage.migrations.versions.0111_agent_inputs")
    assert successor.down_revision == REVISION
    followup = importlib.import_module("inqtrix.storage.migrations.versions.0112_agent_followup")
    assert followup.down_revision == successor.revision
    accounts = importlib.import_module("inqtrix.storage.migrations.versions.0113_run_budget_accounts")
    assert accounts.down_revision == followup.revision
    usage = importlib.import_module("inqtrix.storage.migrations.versions.0114_provider_usage")
    assert usage.down_revision == accounts.revision
    tiers = importlib.import_module("inqtrix.storage.migrations.versions.0115_agent_overrides_tier")
    assert tiers.down_revision == usage.revision
    assert SCHEMA_HEAD_REVISION == tiers.revision


def test_the_upgrade_deletes_the_text_rows_of_every_run_batch_by_batch_through_the_primary_key(monkeypatch, caplog) -> None:
    """Each statement deletes, among the rows of one batch of runs, those of the one type and no other; a batch of
    run ids follows the last one in their order, until none is left. Nothing is renumbered: no statement but the
    read of the run ids and the deletes runs."""
    migration = _migration()
    bind = _Bind()
    monkeypatch.setattr(migration, "_BATCH", 2)
    monkeypatch.setattr(migration.op, "get_bind", lambda: bind)

    with caplog.at_level(logging.INFO, logger="inqtrix"):
        migration.upgrade()

    reads = [(sql, values) for sql, values in bind.executed if sql.startswith("SELECT")]
    deletes = [(sql, values) for sql, values in bind.executed if sql.startswith("DELETE")]
    assert {sql for sql, _values in reads} == {"SELECT run_id FROM runs WHERE run_id > :after ORDER BY run_id LIMIT :batch"}
    assert [(values["after"], values["batch"]) for _sql, values in reads] == [
        ("", 2), ("run_b", 2), ("run_d", 2), ("run_e", 2),
    ]
    assert [values["run_ids"] for _sql, values in deletes] == [["run_a", "run_b"], ["run_c", "run_d"], ["run_e"]]
    for sql, values in deletes:
        assert sql == "DELETE FROM run_events WHERE run_id = ANY(:run_ids) AND type = :type"
        assert values["type"] == TEXT_ROW
    assert [record.getMessage() for record in caplog.records if record.name.endswith(REVISION)] == [
        "Rows of the answer text a publication stored in parts deleted from the run logs: 10."
    ]


def test_the_downgrade_restores_nothing_and_names_the_backup() -> None:
    """The deleted rows exist nowhere else: going back means restoring the backup taken before the upgrade."""
    with pytest.raises(RuntimeError, match="irreversible.*Restore the matching pre-upgrade database backup"):
        _migration().downgrade()
