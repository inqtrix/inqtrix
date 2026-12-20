"""Store inputs to an agent session with a session-local sequence and retry key.

The session owns the input. Deleting a run releases the live target link
while the original request digest and any follow-up receipt remain.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0111_agent_inputs"
down_revision = "0110_drop_output_text_delta"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_sessions", sa.Column("input_seq", sa.BigInteger(), nullable=False, server_default="0"))
    op.create_check_constraint("ck_agent_sessions_input_seq", "agent_sessions", "input_seq >= 0")
    op.create_unique_constraint("uq_agent_sessions_tenant_id", "agent_sessions", ["tenant_id", "id"])
    op.create_table(
        "agent_inputs",
        sa.Column("input_id", sa.Text, primary_key=True),
        sa.Column("tenant_id", sa.Text, nullable=False),
        sa.Column("session_id", sa.Text, nullable=False),
        sa.Column("author_user_id", UUID(as_uuid=True)),
        sa.Column("client_key", UUID(as_uuid=True), nullable=False),
        sa.Column("request_digest", sa.Text, nullable=False),
        sa.Column("sequence", sa.BigInteger, nullable=False),
        sa.Column("target_run_id", sa.Text),
        sa.Column("followup_run_id", sa.Text),
        sa.Column("delivery", sa.Text, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("source_refs", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("options", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("state", sa.Text, nullable=False, server_default=sa.text("'pending'")),
        sa.Column("hold_reason", sa.Text),
        sa.Column("run_attempt", sa.Integer),
        sa.Column("checkpoint_message_id", sa.Text),
        sa.Column("created_at", sa.Float, nullable=False),
        sa.Column("consumed_at", sa.Float),
        sa.ForeignKeyConstraint(
            ["tenant_id", "session_id"], ["agent_sessions.tenant_id", "agent_sessions.id"],
            name="fk_agent_inputs_session", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("session_id", "client_key", name="uq_agent_inputs_key"),
        sa.UniqueConstraint("session_id", "sequence", name="uq_agent_inputs_sequence"),
        sa.UniqueConstraint("followup_run_id", name="uq_agent_inputs_followup"),
        sa.CheckConstraint("sequence > 0", name="ck_agent_inputs_sequence"),
        sa.CheckConstraint("delivery IN ('next_step', 'next_turn')", name="ck_agent_inputs_delivery"),
        sa.CheckConstraint("state IN ('pending', 'claimed', 'consumed', 'cancelled')", name="ck_agent_inputs_state"),
        sa.CheckConstraint(
            "(followup_run_id IS NOT NULL) = (delivery = 'next_turn' AND state IN ('claimed', 'consumed'))",
            name="ck_agent_inputs_followup",
        ),
        sa.CheckConstraint(
            "(state IN ('pending', 'cancelled') AND run_attempt IS NULL) OR "
            "(state IN ('claimed', 'consumed') AND run_attempt IS NOT NULL AND run_attempt >= 0) OR "
            "(state = 'claimed' AND delivery = 'next_turn' AND run_attempt IS NULL)",
            name="ck_agent_inputs_attempt",
        ),
        sa.CheckConstraint(
            "(state = 'consumed' AND checkpoint_message_id IS NOT NULL AND consumed_at IS NOT NULL) OR "
            "(state <> 'consumed' AND checkpoint_message_id IS NULL AND consumed_at IS NULL)",
            name="ck_agent_inputs_receipt",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(source_refs) = 'array' AND jsonb_typeof(options) = 'object'",
            name="ck_agent_inputs_payload",
        ),
    )
    op.execute(
        "ALTER TABLE agent_inputs ADD CONSTRAINT fk_agent_inputs_target "
        "FOREIGN KEY (tenant_id, target_run_id) REFERENCES runs (tenant_id, run_id) "
        "ON DELETE SET NULL (target_run_id)"
    )
    op.create_index("ix_agent_inputs_target", "agent_inputs", ["tenant_id", "target_run_id", "sequence"])
    op.create_index(
        "ix_agent_inputs_waiting_turn", "agent_inputs", ["tenant_id", "session_id", "sequence"],
        postgresql_where=sa.text(
            "delivery = 'next_turn' AND state = 'pending' AND hold_reason IS NULL AND target_run_id IS NOT NULL"
        ),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON agent_inputs TO inqtrix_app")
    op.execute("ALTER TABLE agent_inputs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE agent_inputs FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON agent_inputs FOR ALL "
        "USING (tenant_id = (SELECT inqtrix_current_tenant_id())) "
        "WITH CHECK (tenant_id = (SELECT inqtrix_current_tenant_id()))"
    )


def downgrade() -> None:
    """Refuse to discard even completed receipts or to trust a tenant-filtered count."""
    conn = op.get_bind()
    conn.execute(sa.text("LOCK TABLE agent_inputs IN ACCESS EXCLUSIVE MODE"))
    if conn.scalar(sa.text("SELECT row_security_active('agent_inputs'::regclass)")):
        raise RuntimeError("Cannot verify agent_inputs across all tenants under row security.")
    if conn.scalar(sa.text("SELECT EXISTS (SELECT FROM agent_inputs)")):
        raise RuntimeError("Cannot downgrade while agent_inputs contains messages or receipts.")
    op.drop_table("agent_inputs")
    op.drop_constraint("uq_agent_sessions_tenant_id", "agent_sessions", type_="unique")
    op.drop_constraint("ck_agent_sessions_input_seq", "agent_sessions", type_="check")
    op.drop_column("agent_sessions", "input_seq")
