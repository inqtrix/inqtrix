"""Let the run sweep find expired terminal runs without reading every run.

Revision ID: 0106_runs_terminal_finished
Revises: 0105_account_model_provider

The run sweep deletes a terminal run once its retention has passed, once a
minute and in batches. It finds them by status and end time; without an index
on the end time of terminal runs, each batch reads through every run. This
partial index holds the end time of terminal runs only, the rows the sweep
asks for. It adds no data and changes no row; the downgrade drops it.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0106_runs_terminal_finished"
down_revision = "0105_account_model_provider"
branch_labels = None
depends_on = None

TERMINAL_STATUSES = ("cancelled", "completed", "failed")
"""The terminal run statuses (``TERMINAL_RUN_STATUS_VALUES`` in ``runs/shared.py``), spelled out: a migration imports no app code."""


def upgrade() -> None:
    op.create_index(
        "ix_runs_terminal_finished",
        "runs",
        ["finished_at"],
        postgresql_where=sa.text(
            "status IN (" + ", ".join(f"'{status}'" for status in TERMINAL_STATUSES) + ")"
        ),
    )


def downgrade() -> None:
    op.drop_index("ix_runs_terminal_finished", table_name="runs")
