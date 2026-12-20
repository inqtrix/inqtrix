"""SQLAlchemy Core definitions of the agent-sessions schema.

Agent sessions use the same structural pattern as
:mod:`inqtrix.storage.knowledge_sessions_orm`: private per-user sessions
with a heavy ``items_json`` body (the client-side desk snapshot), optional
grouping, and keyset-ready owner indexes. Created by migration 0030.
"""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

from inqtrix.harness.contracts.ports import AgentInput, InputSource

agent_sessions_metadata = MetaData()

agent_session_groups = Table(
    "agent_session_groups",
    agent_sessions_metadata,
    Column("id", Text, primary_key=True),
    Column("tenant_id", Text, nullable=False, server_default=text("'default'")),
    Column("created_by_user_id", UUID(as_uuid=True), nullable=True),
    Column("workspace_id", Text, nullable=True),
    Column("title", Text, nullable=False, server_default=text("''")),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
    Index(
        "ix_agent_session_groups_owner_created",
        "tenant_id",
        "created_by_user_id",
        "workspace_id",
        "created_at",
        "id",
    ),
)
"""User-defined folders for agent sessions in the desk rail."""

agent_sessions = Table(
    "agent_sessions",
    agent_sessions_metadata,
    Column("id", Text, primary_key=True),
    Column("tenant_id", Text, nullable=False, server_default=text("'default'")),
    Column("created_by_user_id", UUID(as_uuid=True), nullable=True),
    Column("workspace_id", Text, nullable=True),
    Column("title", Text, nullable=False, server_default=text("''")),
    Column("followup_after_run_id", Text),
    Index(
        "ix_agent_sessions_followup", "tenant_id", "followup_after_run_id",
        postgresql_where=text("followup_after_run_id IS NOT NULL"),
    ),
    Column("input_seq", BigInteger, nullable=False, server_default=text("0")),
    CheckConstraint("input_seq >= 0", name="ck_agent_sessions_input_seq"),
    UniqueConstraint("tenant_id", "id", name="uq_agent_sessions_tenant_id"),
    Column("title_revision", Integer, nullable=False, server_default=text("0")),
    Column("title_source", Text, nullable=False, server_default=text("'manual'")),
    CheckConstraint("title_revision >= 0", name="ck_agent_sessions_title_revision"),
    CheckConstraint("title_source IN ('initial', 'generated', 'manual')", name="ck_agent_sessions_title_source"),
    Column(
        "group_id",
        Text,
        ForeignKey("agent_session_groups.id", ondelete="SET NULL"),
        nullable=True,
    ),
    # The client-side desk snapshot (timeline, follow-ups). Heavy body:
    # list queries exclude it (load-on-open), exactly like knowledge
    # sessions. The durable artifact CONTENT lives in run_artifacts, not
    # here — items_json only mirrors what the desk rendered.
    Column("items_json", Text, nullable=False, server_default=text("'[]'")),
    Column("lifecycle_status", Text, nullable=False, server_default=text("'active'")),
    Column("deletion_operation_id", Text, nullable=True),
    Column("deletion_stage", Text, nullable=True),
    Column("deletion_error", Text, nullable=True),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
    CheckConstraint(
        "lifecycle_status IN ('active', 'deleting', 'delete_failed')",
        name="ck_agent_sessions_lifecycle_status",
    ),
    Index(
        "ix_agent_sessions_owner_updated",
        "tenant_id",
        "created_by_user_id",
        "workspace_id",
        "updated_at",
        "id",
    ),
    Index(
        "ix_agent_sessions_deletion_operation",
        "tenant_id",
        "deletion_operation_id",
    ),
)
"""Saved agent-desk sessions; ``runs.session_id`` and
``run_artifacts.session_id`` reference these ids WITHOUT a foreign key
(sessions may be deleted while their runs age out on their own)."""

