"""Record the measurement and search units of individual provider attempts."""

from alembic import op
from sqlalchemy import text

revision = "0114_provider_usage"
down_revision = "0113_run_budget_accounts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE llm_usage
            ADD COLUMN usage_status text,
            ADD COLUMN search_tool text,
            ADD COLUMN search_tool_calls bigint,
            DROP CONSTRAINT ck_llm_usage_operation,
            ADD CONSTRAINT ck_llm_usage_operation
                CHECK (operation IN ('chat', 'text_completion', 'embeddings', 'web_search', 'rerank')),
            ADD CONSTRAINT ck_llm_usage_status CHECK (usage_status IN ('known', 'unknown', 'released')),
            ADD CONSTRAINT ck_llm_usage_search CHECK (
                (operation = 'web_search' OR (search_tool IS NULL AND search_tool_calls IS NULL))
                AND (search_tool_calls IS NULL OR search_tool_calls >= 0)
            )
    """)


def downgrade() -> None:
    db = op.get_bind()
    db.execute(text("LOCK TABLE llm_usage IN ACCESS EXCLUSIVE MODE"))
    if db.scalar(text("SELECT row_security_active('llm_usage'::regclass)")) or db.scalar(text("""
        SELECT EXISTS (SELECT FROM llm_usage WHERE operation = 'rerank'
            OR usage_status IS NOT NULL OR search_tool IS NOT NULL OR search_tool_calls IS NOT NULL)
    """)):
        raise RuntimeError("Cannot safely downgrade provider usage history. Restore a matching backup.")
    op.execute("""
        ALTER TABLE llm_usage
            DROP CONSTRAINT ck_llm_usage_operation,
            ADD CONSTRAINT ck_llm_usage_operation
                CHECK (operation IN ('chat', 'text_completion', 'embeddings', 'web_search')),
            DROP COLUMN search_tool_calls, DROP COLUMN search_tool, DROP COLUMN usage_status
    """)
