"""The revision that names the statuses a revision of an artifact may record, read without a database."""

from __future__ import annotations

import importlib

from sqlalchemy import CheckConstraint

from inqtrix.harness.contracts import ports
from inqtrix.storage.agent_control_orm import run_artifact_revisions

REVISION = "0108_artifact_revision_status"
PREVIOUS = "0107_run_events_envelope_v2"
CHECK = "ck_run_artifact_revisions_status"
ADMITTED = "status IN ('writing', 'ready', 'draft', 'interrupted')"


def _migration():
    return importlib.import_module(f"inqtrix.storage.migrations.versions.{REVISION}")


def test_the_revision_follows_the_envelope_revision() -> None:
    migration = _migration()
    assert (migration.revision, migration.down_revision) == (REVISION, PREVIOUS)


def test_the_upgrade_admits_the_four_statuses_the_code_writes_and_no_other(monkeypatch) -> None:
    migration = _migration()
    created: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        migration.op, "create_check_constraint", lambda name, table, condition: created.append((name, table, condition))
    )

    migration.upgrade()

    assert created == [(CHECK, "run_artifact_revisions", ADMITTED)]
    # The code's vocabulary: the row's two statuses and the answer's two of its own.
    assert ports.REVISION_STATUSES == ("writing", "ready", "draft", "interrupted")
    assert set(ports.ARTIFACT_STATUSES) < set(ports.REVISION_STATUSES)


def test_the_downgrade_drops_the_check_and_touches_no_row(monkeypatch) -> None:
    migration = _migration()
    steps: list[tuple[str, ...]] = []
    monkeypatch.setattr(migration.op, "drop_constraint", lambda name, table, type_: steps.append((name, table, type_)))
    monkeypatch.setattr(migration.op, "execute", lambda statement: steps.append(("execute", str(statement))))

    migration.downgrade()

    assert steps == [(CHECK, "run_artifact_revisions", "check")]


def test_the_table_model_carries_the_same_check() -> None:
    checks = {
        constraint.name: str(constraint.sqltext)
        for constraint in run_artifact_revisions.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert checks[CHECK] == ADMITTED
