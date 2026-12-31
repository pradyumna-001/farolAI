"""Audit events table + settings grants (dashboard settings/audit).

- ``audit_events``: append-only trail for dashboard actions outside the
  approvals queue. The application role gets SELECT + INSERT only — no
  UPDATE, no DELETE — so the trail cannot be rewritten through the app.
- Column-level grants for the settings screen: the app role may update
  ``tenants.name``/``updated_at`` (profile rename) and read the non-secret columns of
  ``admin_users`` (team list, audit actor emails). ``password_hash``
  stays unreachable; login still goes through the definer function.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "farolai_app"
TENANT_EXPR = "nullif(current_setting('app.current_tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "audit_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True)),
        sa.Column("actor_type", sa.String(20), nullable=False),
        sa.Column("action", sa.String(60), nullable=False),
        sa.Column("entity_type", sa.String(40), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True)),
        sa.Column("entity_label", sa.String(120)),
        sa.Column("detail", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_audit_events_tenant_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], ondelete="CASCADE", name="fk_audit_events_tenant"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "actor_id"],
            ["admin_users.tenant_id", "admin_users.id"],
            ondelete="SET NULL (actor_id)",
            name="fk_audit_events_actor_same_tenant",
        ),
        sa.CheckConstraint(
            "actor_type IN ('human', 'system', 'agent')",
            name="ck_audit_events_actor_type",
        ),
    )
    op.create_index("ix_audit_events_tenant_id", "audit_events", ["tenant_id"])
    op.create_index("ix_audit_events_tenant_created", "audit_events", ["tenant_id", "created_at"])
    op.execute("ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE audit_events FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON audit_events "
        f"USING (tenant_id = {TENANT_EXPR}) "
        f"WITH CHECK (tenant_id = {TENANT_EXPR})"
    )
    # Append-only for the application role: no UPDATE, no DELETE.
    op.execute(f"GRANT SELECT, INSERT ON audit_events TO {APP_ROLE}")

    # The approvals trail becomes append-only for the app role too
    # (0012 granted full DML; nothing ever updates or deletes it).
    op.execute(f"REVOKE UPDATE, DELETE ON approval_audit FROM {APP_ROLE}")

    # Settings screen, least privilege per column.
    op.execute(f"GRANT UPDATE (name, updated_at) ON tenants TO {APP_ROLE}")
    op.execute(
        f"GRANT SELECT (id, tenant_id, email, is_active, created_at) ON admin_users TO {APP_ROLE}"
    )


def downgrade() -> None:
    op.execute(f"GRANT UPDATE, DELETE ON approval_audit TO {APP_ROLE}")
    op.execute(
        "REVOKE SELECT (id, tenant_id, email, is_active, created_at) "
        f"ON admin_users FROM {APP_ROLE}"
    )
    op.execute(f"REVOKE UPDATE (name, updated_at) ON tenants FROM {APP_ROLE}")
    op.execute(f"REVOKE SELECT, INSERT ON audit_events FROM {APP_ROLE}")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON audit_events")
    op.drop_table("audit_events")
