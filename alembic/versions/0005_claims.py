"""Claims table + RLS.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "farolai_app"
TENANT_EXPR = "nullif(current_setting('app.current_tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "claims",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True)),
        sa.Column("client_id", postgresql.UUID(as_uuid=True)),
        sa.Column("policy_id", postgresql.UUID(as_uuid=True)),
        sa.Column("claim_type", sa.String(80)),
        sa.Column("severity", sa.String(20)),
        sa.Column("stage", sa.String(20), server_default="collecting", nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("location", sa.String(300)),
        sa.Column(
            "collected_info",
            postgresql.JSONB(),
            server_default="{}",
            nullable=False,
        ),
        sa.Column("protocol", sa.String(40)),
        sa.Column("summary", sa.Text()),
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
        sa.UniqueConstraint("tenant_id", "id", name="uq_claims_tenant_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="SET NULL (conversation_id)",
            name="fk_claims_conversation_same_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["clients.tenant_id", "clients.id"],
            ondelete="SET NULL (client_id)",
            name="fk_claims_client_same_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            ["policies.tenant_id", "policies.id"],
            ondelete="SET NULL (policy_id)",
            name="fk_claims_policy_same_tenant",
        ),
        sa.CheckConstraint(
            "stage IN ('collecting', 'classified', 'open', 'escalated', 'closed')",
            name="ck_claims_stage",
        ),
        sa.CheckConstraint(
            "severity IS NULL OR severity IN ('simple', 'severe')",
            name="ck_claims_severity",
        ),
    )
    op.create_index("ix_claims_tenant_id", "claims", ["tenant_id"])
    op.create_index("ix_claims_tenant_stage", "claims", ["tenant_id", "stage"])
    op.create_index("ix_claims_conversation", "claims", ["tenant_id", "conversation_id"])
    op.execute("ALTER TABLE claims ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE claims FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON claims "
        f"USING (tenant_id = {TENANT_EXPR}) "
        f"WITH CHECK (tenant_id = {TENANT_EXPR})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON claims TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE SELECT, INSERT, UPDATE, DELETE ON claims FROM {APP_ROLE}")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON claims")
    op.drop_index("ix_claims_conversation", table_name="claims")
    op.drop_index("ix_claims_tenant_stage", table_name="claims")
    op.drop_index("ix_claims_tenant_id", table_name="claims")
    op.drop_table("claims")
