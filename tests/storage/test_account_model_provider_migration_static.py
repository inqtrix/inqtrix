"""The revision that stores the chosen model provider, read without a database."""

from __future__ import annotations

import importlib

from inqtrix.storage.account_orm import account_preferences

REVISION = "0105_account_model_provider"
PREVIOUS = "0104_prompt_template_last_editor"


def _executed(monkeypatch, step: str) -> str:
    migration = importlib.import_module(f"inqtrix.storage.migrations.versions.{REVISION}")
    executed: list[str] = []
    monkeypatch.setattr(
        migration.op, "execute", lambda statement: executed.append(" ".join(str(statement).split())),
    )
    getattr(migration, step)()
    return "\n".join(executed)


def test_the_revision_follows_the_prompt_template_revision() -> None:
    migration = importlib.import_module(f"inqtrix.storage.migrations.versions.{REVISION}")
    assert (migration.revision, migration.down_revision) == (REVISION, PREVIOUS)


def test_the_upgrade_adds_the_column_without_a_choice_and_checks_the_shape_of_a_stack_name(monkeypatch) -> None:
    statements = _executed(monkeypatch, "upgrade")

    assert "ALTER TABLE account_preferences ADD COLUMN IF NOT EXISTS model_provider text NOT NULL DEFAULT ''" in statements
    assert "CHECK (model_provider ~ '^[a-z0-9_]{0,64}$')" in statements
    assert "conrelid = 'account_preferences'::regclass" in statements


def test_the_downgrade_drops_the_rule_and_the_column(monkeypatch) -> None:
    statements = _executed(monkeypatch, "downgrade")

    assert "DROP CONSTRAINT IF EXISTS ck_account_preferences_model_provider" in statements
    assert "DROP COLUMN IF EXISTS model_provider" in statements


def test_the_table_declares_the_column_the_revision_adds() -> None:
    column = account_preferences.c.model_provider
    assert (column.nullable, str(column.server_default.arg)) == (False, "''")
