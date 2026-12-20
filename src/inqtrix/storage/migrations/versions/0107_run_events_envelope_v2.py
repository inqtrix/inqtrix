"""Give each row of a run's log its envelope, and the stored child rows their place in the tree.

Revision ID: 0107_run_events_envelope_v2
Revises: 0106_runs_terminal_finished

A row of a run's log names, beside its type and payload, the version of its
payload model (``schema_version``), the execution segment and the claim
attempt that wrote it (``segment_id``, ``attempt``) and the call it belongs to
(``invocation_id``). ``schema_version`` is ``NOT NULL DEFAULT 1``: a constant
default, so adding the column rewrites no row, and every existing row reads 1.
The other three are nullable and get no backfill: which segment wrote an
existing row was never recorded, so it stays unknown, as it does on every row
no segment writes (a state transition, the user's own write).

The projection of a child's event into its parent's log
(``inqtrix.agent.child.progress``) now names the child's place in the parent's
tree: ``path`` (the child's run id, the one element at depth 1), ``depth`` (1)
and ``parent_invocation_id`` (the parent's call that started the child: the
part of ``task_id`` before its first ``:``). One statement gives them to the
stored rows that lack them, with ``origin_sequence`` NULL, since which row of
the child each one projected was never recorded; a row without ``task_id``
gets no ``parent_invocation_id``. ``run_events.data`` is ``json``, so the
statement goes through ``jsonb``, and the keys of a rewritten payload may come
back in another order. The revision logs how many rows it rewrote.

The downgrade removes exactly these four keys from every child row that has
them, rows written after the upgrade included, and drops the four columns.
Back up the database before the upgrade.
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

revision = "0107_run_events_envelope_v2"
down_revision = "0106_runs_terminal_finished"
branch_labels = None
depends_on = None

# Alembic loads this file under another name; the import path keeps the
# records under ``inqtrix``, where the log filter shows them.
log = logging.getLogger("inqtrix.storage.migrations.versions.0107_run_events_envelope_v2")

_PLACE_CHILD_ROWS_SQL = """
UPDATE run_events
SET data = (
    data::jsonb
    || jsonb_build_object(
        'path', jsonb_build_array(data::jsonb -> 'child_run_id'),
        'depth', 1,
        'origin_sequence', NULL
    )
    || CASE
        WHEN data::jsonb ->> 'task_id' IS NULL THEN '{}'::jsonb
        ELSE jsonb_build_object(
            'parent_invocation_id', split_part(data::jsonb ->> 'task_id', ':', 1)
        )
    END
)::json
WHERE type = 'inqtrix.agent.child.progress'
  AND NOT data::jsonb ? 'path'
"""

_UNPLACE_CHILD_ROWS_SQL = """
UPDATE run_events
SET data = (
    data::jsonb - 'path' - 'depth' - 'parent_invocation_id' - 'origin_sequence'
)::json
WHERE type = 'inqtrix.agent.child.progress'
  AND data::jsonb ? 'path'
"""


def _envelope_columns() -> list[sa.Column]:
    """The four columns of the envelope, made anew for each use: a column belongs to one table."""
    return [
        sa.Column("schema_version", sa.SmallInteger(), nullable=False, server_default=sa.text("1")),
        sa.Column("segment_id", sa.Text(), nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=True),
        sa.Column("invocation_id", sa.Text(), nullable=True),
    ]


def upgrade() -> None:
    """Add the envelope columns, then give the stored child rows their place in the tree."""
    for column in _envelope_columns():
        op.add_column("run_events", column)
    placed = int(op.get_bind().execute(sa.text(_PLACE_CHILD_ROWS_SQL)).rowcount or 0)
    log.info("Child rows of the run logs given their place in the child tree: %d.", placed)


def downgrade() -> None:
    """Take the four keys from the child rows again, then drop the envelope columns."""
    op.execute(_UNPLACE_CHILD_ROWS_SQL)
    for column in reversed(_envelope_columns()):
        op.drop_column("run_events", column.name)
