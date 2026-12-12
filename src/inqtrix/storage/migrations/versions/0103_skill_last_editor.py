"""Record who saved each skill's current version.

Revision ID: 0103_skill_last_editor
Revises: 0102_account_last_tiers

A recipient with an edit grant may rewrite the text of a skill. The owner's
model activates the owner's ``model_allowed`` skills on its own, so it would
run text the owner may never have seen. From this revision on each write
stamps its writer in ``skill_templates.updated_by_user_id`` (the owner on
create, the signed-in actor on update), and the owner's model activates a
skill on its own only in a version the owner saved. A foreign key to
``users(id)`` with ``ON DELETE RESTRICT`` keeps the writer pointing at an
account; erasing an account clears its writer references first.

Which version an existing row holds was never recorded. Only a skill nobody
saved after creating it (``updated_at = created_at``: create sets both from
one clock reading, and every update sets ``updated_at`` anew) is known to be
its owner's own version, so only such rows get the owner as their writer, in
every tenant. Every other row with an owner stays unrecorded, which is
fail-closed: its owner's model does not activate it on its own until the
owner saves it once, and the library marks it until then. The revision logs
how many rows stay unrecorded and how many of them are ``model_allowed``, as a
WARNING when there are such skills.

Plain DDL, so the upgrade fails instead of adopting an existing column of an
unknown definition. The downgrade drops the foreign key and the column, and
with them every recorded writer: after a new upgrade every skill saved after
its creation is unrecorded again, including the ones their owners took over
in between. No skill text is lost. Back up the database before the upgrade.
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

revision = "0103_skill_last_editor"
down_revision = "0102_account_last_tiers"
branch_labels = None
depends_on = None

# Alembic loads this file under another name; the import path keeps the
# records under ``inqtrix``, where the log filter shows them.
log = logging.getLogger("inqtrix.storage.migrations.versions.0103_skill_last_editor")

_BACKFILL_SQL = (
    "UPDATE skill_templates SET updated_by_user_id = owner_user_id "
    "WHERE owner_user_id IS NOT NULL AND updated_at = created_at"
)

_UNRECORDED_SQL = (
    "SELECT count(*), count(*) FILTER (WHERE invocation = 'model_allowed') "
    "FROM skill_templates "
    "WHERE owner_user_id IS NOT NULL AND updated_by_user_id IS NULL"
)


def upgrade() -> None:
    """Add the writer column, record the owner for never-saved skills, count the rest."""
    op.execute("ALTER TABLE skill_templates ADD COLUMN updated_by_user_id uuid NULL")
    op.execute(
        "ALTER TABLE skill_templates ADD CONSTRAINT fk_skill_templates_updated_by_user "
        "FOREIGN KEY (updated_by_user_id) REFERENCES users(id) ON DELETE RESTRICT"
    )
    op.execute(_BACKFILL_SQL)
    unrecorded, self_activating = op.get_bind().execute(sa.text(_UNRECORDED_SQL)).one()
    if self_activating:
        log.warning(
            "Skills whose last editor is not recorded: %d, of them model_allowed: %d. "
            "Their owner's model no longer activates them on its own until the owner "
            "saves them once.",
            unrecorded,
            self_activating,
        )
    else:
        log.info(
            "Skills whose last editor is not recorded: %d, of them model_allowed: %d.",
            unrecorded,
            self_activating,
        )


def downgrade() -> None:
    """Drop the foreign key and the column; the recorded writers are lost."""
    op.execute(
        "ALTER TABLE skill_templates DROP CONSTRAINT fk_skill_templates_updated_by_user"
    )
    op.execute("ALTER TABLE skill_templates DROP COLUMN updated_by_user_id")
