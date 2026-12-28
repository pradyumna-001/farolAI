"""WhatsApp channel: instances, conversations, messages + RLS.

Same isolation model as 0002: ENABLE + FORCE row-level security with a
``tenant_isolation`` policy on every new tenant table. The webhook
arrives with only a provider instance name and no tenant context, so
instance -> tenant resolution goes through the
``farolai_resolve_channel_instance`` SECURITY DEFINER function (owned
by ``farolai_auth``, EXECUTE to the app role only); the app role cannot
enumerate other brokerages' instances.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "farolai_app"
AUTH_ROLE = "farolai_auth"
TENANT_EXPR = "nullif(current_setting('app.current_tenant_id', true), '')::uuid"
TABLES = ("channel_instances", "conversations", "messages")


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
        "channel_instances",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(40), server_default="evolution", nullable=False),
        sa.Column("instance_name", sa.String(120), nullable=False),
        sa.Column("phone_number", sa.String(32)),
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
        *_timestamps(),
        sa.UniqueConstraint("provider", "instance_name", name="uq_channel_instance"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_channel_instances_tenant_id"),
    )
    op.create_index("ix_channel_instances_tenant_id", "channel_instances", ["tenant_id"])
    op.create_table(
        "conversations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("channel", sa.String(40), server_default="whatsapp", nullable=False),
        sa.Column("contact_id", sa.String(64), nullable=False),
        sa.Column("contact_name", sa.String(200)),
        sa.Column("client_id", postgresql.UUID(as_uuid=True)),
        sa.Column("status", sa.String(20), server_default="bot", nullable=False),
        sa.Column("intent", sa.String(40)),
        sa.Column("last_message_at", sa.DateTime(timezone=True)),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "id", name="uq_conversations_tenant_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "channel",
            "contact_id",
            name="uq_conversations_tenant_contact",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["clients.tenant_id", "clients.id"],
            ondelete="SET NULL (client_id)",
            name="fk_conversations_client_same_tenant",
        ),
        sa.CheckConstraint("status IN ('bot', 'human', 'closed')", name="ck_conversations_status"),
    )
    op.create_index("ix_conversations_tenant_id", "conversations", ["tenant_id"])
    op.create_index(
        "ix_conversations_tenant_status",
        "conversations",
        ["tenant_id", "status"],
    )
    op.create_table(
        "messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("direction", sa.String(20), nullable=False),
        sa.Column("kind", sa.String(40), server_default="text", nullable=False),
        sa.Column("body", sa.Text()),
        sa.Column("provider_message_id", sa.String(160)),
        sa.Column("status", sa.String(20), server_default="received", nullable=False),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "id", name="uq_messages_tenant_id"),
        sa.UniqueConstraint("tenant_id", "provider_message_id", name="uq_messages_provider_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="CASCADE",
            name="fk_messages_conversation_same_tenant",
        ),
        sa.CheckConstraint(
            "direction IN ('inbound', 'outbound', 'system')",
            name="ck_messages_direction",
        ),
    )
    op.create_index("ix_messages_tenant_id", "messages", ["tenant_id"])
    op.create_index("ix_messages_conversation", "messages", ["tenant_id", "conversation_id"])

    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            f"USING (tenant_id = {TENANT_EXPR}) "
            f"WITH CHECK (tenant_id = {TENANT_EXPR})"
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {APP_ROLE}")

    op.execute(f"GRANT SELECT ON channel_instances TO {AUTH_ROLE}")
    op.execute(
        """
        CREATE FUNCTION farolai_resolve_channel_instance(p_instance text)
        RETURNS TABLE (tenant_id uuid, is_active boolean)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = ''
        AS $$
            SELECT tenant_id, is_active
            FROM public.channel_instances
            WHERE provider = 'evolution' AND instance_name = p_instance
        $$
        """
    )
    op.execute(f"ALTER FUNCTION farolai_resolve_channel_instance(text) OWNER TO {AUTH_ROLE}")
    op.execute("REVOKE ALL ON FUNCTION farolai_resolve_channel_instance(text) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION farolai_resolve_channel_instance(text) TO {APP_ROLE}")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS farolai_resolve_channel_instance(text)")
    op.execute(f"REVOKE SELECT ON channel_instances FROM {AUTH_ROLE}")
    for table in TABLES:
        op.execute(f"REVOKE SELECT, INSERT, UPDATE, DELETE ON {table} FROM {APP_ROLE}")
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
    op.drop_index("ix_messages_conversation", table_name="messages")
    op.drop_index("ix_messages_tenant_id", table_name="messages")
    op.drop_table("messages")
    op.drop_index("ix_conversations_tenant_status", table_name="conversations")
    op.drop_index("ix_conversations_tenant_id", table_name="conversations")
    op.drop_table("conversations")
    op.drop_index("ix_channel_instances_tenant_id", table_name="channel_instances")
    op.drop_table("channel_instances")
