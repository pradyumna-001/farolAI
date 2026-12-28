"""Tenancy schema: tenants, admin_users, clients, policies + app role.

Creates the application role ``farolai_app`` (LOGIN, no SUPERUSER, no
BYPASSRLS, no CREATEDB/CREATEROLE) and grants it least-privilege DML:
full DML on clients/policies, SELECT on tenants, and nothing on
admin_users (login lookup goes through a SECURITY DEFINER function
added with the RLS migration). The role password comes from the
``FAROLAI_APP_PASSWORD`` environment variable at migration time; when
it is unset the role is created without a password and cannot log in
until an operator sets one. No password is stored in this repository.

Revision ID: 0001
Revises:
Create Date: 2026-12-28
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "farolai_app"


def _timestamps() -> list[sa.Column[object]]:
    return [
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
    ]


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("slug", sa.String(80), nullable=False),
        *_timestamps(),
        sa.UniqueConstraint("slug", name="uq_tenants_slug"),
    )
    op.create_table(
        "admin_users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
        *_timestamps(),
        sa.UniqueConstraint("email", name="uq_admin_users_email"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_admin_users_tenant_id"),
    )
    op.create_index("ix_admin_users_tenant_id", "admin_users", ["tenant_id"])
    op.create_table(
        "clients",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("document", sa.String(20)),
        sa.Column("email", sa.String(320)),
        sa.Column("phone", sa.String(32)),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "id", name="uq_clients_tenant_id"),
        sa.UniqueConstraint("tenant_id", "document", name="uq_clients_tenant_document"),
    )
    op.create_index("ix_clients_tenant_id", "clients", ["tenant_id"])
    op.create_table(
        "policies",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("client_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("insurer", sa.String(200), nullable=False),
        sa.Column("policy_number", sa.String(80), nullable=False),
        sa.Column("product", sa.String(120), nullable=False),
        sa.Column("status", sa.String(20), server_default="pending", nullable=False),
        sa.Column("starts_on", sa.Date()),
        sa.Column("ends_on", sa.Date()),
        sa.Column("premium_cents", sa.Integer(), server_default="0", nullable=False),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "id", name="uq_policies_tenant_id"),
        sa.UniqueConstraint("tenant_id", "policy_number", name="uq_policies_tenant_number"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["clients.tenant_id", "clients.id"],
            ondelete="CASCADE",
            name="fk_policies_client_same_tenant",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'active', 'expired', 'cancelled')",
            name="ck_policies_status",
        ),
        sa.CheckConstraint("premium_cents >= 0", name="ck_policies_premium_cents"),
        sa.CheckConstraint(
            "ends_on IS NULL OR starts_on IS NULL OR ends_on >= starts_on",
            name="ck_policies_dates",
        ),
    )
    op.create_index("ix_policies_tenant_id", "policies", ["tenant_id"])
    op.create_index("ix_policies_tenant_client", "policies", ["tenant_id", "client_id"])

    # Application role: subject to row-level security, owns nothing.
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
                CREATE ROLE {APP_ROLE} LOGIN NOSUPERUSER NOBYPASSRLS
                    NOCREATEDB NOCREATEROLE;
            END IF;
        END
        $$
        """
    )
    # Re-assert safe attributes even if the role pre-existed.
    op.execute(f"ALTER ROLE {APP_ROLE} LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE")
    password = os.environ.get("FAROLAI_APP_PASSWORD")
    if password:
        # ALTER ROLE ... PASSWORD takes a literal, not a bind parameter.
        # The value comes from the operator's environment, never the repo;
        # single quotes are escaped by doubling.
        escaped = password.replace("'", "''")
        op.execute(f"ALTER ROLE {APP_ROLE} PASSWORD '{escaped}'")

    op.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    op.execute(f"GRANT SELECT ON tenants TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON clients, policies TO {APP_ROLE}")
    # admin_users: no direct grant. Login lookup uses the SECURITY
    # DEFINER function from the RLS migration, so a compromised app
    # role cannot enumerate password hashes.


def downgrade() -> None:
    op.execute(f"REVOKE SELECT, INSERT, UPDATE, DELETE ON clients, policies FROM {APP_ROLE}")
    op.execute(f"REVOKE SELECT ON tenants FROM {APP_ROLE}")
    op.drop_index("ix_policies_tenant_client", table_name="policies")
    op.drop_index("ix_policies_tenant_id", table_name="policies")
    op.drop_table("policies")
    op.drop_index("ix_clients_tenant_id", table_name="clients")
    op.drop_table("clients")
    op.drop_index("ix_admin_users_tenant_id", table_name="admin_users")
    op.drop_table("admin_users")
    op.drop_table("tenants")
    # The role is cluster-level and may pre-date this migration or hold
    # grants from later ones; it is intentionally not dropped here.
