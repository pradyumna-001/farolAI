"""Client facts (memory V1) + pgvector + RLS.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "farolai_app"
TENANT_EXPR = "nullif(current_setting('app.current_tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "client_facts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("client_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True)),
        sa.Column("kind", sa.String(40), server_default="note", nullable=False),
        sa.Column("fact", sa.Text(), nullable=False),
        sa.Column("source", sa.String(40), server_default="conversation", nullable=False),
        sa.Column("embedding", Vector(384)),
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
        sa.UniqueConstraint("tenant_id", "id", name="uq_client_facts_tenant_id"),
        sa.UniqueConstraint("tenant_id", "client_id", "fact", name="uq_client_facts_once"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["clients.tenant_id", "clients.id"],
            ondelete="CASCADE",
            name="fk_client_facts_client_same_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="SET NULL (conversation_id)",
            name="fk_client_facts_conversation_same_tenant",
        ),
        sa.CheckConstraint(
            "kind IN ('preference', 'profile', 'policy', 'claim', 'note')",
            name="ck_client_facts_kind",
        ),
    )
    op.create_index("ix_client_facts_tenant_id", "client_facts", ["tenant_id"])
    op.create_index("ix_client_facts_client", "client_facts", ["tenant_id", "client_id"])
    op.execute("ALTER TABLE client_facts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE client_facts FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON client_facts "
        f"USING (tenant_id = {TENANT_EXPR}) "
        f"WITH CHECK (tenant_id = {TENANT_EXPR})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON client_facts TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE SELECT, INSERT, UPDATE, DELETE ON client_facts FROM {APP_ROLE}")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON client_facts")
    op.drop_index("ix_client_facts_client", table_name="client_facts")
    op.drop_index("ix_client_facts_tenant_id", table_name="client_facts")
    op.drop_table("client_facts")
    # The vector extension is cluster-level; intentionally not dropped.
