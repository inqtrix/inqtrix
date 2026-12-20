"""Give a worker's claim of a run, an indexing job and a deletion a lease in the job's row.

Revision ID: 0109_job_leases
Revises: 0108_artifact_revision_status

A worker that claims a job writes ``lease_until``: the database clock, in epoch
seconds like every time column of these tables, plus its lease. It renews the
lease with every heartbeat. A running row whose lease ran out has lost its
holder, and the next claim takes it over; a living lease no claim takes, except
the account erasure's. A claim of a process that renews nothing (the API process,
the account erasure) writes ``NULL``: such a row never runs out, and only a
redelivery takes it, as before this revision.

The three tables get the column, nullable and without a default, so adding it
rewrites no row. The canonical workflow stops every service before the
revision runs, so a row still running then has no holder left: the revision
gives each such row a lease that has already run out (``lease_until`` set to the
revision's own clock), and the first claim after the start may take it over.
Queued and finished rows keep ``NULL``. No index covers the column: every
renewal would otherwise update that index too.

The downgrade drops the three columns with the leases they held.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0109_job_leases"
down_revision = "0108_artifact_revision_status"
branch_labels = None
depends_on = None

_HELD = {
    "runs": ("running",),
    "indexing_jobs": ("running", "cancelling"),
    "deletion_operations": ("running",),
}
"""Each table with the statuses of a row a worker holds, spelled out: a migration imports no app code."""


def upgrade() -> None:
    """Add the lease to each table, then let every held row's lease run out."""
    for table, statuses in _HELD.items():
        op.add_column(table, sa.Column("lease_until", sa.Float(), nullable=True))
        held = ", ".join(f"'{status}'" for status in statuses)
        op.execute(f"UPDATE {table} SET lease_until = date_part('epoch', now()) WHERE status IN ({held})")


def downgrade() -> None:
    """Drop the lease columns."""
    for table in reversed(_HELD):
        op.drop_column(table, "lease_until")
