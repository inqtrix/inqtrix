"""Record who saved each library rule's current version.

Revision ID: 0104_prompt_template_last_editor
Revises: 0103_skill_last_editor

A recipient with an edit grant may rewrite the text of a library rule. When
its owner attaches the rule to a run, the run's requirement frames it as the
owner's own rule, so the owner's model would follow text the owner may never
have seen as the owner's instruction. From this revision on each write stamps
its writer in ``prompt_templates.updated_by_user_id`` (the owner on create and
on the stock seed, the signed-in actor on update), and the frame of an own
rule says when another user saved its current version, or that its writer is
not recorded. A foreign key to ``users(id)`` with ``ON DELETE RESTRICT`` keeps
the writer pointing at an account; erasing an account clears its writer
references first.

Which version an existing row holds was never recorded. Only a rule nobody
saved after creating it (``updated_at = created_at``: create and the stock
seed set both from one clock reading, and every update sets ``updated_at``
anew) is known to be its owner's own version, so only such rows get the owner
as their writer, in every tenant. Every other row with an owner stays
unrecorded until its owner saves it once; until then its frame says that its
writer is not recorded. The revision logs how many rows stay unrecorded.

Plain DDL, so the upgrade fails instead of adopting an existing column of an
unknown definition. The downgrade drops the foreign key and the column, and
with them every recorded writer: after a new upgrade every rule saved after
its creation is unrecorded again, including the ones their owners took over
in between. No rule text is lost. Back up the database before the upgrade.
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

revision = "0104_prompt_template_last_editor"
down_revision = "0103_skill_last_editor"
branch_labels = None
depends_on = None

# Alembic loads this file under another name; the import path keeps the
# records under ``inqtrix``, where the log filter shows them.
log = logging.getLogger("inqtrix.storage.migrations.versions.0104_prompt_template_last_editor")

_BACKFILL_SQL = (
    "UPDATE prompt_templates SET updated_by_user_id = owner_user_id "
    "WHERE owner_user_id IS NOT NULL AND updated_at = created_at"
)

_UNRECORDED_SQL = (
    "SELECT count(*) FROM prompt_templates "
    "WHERE owner_user_id IS NOT NULL AND updated_by_user_id IS NULL"
)


def upgrade() -> None:
    """Add the writer column, record the owner for never-saved rules, count the rest."""
    op.execute("ALTER TABLE prompt_templates ADD COLUMN updated_by_user_id uuid NULL")
    op.execute(
        "ALTER TABLE prompt_templates ADD CONSTRAINT fk_prompt_templates_updated_by_user "
        "FOREIGN KEY (updated_by_user_id) REFERENCES users(id) ON DELETE RESTRICT"
    )
    op.execute(_BACKFILL_SQL)
    unrecorded = op.get_bind().execute(sa.text(_UNRECORDED_SQL)).scalar_one()
    log.info(
        "Library rules whose last editor is not recorded: %d. Their frame says so "
        "until their owner saves them once.",
        unrecorded,
    )


def downgrade() -> None:
    """Drop the foreign key and the column; the recorded writers are lost."""
    op.execute(
        "ALTER TABLE prompt_templates DROP CONSTRAINT fk_prompt_templates_updated_by_user"
    )
    op.execute("ALTER TABLE prompt_templates DROP COLUMN updated_by_user_id")
