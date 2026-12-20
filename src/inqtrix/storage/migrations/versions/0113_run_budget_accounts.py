"""Persist the budget of each run, starting from a drained deployment."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0113_run_budget_accounts"
down_revision = "0112_agent_followup"
branch_labels = None
depends_on = None


def _require_idle() -> None:
    """Check under the migration transaction's exclusive locks, across every tenant."""
    db = op.get_bind()
    for table in ("runs", "agent_sessions", "agent_inputs"):
        if db.scalar(sa.text("SELECT row_security_active(CAST(CAST(:name AS text) AS regclass))"), {"name": table}):
            raise RuntimeError(f"Cannot verify {table} across all tenants under row security.")
    db.execute(sa.text("LOCK TABLE runs, agent_sessions, agent_inputs IN ACCESS EXCLUSIVE MODE"))
    if db.scalar(sa.text("SELECT EXISTS (SELECT FROM runs WHERE status NOT IN ('completed','failed','cancelled'))")):
        raise RuntimeError("Cannot initialize budgets with an unfinished run. Drain the queue and resolve parked runs.")
    # Only the first pending turn is eligible. A held message is not a job.
    if db.scalar(sa.text("""
        SELECT EXISTS (
            SELECT FROM (
                SELECT DISTINCT ON (tenant_id, session_id) tenant_id, session_id, author_user_id
                FROM agent_inputs
                WHERE delivery = 'next_turn' AND state = 'pending'
                  AND hold_reason IS NULL AND target_run_id IS NOT NULL
                ORDER BY tenant_id, session_id, sequence
            ) first_turn
            JOIN agent_sessions s ON s.tenant_id = first_turn.tenant_id AND s.id = first_turn.session_id
            WHERE s.lifecycle_status = 'active' AND s.followup_after_run_id IS NOT NULL
              AND first_turn.author_user_id IS NOT DISTINCT FROM s.created_by_user_id
        )
    """)):
        raise RuntimeError("Cannot initialize budgets while an automatic follow-up is ready to start.")


def upgrade() -> None:
    _require_idle()
    op.create_table(
        "run_budget_accounts",
        sa.Column("run_id", sa.Text, primary_key=True),
        sa.Column("tenant_id", sa.Text, nullable=False),
        sa.Column("root_run_id", sa.Text, nullable=False),
        sa.Column("parent_run_id", sa.Text, nullable=True),
        sa.Column("depth", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("tier", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False, server_default=sa.text("'open'")),
        sa.Column("limits", JSONB, nullable=False),
        sa.Column("committed", JSONB, nullable=False, server_default=sa.text("'{\"amounts\": {}, \"unallocated_tokens\": 0, \"lost_token_bounds\": {}}'::jsonb")),
        sa.Column("leased", JSONB, nullable=True),
        sa.Column("children_carved", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("lease_segment_id", sa.Text, nullable=True),
        sa.Column("lease_attempt", sa.Integer, nullable=True),
        sa.Column("last_settlement", JSONB, nullable=True),
        sa.Column("unknown_calls", sa.BigInteger, nullable=False, server_default=sa.text("0")),
        sa.Column("unknown_leases", sa.BigInteger, nullable=False, server_default=sa.text("0")),
        sa.Column("cost_known", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("children_started", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("children_active", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("started_at", sa.Float, nullable=True),
        sa.Column("deadline_at", sa.Float, nullable=True),
        sa.Column("hard_deadline_at", sa.Float, nullable=True),
        sa.Column("human_waits_open", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("human_wait_since", sa.Float, nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"], ["runs.tenant_id", "runs.run_id"],
            name="fk_run_budget_accounts_run_id", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "root_run_id"], ["runs.tenant_id", "runs.run_id"],
            name="fk_run_budget_accounts_root_run_id", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "parent_run_id"], ["runs.tenant_id", "runs.run_id"],
            name="fk_run_budget_accounts_parent_run_id", ondelete="CASCADE",
        ),
    )
    op.create_index("ix_run_budget_root", "run_budget_accounts", ["tenant_id", "root_run_id"])
    op.create_index("ix_run_budget_parent", "run_budget_accounts", ["tenant_id", "parent_run_id"])
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON run_budget_accounts TO inqtrix_app")
    op.execute("ALTER TABLE run_budget_accounts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE run_budget_accounts FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON run_budget_accounts FOR ALL "
        "USING (tenant_id = (SELECT inqtrix_current_tenant_id())) "
        "WITH CHECK (tenant_id = (SELECT inqtrix_current_tenant_id()))"
    )
    # The former ceiling applied to input and output together. Neither
    # directional counter alone describes a historical failure.
    op.execute("""
        UPDATE runs SET error = (error::jsonb || jsonb_build_object(
            'type', 'budget_exhausted', 'meter', 'tokens'
        ))::json WHERE error->>'type' = 'token_budget_exceeded'
    """)


def downgrade() -> None:
    raise RuntimeError(
        "0113_run_budget_accounts is irreversible. Restore the matching pre-upgrade backup."
    )
