"""Keep the predecessor of an automatic follow-up on the owning session."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0112_agent_followup"
down_revision = "0111_agent_inputs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Old results do not prove full success or the order of admissions.
    op.add_column("agent_sessions", sa.Column("followup_after_run_id", sa.Text()))
    op.create_index(
        "ix_agent_sessions_followup", "agent_sessions", ["tenant_id", "followup_after_run_id"],
        postgresql_where=sa.text("followup_after_run_id IS NOT NULL"),
    )
    op.execute(
        "ALTER TABLE agent_sessions ADD CONSTRAINT fk_agent_sessions_followup "
        "FOREIGN KEY (tenant_id, followup_after_run_id) REFERENCES runs (tenant_id, run_id) "
        "ON DELETE SET NULL (followup_after_run_id)"
    )


def downgrade() -> None:
    """Never discard a predecessor while an input could still depend on it."""
    conn = op.get_bind()
    conn.execute(sa.text("LOCK TABLE agent_inputs IN ACCESS EXCLUSIVE MODE"))
    if conn.scalar(sa.text("SELECT row_security_active('agent_inputs'::regclass)")):
        raise RuntimeError("Cannot verify agent_inputs across all tenants under row security.")
    if conn.scalar(sa.text("SELECT EXISTS (SELECT FROM agent_inputs)")):
        raise RuntimeError("Cannot downgrade while agent_inputs contains messages or receipts.")
    op.drop_constraint("fk_agent_sessions_followup", "agent_sessions", type_="foreignkey")
    op.drop_index("ix_agent_sessions_followup", table_name="agent_sessions")
    op.drop_column("agent_sessions", "followup_after_run_id")
