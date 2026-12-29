"""Approvals queue tables + RLS; invoices gain pending_approval.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "farolai_app"
TENANT_EXPR = "nullif(current_setting('app.current_tenant_id', true), '')::uuid"


def _rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} "
        f"USING (tenant_id = {TENANT_EXPR}) "
        f"WITH CHECK (tenant_id = {TENANT_EXPR})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {APP_ROLE}")


def upgrade() -> None:
    op.drop_constraint("ck_invoices_status", "invoices", type_="check")
    op.create_check_constraint(
        "ck_invoices_status",
        "invoices",
        "status IN ('pending_approval', 'issued', 'failed', 'cancelled')",
    )
    op.create_table(
        "approval_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("payload", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("status", sa.String(20), server_default="pending", nullable=False),
        sa.Column("requested_by", postgresql.UUID(as_uuid=True)),
        sa.Column("decided_by", postgresql.UUID(as_uuid=True)),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("decision_note", sa.Text()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "execution_status",
            sa.String(20),
            server_default="not_executed",
            nullable=False,
        ),
        sa.Column("executed_at", sa.DateTime(timezone=True)),
        sa.Column("execution_result", postgresql.JSONB()),
        sa.Column("execution_error", sa.Text()),
        sa.Column("notified_at", sa.DateTime(timezone=True)),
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
        sa.UniqueConstraint("tenant_id", "id", name="uq_approval_requests_tenant_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], ondelete="CASCADE", name="fk_approval_requests_tenant"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "requested_by"],
            ["admin_users.tenant_id", "admin_users.id"],
            ondelete="SET NULL (requested_by)",
            name="fk_approvals_requested_by_same_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "decided_by"],
            ["admin_users.tenant_id", "admin_users.id"],
            ondelete="SET NULL (decided_by)",
            name="fk_approvals_decided_by_same_tenant",
        ),
        sa.CheckConstraint(
            "kind IN ('invoice_issue', 'claim_escalation', 'daily_report')",
            name="ck_approval_requests_kind",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'expired')",
            name="ck_approval_requests_status",
        ),
        sa.CheckConstraint(
            "execution_status IN ('not_executed', 'executed', 'failed', 'discarded')",
            name="ck_approval_requests_execution_status",
        ),
    )
    op.create_index("ix_approval_requests_tenant_id", "approval_requests", ["tenant_id"])
    op.create_index(
        "ix_approval_requests_tenant_status", "approval_requests", ["tenant_id", "status"]
    )
    _rls("approval_requests")

    op.create_table(
        "approval_audit",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("approval_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True)),
        sa.Column("action", sa.String(30), nullable=False),
        sa.Column("detail", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_approval_audit_tenant_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "approval_id"],
            ["approval_requests.tenant_id", "approval_requests.id"],
            ondelete="CASCADE",
            name="fk_approval_audit_approval_same_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "actor_id"],
            ["admin_users.tenant_id", "admin_users.id"],
            ondelete="SET NULL (actor_id)",
            name="fk_approval_audit_actor_same_tenant",
        ),
        sa.CheckConstraint(
            "action IN ('created', 'approved', 'rejected', 'expired', 'executed', "
            "'execution_failed', 'discarded', 'notified')",
            name="ck_approval_audit_action",
        ),
    )
    op.create_index("ix_approval_audit_tenant_id", "approval_audit", ["tenant_id"])
    op.create_index("ix_approval_audit_approval", "approval_audit", ["tenant_id", "approval_id"])
    _rls("approval_audit")


def downgrade() -> None:
    for table in ("approval_audit", "approval_requests"):
        op.execute(f"REVOKE SELECT, INSERT, UPDATE, DELETE ON {table} FROM {APP_ROLE}")
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.drop_table(table)
    op.drop_constraint("ck_invoices_status", "invoices", type_="check")
    op.create_check_constraint(
        "ck_invoices_status",
        "invoices",
        "status IN ('issued', 'failed', 'cancelled')",
    )
