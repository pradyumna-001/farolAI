"""Commissions table + RLS.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "farolai_app"
TENANT_EXPR = "nullif(current_setting('app.current_tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "commissions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("policy_id", postgresql.UUID(as_uuid=True)),
        sa.Column("client_id", postgresql.UUID(as_uuid=True)),
        sa.Column("insurer", sa.String(200), nullable=False),
        sa.Column("policy_number", sa.String(80)),
        sa.Column("client_name", sa.String(200)),
        sa.Column("competence", sa.String(7), nullable=False),
        sa.Column("premium_cents", sa.Integer(), server_default="0", nullable=False),
        sa.Column("commission_cents", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(40), server_default="csv", nullable=False),
        sa.Column("external_id", sa.String(200), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_commissions_tenant_id"),
        sa.UniqueConstraint("tenant_id", "source", "external_id", name="uq_commissions_external"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            ["policies.tenant_id", "policies.id"],
            ondelete="SET NULL (policy_id)",
            name="fk_commissions_policy_same_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["clients.tenant_id", "clients.id"],
            ondelete="SET NULL (client_id)",
            name="fk_commissions_client_same_tenant",
        ),
        sa.CheckConstraint("competence ~ '^[0-9]{4}-[0-9]{2}$'", name="ck_commissions_competence"),
    )
    op.create_index("ix_commissions_tenant_id", "commissions", ["tenant_id"])
    op.create_index(
        "ix_commissions_tenant_competence", "commissions", ["tenant_id", "competence", "insurer"]
    )
    op.execute("ALTER TABLE commissions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE commissions FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON commissions "
        f"USING (tenant_id = {TENANT_EXPR}) "
        f"WITH CHECK (tenant_id = {TENANT_EXPR})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON commissions TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE SELECT, INSERT, UPDATE, DELETE ON commissions FROM {APP_ROLE}")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON commissions")
    op.drop_index("ix_commissions_tenant_competence", table_name="commissions")
    op.drop_index("ix_commissions_tenant_id", table_name="commissions")
    op.drop_table("commissions")
