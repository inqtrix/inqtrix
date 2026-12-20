"""Tenant-bound run budgets. Each account owns at most one lease and one last settlement."""

from sqlalchemy import BigInteger, Boolean, Column, Float, ForeignKeyConstraint, Index, Integer, Table, Text, text
from sqlalchemy.dialects.postgresql import JSONB

from inqtrix.storage.runs_orm import runs_metadata

run_budget_accounts = Table(
    "run_budget_accounts",
    runs_metadata,
    Column("run_id", Text, primary_key=True),
    Column("tenant_id", Text, nullable=False),
    Column("root_run_id", Text, nullable=False),
    Column("parent_run_id", Text, nullable=True),
    Column("depth", Integer, nullable=False, server_default=text("0")),
    Column("tier", Text, nullable=False),
    Column("status", Text, nullable=False, server_default=text("'open'")),
    Column("limits", JSONB, nullable=False),
    Column("committed", JSONB, nullable=False, server_default=text("'{\"amounts\": {}, \"unallocated_tokens\": 0, \"lost_token_bounds\": {}}'::jsonb")),
    Column("leased", JSONB(none_as_null=True), nullable=True),
    Column("children_carved", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("lease_segment_id", Text, nullable=True),
    Column("lease_attempt", Integer, nullable=True),
    Column("last_settlement", JSONB(none_as_null=True), nullable=True),
    Column("unknown_calls", BigInteger, nullable=False, server_default=text("0")),
    Column("unknown_leases", BigInteger, nullable=False, server_default=text("0")),
    Column("cost_known", Boolean, nullable=False, server_default=text("true")),
    Column("children_started", Integer, nullable=False, server_default=text("0")),
    Column("children_active", Integer, nullable=False, server_default=text("0")),
    Column("started_at", Float, nullable=True),
    Column("deadline_at", Float, nullable=True),
    Column("hard_deadline_at", Float, nullable=True),
    Column("human_waits_open", Integer, nullable=False, server_default=text("0")),
    Column("human_wait_since", Float, nullable=True),
    ForeignKeyConstraint(
        ["tenant_id", "run_id"], ["runs.tenant_id", "runs.run_id"],
        name="fk_run_budget_accounts_run_id", ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ["tenant_id", "root_run_id"], ["runs.tenant_id", "runs.run_id"],
        name="fk_run_budget_accounts_root_run_id", ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ["tenant_id", "parent_run_id"], ["runs.tenant_id", "runs.run_id"],
        name="fk_run_budget_accounts_parent_run_id", ondelete="CASCADE",
    ),
    Index("ix_run_budget_root", "tenant_id", "root_run_id"),
    Index("ix_run_budget_parent", "tenant_id", "parent_run_id"),
)
