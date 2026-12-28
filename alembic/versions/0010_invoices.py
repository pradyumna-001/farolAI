"""Invoices table + RLS.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "farolai_app"
TENANT_EXPR = "nullif(current_setting('app.current_tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "invoices",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("insurer", sa.String(200), nullable=False),
        sa.Column("competence", sa.String(7), nullable=False),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), server_default="issued", nullable=False),
        sa.Column("provider", sa.String(40), server_default="focus_nfe", nullable=False),
        sa.Column("provider_invoice_id", sa.String(120)),
        sa.Column("detail", sa.Text()),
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
        sa.UniqueConstraint("tenant_id", "id", name="uq_invoices_tenant_id"),
        sa.UniqueConstraint("tenant_id", "insurer", "competence", name="uq_invoices_period"),
        sa.CheckConstraint(
            "status IN ('issued', 'failed', 'cancelled')",
            name="ck_invoices_status",
        ),
        sa.CheckConstraint("amount_cents >= 0", name="ck_invoices_amount_cents"),
    )
    op.create_index("ix_invoices_tenant_id", "invoices", ["tenant_id"])
    op.execute("ALTER TABLE invoices ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE invoices FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON invoices "
        f"USING (tenant_id = {TENANT_EXPR}) "
        f"WITH CHECK (tenant_id = {TENANT_EXPR})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON invoices TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE SELECT, INSERT, UPDATE, DELETE ON invoices FROM {APP_ROLE}")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON invoices")
    op.drop_index("ix_invoices_tenant_id", table_name="invoices")
    op.drop_table("invoices")
