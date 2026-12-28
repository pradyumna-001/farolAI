"""Flow sessions table + RLS.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "farolai_app"
TENANT_EXPR = "nullif(current_setting('app.current_tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "flow_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("flow", sa.String(40), nullable=False),
        sa.Column("stage", sa.String(40), server_default="collecting", nullable=False),
        sa.Column("data", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("status", sa.String(20), server_default="active", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_flow_sessions_tenant_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="CASCADE",
            name="fk_flow_sessions_conversation_same_tenant",
        ),
        sa.CheckConstraint("flow IN ('onboarding', 'renewal')", name="ck_flow_sessions_flow"),
        sa.CheckConstraint(
            "status IN ('active', 'completed', 'cancelled')",
            name="ck_flow_sessions_status",
        ),
    )
    op.create_index("ix_flow_sessions_tenant_id", "flow_sessions", ["tenant_id"])
    op.create_index(
        "ix_flow_sessions_conversation",
        "flow_sessions",
        ["tenant_id", "conversation_id", "status"],
    )
    op.execute("ALTER TABLE flow_sessions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE flow_sessions FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON flow_sessions "
        f"USING (tenant_id = {TENANT_EXPR}) "
        f"WITH CHECK (tenant_id = {TENANT_EXPR})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON flow_sessions TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE SELECT, INSERT, UPDATE, DELETE ON flow_sessions FROM {APP_ROLE}")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON flow_sessions")
    op.drop_index("ix_flow_sessions_conversation", table_name="flow_sessions")
    op.drop_index("ix_flow_sessions_tenant_id", table_name="flow_sessions")
    op.drop_table("flow_sessions")
