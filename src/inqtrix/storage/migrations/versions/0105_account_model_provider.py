"""Remember the model provider a user chose.

Revision ID: 0105_account_model_provider
Revises: 0104_prompt_template_last_editor

An installation that lists several LLM providers serves each as a stack of its
own. Which one a user works with is a working habit like the theme and the
model tiers, so the choice belongs beside them and follows the user across
devices. The browser sends the chosen stack with each run; the server stores
the choice and derives nothing else from it.

``''`` means "no choice yet"; the browser then takes the installation's
default stack, and so it does for a stored name the installation no longer
serves. The names differ per installation, so the rule checks only their
shape, the shape a stack name has.

The lookup that keeps the rule from being added twice is bound to this table,
so a rule of the same name on the table of another schema in the same
database cannot stand in for it.

The downgrade drops the rule and the column, and with them the saved choices;
the browser then starts on the default stack again. Back up the database
before the upgrade; the migration command only upgrades.
"""

from __future__ import annotations

from alembic import op

revision = "0105_account_model_provider"
down_revision = "0104_prompt_template_last_editor"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE account_preferences "
        "ADD COLUMN IF NOT EXISTS model_provider text NOT NULL DEFAULT ''"
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conname = 'ck_account_preferences_model_provider'
                  AND conrelid = 'account_preferences'::regclass
            ) THEN
                ALTER TABLE account_preferences
                    ADD CONSTRAINT ck_account_preferences_model_provider
                    CHECK (model_provider ~ '^[a-z0-9_]{0,64}$');
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE account_preferences "
        "DROP CONSTRAINT IF EXISTS ck_account_preferences_model_provider"
    )
    op.execute("ALTER TABLE account_preferences DROP COLUMN IF EXISTS model_provider")
