"""Renewal outreach table + RLS.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "farolai_app"
TENANT_EXPR = "nullif(current_setting('app.current_tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "renewal_outreach",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("policy_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("client_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True)),
        sa.Column("cadence_days", sa.Integer(), nullable=False),
        sa.Column("policy_ends_on", sa.Date(), nullable=False),
        sa.Column("status", sa.String(20), server_default="sent", nullable=False),
        sa.Column("detail", sa.Text()),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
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
        sa.UniqueConstraint("tenant_id", "id", name="uq_renewal_outreach_tenant_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "policy_id",
            "cadence_days",
            "policy_ends_on",
            name="uq_renewal_outreach_once",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            ["policies.tenant_id", "policies.id"],
            ondelete="CASCADE",
            name="fk_renewal_policy_same_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["clients.tenant_id", "clients.id"],
            ondelete="CASCADE",
            name="fk_renewal_client_same_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="SET NULL (conversation_id)",
            name="fk_renewal_conversation_same_tenant",
        ),
        sa.CheckConstraint("cadence_days IN (60, 30)", name="ck_renewal_cadence_days"),
        sa.CheckConstraint(
            "status IN ('sent', 'failed', 'qualified', 'declined')",
            name="ck_renewal_status",
        ),
    )
    op.create_index("ix_renewal_tenant_id", "renewal_outreach", ["tenant_id"])
    op.create_index("ix_renewal_tenant_status", "renewal_outreach", ["tenant_id", "status"])
    op.execute("ALTER TABLE renewal_outreach ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE renewal_outreach FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON renewal_outreach "
        f"USING (tenant_id = {TENANT_EXPR}) "
        f"WITH CHECK (tenant_id = {TENANT_EXPR})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON renewal_outreach TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE SELECT, INSERT, UPDATE, DELETE ON renewal_outreach FROM {APP_ROLE}")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON renewal_outreach")
    op.drop_index("ix_renewal_tenant_status", table_name="renewal_outreach")
    op.drop_index("ix_renewal_tenant_id", table_name="renewal_outreach")
    op.drop_table("renewal_outreach")