agent_inputs = Table(
    "agent_inputs",
    agent_sessions_metadata,
    Column("input_id", Text, primary_key=True),
    Column("tenant_id", Text, nullable=False),
    Column("session_id", Text, nullable=False),
    Column("author_user_id", UUID(as_uuid=True)),
    Column("client_key", UUID(as_uuid=True), nullable=False),
    Column("request_digest", Text, nullable=False),
    Column("sequence", BigInteger, nullable=False),
    Column("target_run_id", Text),
    Column("followup_run_id", Text),
    Column("delivery", Text, nullable=False),
    Column("text", Text, nullable=False),
    Column("source_refs", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column("options", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("state", Text, nullable=False, server_default=text("'pending'")),
    Column("hold_reason", Text),
    Column("run_attempt", Integer),
    Column("checkpoint_message_id", Text),
    Column("created_at", Float, nullable=False),
    Column("consumed_at", Float),
    ForeignKeyConstraint(
        ["tenant_id", "session_id"], ["agent_sessions.tenant_id", "agent_sessions.id"],
        name="fk_agent_inputs_session", ondelete="CASCADE",
    ),
    UniqueConstraint("session_id", "client_key", name="uq_agent_inputs_key"),
    UniqueConstraint("session_id", "sequence", name="uq_agent_inputs_sequence"),
    UniqueConstraint("followup_run_id", name="uq_agent_inputs_followup"),
    CheckConstraint("sequence > 0", name="ck_agent_inputs_sequence"),
    CheckConstraint("delivery IN ('next_step', 'next_turn')", name="ck_agent_inputs_delivery"),
    CheckConstraint("state IN ('pending', 'claimed', 'consumed', 'cancelled')", name="ck_agent_inputs_state"),
    CheckConstraint(
        "(followup_run_id IS NOT NULL) = (delivery = 'next_turn' AND state IN ('claimed', 'consumed'))",
        name="ck_agent_inputs_followup",
    ),
    CheckConstraint(
        "(state IN ('pending', 'cancelled') AND run_attempt IS NULL) OR "
        "(state IN ('claimed', 'consumed') AND run_attempt IS NOT NULL AND run_attempt >= 0) OR "
        "(state = 'claimed' AND delivery = 'next_turn' AND run_attempt IS NULL)",
        name="ck_agent_inputs_attempt",
    ),
    CheckConstraint(
        "(state = 'consumed' AND checkpoint_message_id IS NOT NULL AND consumed_at IS NOT NULL) OR "
        "(state <> 'consumed' AND checkpoint_message_id IS NULL AND consumed_at IS NULL)",
        name="ck_agent_inputs_receipt",
    ),
    CheckConstraint(
        "jsonb_typeof(source_refs) = 'array' AND jsonb_typeof(options) = 'object'",
        name="ck_agent_inputs_payload",
    ),
    Index("ix_agent_inputs_target", "tenant_id", "target_run_id", "sequence"),
    Index(
        "ix_agent_inputs_waiting_turn", "tenant_id", "session_id", "sequence",
        postgresql_where=text(
            "delivery = 'next_turn' AND state = 'pending' AND hold_reason IS NULL AND target_run_id IS NOT NULL"
        ),
    ),
)
"""Messages sent during a run. Their sequence belongs to the session, while
the retry key identifies one submission even after the target run expires.
The migration binds the target across metadata collections. A follow-up id
remains a receipt after retention removes the corresponding run.
"""


def waiting_turns(tenant_id, session_id):
    """Match the partial waiting-turn index, including the live original target."""
    return (
        agent_inputs.c.tenant_id == tenant_id, agent_inputs.c.session_id == session_id,
        agent_inputs.c.delivery == "next_turn", agent_inputs.c.state == "pending",
        agent_inputs.c.hold_reason.is_(None), agent_inputs.c.target_run_id.is_not(None),
    )


def first_turn_id(tenant_id, session_id):
    return select(agent_inputs.c.input_id).where(
        *waiting_turns(tenant_id, session_id),
    ).order_by(agent_inputs.c.sequence).limit(1).correlate(agent_sessions).scalar_subquery()


def stored_input(row) -> AgentInput:
    """Read the public and runtime receipt without the private retry digest or options."""
    return AgentInput(
        input_id=row.input_id, client_key=row.client_key, session_id=row.session_id, sequence=row.sequence,
        target_run_id=row.target_run_id, delivery=row.delivery, text=row.text,
        source_refs=tuple(InputSource(**value) for value in row.source_refs),
        state=row.state, hold_reason=row.hold_reason, followup_run_id=row.followup_run_id,
        created_at=row.created_at, consumed_at=row.consumed_at,
    )
