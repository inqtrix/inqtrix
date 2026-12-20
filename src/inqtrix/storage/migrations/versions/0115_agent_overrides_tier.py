"""Replace the stored depth and agent tier with a single execution tier."""

from importlib import import_module
import json
import logging

from alembic import op
from sqlalchemy import text

revision = "0115_agent_overrides_tier"
down_revision = "0114_provider_usage"
branch_labels = None
depends_on = None

log = logging.getLogger("inqtrix.storage.migrations.versions.0115_agent_overrides_tier")


def _convert_runs() -> int:
    """Page by the locked primary key. PostgreSQL JSON can hold text JSONB would reject."""
    db = op.get_bind()
    empty = 0
    after = None
    while True:
        rows = db.execute(text("""
            SELECT run_id, agent_overrides, request_payload FROM runs
            WHERE (kind IN ('agent', 'agent_child') OR mode = 'agent_kernel')
              AND (CAST(:after AS text) IS NULL OR run_id > :after)
            ORDER BY run_id LIMIT 100
        """), {"after": after}).all()
        if not rows:
            return empty
        updates = []
        for run_id, summary, payload in rows:
            body = (payload or {}).get("body")
            saved = (body.get("agent_overrides") or {}) if isinstance(body, dict) else {}
            if summary.get("agent_tier") == "" or saved.get("agent_tier") == "":
                empty += 1
            tier = summary.get("agent_tier") or saved.get("agent_tier")
            if not tier:
                depth = summary.get("depth") or saved.get("depth")
                tier = "tief" if depth == "deep" else "gruendlich"
            if isinstance(body, dict):
                body["agent_overrides"] = saved
            for values in (summary, saved):
                values.pop("agent_tier", None)
                values.pop("depth", None)
                values["tier"] = tier
            updates.append({
                "id": run_id, "summary": json.dumps(summary),
                "payload": None if payload is None else json.dumps(payload),
            })
        db.execute(text("""
            UPDATE runs SET agent_overrides=CAST(:summary AS json), request_payload=CAST(:payload AS json)
            WHERE run_id=:id
        """), updates)
        after = rows[-1].run_id


def upgrade() -> None:
    # The same locked, tenant-wide boundary protects budget decisions and pending follow-ups.
    budgets = import_module("inqtrix.storage.migrations.versions.0113_run_budget_accounts")
    budgets._require_idle()
    empty = _convert_runs()
    if empty:
        log.warning("Resolved %d runs with an empty agent tier from their saved depth.", empty)
    op.execute("""
        ALTER TABLE account_preferences
            DROP CONSTRAINT ck_account_preferences_last_agent_tier,
            ADD CONSTRAINT ck_account_preferences_last_agent_tier
                CHECK (last_agent_tier IN ('', 'direkt', 'schnell', 'standard', 'gruendlich', 'tief', 'ultra'))
    """)


def downgrade() -> None:
    raise RuntimeError("The tier conversion is irreversible. Restore a matching backup.")
