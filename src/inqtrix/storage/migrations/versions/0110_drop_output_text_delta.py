"""Delete the stored rows of a published answer's text.

Revision ID: 0110_drop_output_text_delta
Revises: 0109_job_leases

A finished answer was published as ``inqtrix.output_text.delta`` rows of its run's
log: its text in parts of at most 2 KB, each a durable event. No code writes or
reads such a row any more: the run's result holds the text of the answer whole,
an agent run's answer artifact too, and a reader of a run's stream gets the text
as transient frames. The revision deletes these rows and no other.

``run_events`` has no index on ``type``. The revision reads the runs page by page,
a batch of run ids at a time in their order, and deletes the rows of the type of
each batch through the primary key ``(run_id, sequence)``. All batches run in the
revision's one transaction. The rows that stay keep their ``(run_id, sequence)``
and their payload: nothing is renumbered, and each run's counter
``runs.event_seq`` stays where it is, so no sequence a deleted row held is given
out again. A stream that resumes after the sequence of a deleted row delivers the
next stored row, which names that sequence as its ``prev_sequence``. The revision
logs how many rows it deleted. The space they held stays with the table until a
``VACUUM`` of ``run_events`` returns it.

The revision is irreversible: the downgrade restores nothing and refuses. Back up
the database before the upgrade; going back means restoring that backup.
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

revision = "0110_drop_output_text_delta"
down_revision = "0109_job_leases"
branch_labels = None
depends_on = None

# Alembic loads this file under another name; the import path keeps the
# records under ``inqtrix``, where the log filter shows them.
log = logging.getLogger("inqtrix.storage.migrations.versions.0110_drop_output_text_delta")

_TYPE = "inqtrix.output_text.delta"
"""The type of the rows the revision deletes, spelled out: a migration imports no app code."""

_BATCH = 500
"""How many runs one statement deletes the rows of."""

_RUNS_SQL = "SELECT run_id FROM runs WHERE run_id > :after ORDER BY run_id LIMIT :batch"
_DELETE_SQL = "DELETE FROM run_events WHERE run_id = ANY(:run_ids) AND type = :type"


def upgrade() -> None:
    """Delete the rows of the type, run batch by run batch, through the primary key."""
    bind = op.get_bind()
    deleted = 0
    after = ""
    while True:
        run_ids = [row[0] for row in bind.execute(sa.text(_RUNS_SQL), {"after": after, "batch": _BATCH})]
        if not run_ids:
            break
        deleted += int(bind.execute(sa.text(_DELETE_SQL), {"run_ids": run_ids, "type": _TYPE}).rowcount or 0)
        after = run_ids[-1]
    log.info("Rows of the answer text a publication stored in parts deleted from the run logs: %d.", deleted)


def downgrade() -> None:
    """Refuse: the deleted rows exist nowhere else."""
    raise RuntimeError(
        "0110_drop_output_text_delta is irreversible: the rows of the answer text it deleted exist nowhere else. "
        "Restore the matching pre-upgrade database backup instead."
    )
