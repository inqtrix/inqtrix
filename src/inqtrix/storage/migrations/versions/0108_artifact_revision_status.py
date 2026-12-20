"""Name the statuses a revision of an artifact may record.

Revision ID: 0108_artifact_revision_status
Revises: 0107_run_events_envelope_v2

A revision of an artifact records the status of its write (0084): ``writing``
for a write the agent had not finished, ``ready`` for a finished write or a
user edit. The answer of a run records two of its own from this revision on:
``draft``, the answer a reviewed run shows while its review runs, and
``interrupted``, the answer text a stop cut off. A draft leaves the artifact
row ``writing`` while the review runs; the stop's write releases the row to
``ready``. The row keeps its own two statuses and its own check.

The check ``ck_run_artifact_revisions_status`` admits these four values and no
other. Every stored revision carries ``writing`` or ``ready`` and stays valid;
the check reads each row once while it holds the table's lock.

The downgrade drops the check and changes no row: a ``draft`` or
``interrupted`` revision stays as it is, and the previous code lists it among
the versions a reader picks from, like a finished write.
"""

from __future__ import annotations

from alembic import op

revision = "0108_artifact_revision_status"
down_revision = "0107_run_events_envelope_v2"
branch_labels = None
depends_on = None

_CHECK = "ck_run_artifact_revisions_status"
_STATUSES = ("writing", "ready", "draft", "interrupted")
"""The statuses as this revision admits them; the code's own tuple may move on, this one stays."""


def upgrade() -> None:
    """Admit the four statuses a revision records, and no other."""
    admitted = ", ".join(f"'{status}'" for status in _STATUSES)
    op.create_check_constraint(_CHECK, "run_artifact_revisions", f"status IN ({admitted})")


def downgrade() -> None:
    """Drop the check; every row stays as it is."""
    op.drop_constraint(_CHECK, "run_artifact_revisions", type_="check")
