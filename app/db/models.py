"""Tenancy schema: brokerages (tenants), their admins, clients, policies.

Every tenant-owned table carries ``tenant_id`` (ADR-001). Composite
foreign keys ``(tenant_id, client_id) -> clients(tenant_id, id)`` make a
cross-tenant reference impossible at the database level, even before
row-level security is considered. Row-level security policies themselves
land in the next migration (issue #5); the columns and constraints they
filter on are defined here.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class Tenant(TimestampMixin, Base):
    """A brokerage. The tenant boundary for all other tables."""

    __tablename__ = "tenants"
    __table_args__ = (UniqueConstraint("slug", name="uq_tenants_slug"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), nullable=False)


class AdminUser(TimestampMixin, Base):
    """A brokerage admin who can log in to the admin API.

    Email is unique across tenants: one login belongs to exactly one
    brokerage, which is what makes login lookup (before any tenant
    context exists) unambiguous.
    """

    __tablename__ = "admin_users"
    __table_args__ = (
        UniqueConstraint("email", name="uq_admin_users_email"),
        UniqueConstraint("tenant_id", "id", name="uq_admin_users_tenant_id"),
        Index("ix_admin_users_tenant_id", "tenant_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true", nullable=False)


class Client(TimestampMixin, Base):
    """A brokerage's client (the insured person or company)."""

    __tablename__ = "clients"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_clients_tenant_id"),
        UniqueConstraint("tenant_id", "document", name="uq_clients_tenant_document"),
        Index("ix_clients_tenant_id", "tenant_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # CPF/CNPJ, digits only as provided; optional at intake time.
    document: Mapped[str | None] = mapped_column(String(20))
    email: Mapped[str | None] = mapped_column(String(320))
    phone: Mapped[str | None] = mapped_column(String(32))


class Policy(TimestampMixin, Base):
    """An insurance policy held by a client of a brokerage."""

    __tablename__ = "policies"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_policies_tenant_id"),
        UniqueConstraint("tenant_id", "policy_number", name="uq_policies_tenant_number"),
        ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["clients.tenant_id", "clients.id"],
            ondelete="CASCADE",
            name="fk_policies_client_same_tenant",
        ),
        CheckConstraint(
            "status IN ('pending', 'active', 'expired', 'cancelled')",
            name="ck_policies_status",
        ),
        CheckConstraint("premium_cents >= 0", name="ck_policies_premium_cents"),
        CheckConstraint(
            "ends_on IS NULL OR starts_on IS NULL OR ends_on >= starts_on",
            name="ck_policies_dates",
        ),
        Index("ix_policies_tenant_id", "tenant_id"),
        Index("ix_policies_tenant_client", "tenant_id", "client_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    insurer: Mapped[str] = mapped_column(String(200), nullable=False)
    policy_number: Mapped[str] = mapped_column(String(80), nullable=False)
    product: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(20), server_default="pending", nullable=False)
    starts_on: Mapped[date | None] = mapped_column(Date)
    ends_on: Mapped[date | None] = mapped_column(Date)
    premium_cents: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)


class ChannelInstance(TimestampMixin, Base):
    """A WhatsApp instance (number) belonging to one brokerage.

    The webhook arrives with only the provider instance name; resolving
    it to a tenant goes through a SECURITY DEFINER function so the app
    role never enumerates other brokerages' instances.
    """

    __tablename__ = "channel_instances"
    __table_args__ = (
        UniqueConstraint("provider", "instance_name", name="uq_channel_instance"),
        UniqueConstraint("tenant_id", "id", name="uq_channel_instances_tenant_id"),
        Index("ix_channel_instances_tenant_id", "tenant_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(String(40), server_default="evolution", nullable=False)
    instance_name: Mapped[str] = mapped_column(String(120), nullable=False)
    phone_number: Mapped[str | None] = mapped_column(String(32))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true", nullable=False)


class Conversation(TimestampMixin, Base):
    """One contact's thread with a brokerage over a channel.

    ``status`` is the handoff state: ``bot`` (orchestrator replies),
    ``human`` (a person owns the thread; inbound is persisted, the bot
    stays silent) or ``closed``.
    """

    __tablename__ = "conversations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_conversations_tenant_id"),
        UniqueConstraint(
            "tenant_id",
            "channel",
            "contact_id",
            name="uq_conversations_tenant_contact",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["clients.tenant_id", "clients.id"],
            ondelete="SET NULL (client_id)",
            name="fk_conversations_client_same_tenant",
        ),
        CheckConstraint("status IN ('bot', 'human', 'closed')", name="ck_conversations_status"),
        Index("ix_conversations_tenant_id", "tenant_id"),
        Index("ix_conversations_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    channel: Mapped[str] = mapped_column(String(40), server_default="whatsapp", nullable=False)
    # Provider contact identifier (WhatsApp JID user part / phone digits).
    contact_id: Mapped[str] = mapped_column(String(64), nullable=False)
    contact_name: Mapped[str | None] = mapped_column(String(200))
    client_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    status: Mapped[str] = mapped_column(String(20), server_default="bot", nullable=False)
    intent: Mapped[str | None] = mapped_column(String(40))
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Message(TimestampMixin, Base):
    """One inbound/outbound/system message in a conversation."""

    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_messages_tenant_id"),
        UniqueConstraint("tenant_id", "provider_message_id", name="uq_messages_provider_id"),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="CASCADE",
            name="fk_messages_conversation_same_tenant",
        ),
        CheckConstraint(
            "direction IN ('inbound', 'outbound', 'system')",
            name="ck_messages_direction",
        ),
        Index("ix_messages_tenant_id", "tenant_id"),
        Index("ix_messages_conversation", "tenant_id", "conversation_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    conversation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    direction: Mapped[str] = mapped_column(String(20), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), server_default="text", nullable=False)
    body: Mapped[str | None] = mapped_column(Text)
    provider_message_id: Mapped[str | None] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(20), server_default="received", nullable=False)


class LlmCall(TimestampMixin, Base):
    """One LLM call with its recorded cost (CLAUDE.md: every call).

    Cost is stored in cents as NUMERIC so per-conversation and
    per-tenant sums are exact, never float approximations.
    """

    __tablename__ = "llm_calls"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_llm_calls_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="SET NULL (conversation_id)",
            name="fk_llm_calls_conversation_same_tenant",
        ),
        CheckConstraint("prompt_tokens >= 0", name="ck_llm_calls_prompt_tokens"),
        CheckConstraint("completion_tokens >= 0", name="ck_llm_calls_completion_tokens"),
        CheckConstraint("cost_cents >= 0", name="ck_llm_calls_cost_cents"),
        Index("ix_llm_calls_tenant_id", "tenant_id"),
        Index("ix_llm_calls_conversation", "tenant_id", "conversation_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    purpose: Mapped[str] = mapped_column(String(80), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    cost_cents: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)


class Claim(TimestampMixin, Base):
    """An insurance claim (sinistro) opened from a conversation.

    ``stage`` mirrors the claims graph: collecting -> classified ->
    open (simple) or escalated (severe, human owns it) -> closed.
    ``collected_info`` holds the graph's multi-turn answers as JSON.
    """

    __tablename__ = "claims"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_claims_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="SET NULL (conversation_id)",
            name="fk_claims_conversation_same_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["clients.tenant_id", "clients.id"],
            ondelete="SET NULL (client_id)",
            name="fk_claims_client_same_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            ["policies.tenant_id", "policies.id"],
            ondelete="SET NULL (policy_id)",
            name="fk_claims_policy_same_tenant",
        ),
        CheckConstraint(
            "stage IN ('collecting', 'classified', 'open', 'escalated', 'closed')",
            name="ck_claims_stage",
        ),
        CheckConstraint(
            "severity IS NULL OR severity IN ('simple', 'severe')",
            name="ck_claims_severity",
        ),
        Index("ix_claims_tenant_id", "tenant_id"),
        Index("ix_claims_tenant_stage", "tenant_id", "stage"),
        Index("ix_claims_conversation", "tenant_id", "conversation_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    client_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    policy_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    claim_type: Mapped[str | None] = mapped_column(String(80))
    severity: Mapped[str | None] = mapped_column(String(20))
    stage: Mapped[str] = mapped_column(String(20), server_default="collecting", nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    location: Mapped[str | None] = mapped_column(String(300))
    collected_info: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default="{}", nullable=False
    )
    protocol: Mapped[str | None] = mapped_column(String(40))
    summary: Mapped[str | None] = mapped_column(Text)


class FlowSession(TimestampMixin, Base):
    """A multi-turn conversation flow (onboarding, renewal qualification).

    Durable flow state lives here, not in process memory: ``data``
    holds answers collected so far plus the internal ``_awaiting`` key.
    """

    __tablename__ = "flow_sessions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_flow_sessions_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="CASCADE",
            name="fk_flow_sessions_conversation_same_tenant",
        ),
        CheckConstraint("flow IN ('onboarding', 'renewal')", name="ck_flow_sessions_flow"),
        CheckConstraint(
            "status IN ('active', 'completed', 'cancelled')",
            name="ck_flow_sessions_status",
        ),
        Index("ix_flow_sessions_tenant_id", "tenant_id"),
        Index(
            "ix_flow_sessions_conversation",
            "tenant_id",
            "conversation_id",
            "status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    conversation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    flow: Mapped[str] = mapped_column(String(40), nullable=False)
    stage: Mapped[str] = mapped_column(String(40), server_default="collecting", nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}", nullable=False)
    status: Mapped[str] = mapped_column(String(20), server_default="active", nullable=False)


class RenewalOutreach(TimestampMixin, Base):
    """One proactive renewal touch in the 60/30-day cadence.

    Unique per (tenant, policy, cadence, policy end date) so rerunning
    the worker never double-messages a client for the same renewal.
    """

    __tablename__ = "renewal_outreach"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_renewal_outreach_tenant_id"),
        UniqueConstraint(
            "tenant_id",
            "policy_id",
            "cadence_days",
            "policy_ends_on",
            name="uq_renewal_outreach_once",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            ["policies.tenant_id", "policies.id"],
            ondelete="CASCADE",
            name="fk_renewal_policy_same_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["clients.tenant_id", "clients.id"],
            ondelete="CASCADE",
            name="fk_renewal_client_same_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="SET NULL (conversation_id)",
            name="fk_renewal_conversation_same_tenant",
        ),
        CheckConstraint("cadence_days IN (60, 30)", name="ck_renewal_cadence_days"),
        CheckConstraint(
            "status IN ('sent', 'failed', 'qualified', 'declined')",
            name="ck_renewal_status",
        ),
        Index("ix_renewal_tenant_id", "tenant_id"),
        Index("ix_renewal_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    policy_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    cadence_days: Mapped[int] = mapped_column(Integer, nullable=False)
    policy_ends_on: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(20), server_default="sent", nullable=False)
    detail: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Commission(TimestampMixin, Base):
    """One commission row imported from an insurer statement (ADR-003).

    Money is integer cents; ``external_id`` makes re-importing the
    same statement idempotent per tenant/source.
    """

    __tablename__ = "commissions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_commissions_tenant_id"),
        UniqueConstraint("tenant_id", "source", "external_id", name="uq_commissions_external"),
        ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            ["policies.tenant_id", "policies.id"],
            ondelete="SET NULL (policy_id)",
            name="fk_commissions_policy_same_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["clients.tenant_id", "clients.id"],
            ondelete="SET NULL (client_id)",
            name="fk_commissions_client_same_tenant",
        ),
        CheckConstraint("competence ~ '^[0-9]{4}-[0-9]{2}$'", name="ck_commissions_competence"),
        Index("ix_commissions_tenant_id", "tenant_id"),
        Index(
            "ix_commissions_tenant_competence",
            "tenant_id",
            "competence",
            "insurer",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    policy_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    client_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    insurer: Mapped[str] = mapped_column(String(200), nullable=False)
    policy_number: Mapped[str | None] = mapped_column(String(80))
    client_name: Mapped[str | None] = mapped_column(String(200))
    competence: Mapped[str] = mapped_column(String(7), nullable=False)
    premium_cents: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)
    commission_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(String(40), server_default="csv", nullable=False)
    external_id: Mapped[str] = mapped_column(String(200), nullable=False)


class Invoice(TimestampMixin, Base):
    """An NFS-e issued for one insurer/competence consolidation."""

    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_invoices_tenant_id"),
        UniqueConstraint("tenant_id", "insurer", "competence", name="uq_invoices_period"),
        CheckConstraint(
            "status IN ('pending_approval', 'issued', 'failed', 'cancelled')",
            name="ck_invoices_status",
        ),
        CheckConstraint("amount_cents >= 0", name="ck_invoices_amount_cents"),
        Index("ix_invoices_tenant_id", "tenant_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    insurer: Mapped[str] = mapped_column(String(200), nullable=False)
    competence: Mapped[str] = mapped_column(String(7), nullable=False)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), server_default="issued", nullable=False)
    provider: Mapped[str] = mapped_column(String(40), server_default="focus_nfe", nullable=False)
    provider_invoice_id: Mapped[str | None] = mapped_column(String(120))
    detail: Mapped[str | None] = mapped_column(Text)


class ClientFact(TimestampMixin, Base):
    """One structured memory fact about a client (memory V1).

    Facts are extracted from conversations or added by the broker.
    ``embedding`` is a 384-dim pgvector column (local hashed
    bag-of-words embedding in V1; a provider embedding can replace
    the generator without schema change).
    """

    __tablename__ = "client_facts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_client_facts_tenant_id"),
        UniqueConstraint("tenant_id", "client_id", "fact", name="uq_client_facts_once"),
        ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["clients.tenant_id", "clients.id"],
            ondelete="CASCADE",
            name="fk_client_facts_client_same_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="SET NULL (conversation_id)",
            name="fk_client_facts_conversation_same_tenant",
        ),
        CheckConstraint(
            "kind IN ('preference', 'profile', 'policy', 'claim', 'note')",
            name="ck_client_facts_kind",
        ),
        Index("ix_client_facts_tenant_id", "tenant_id"),
        Index("ix_client_facts_client", "tenant_id", "client_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    kind: Mapped[str] = mapped_column(String(40), server_default="note", nullable=False)
    fact: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(40), server_default="conversation", nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(384))


class ApprovalRequest(TimestampMixin, Base):
    """One pending broker decision (approvals queue, issue #30).

    ``kind`` names the gated action (invoice issuance, claim escalation,
    daily report send); ``payload`` carries everything its executor needs.
    State machine: pending -> approved | rejected | expired. Execution is
    tracked separately so an approved action whose executor failed stays
    visible as ``execution_status='failed'`` instead of looking done.
    """

    __tablename__ = "approval_requests"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_approval_requests_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "requested_by"],
            ["admin_users.tenant_id", "admin_users.id"],
            ondelete="SET NULL (requested_by)",
            name="fk_approvals_requested_by_same_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "decided_by"],
            ["admin_users.tenant_id", "admin_users.id"],
            ondelete="SET NULL (decided_by)",
            name="fk_approvals_decided_by_same_tenant",
        ),
        CheckConstraint(
            "kind IN ('invoice_issue', 'claim_escalation', 'daily_report')",
            name="ck_approval_requests_kind",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'expired')",
            name="ck_approval_requests_status",
        ),
        CheckConstraint(
            "execution_status IN ('not_executed', 'executed', 'failed', 'discarded')",
            name="ck_approval_requests_execution_status",
        ),
        Index("ix_approval_requests_tenant_id", "tenant_id"),
        Index("ix_approval_requests_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}", nullable=False)
    status: Mapped[str] = mapped_column(String(20), server_default="pending", nullable=False)
    # Null requested_by/decided_by means the system (producer/sweep), not a person.
    requested_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    execution_status: Mapped[str] = mapped_column(
        String(20), server_default="not_executed", nullable=False
    )
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    execution_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    execution_error: Mapped[str | None] = mapped_column(Text)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ApprovalAudit(Base):
    """Append-only audit trail for one approval (who, when, decision)."""

    __tablename__ = "approval_audit"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_approval_audit_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "approval_id"],
            ["approval_requests.tenant_id", "approval_requests.id"],
            ondelete="CASCADE",
            name="fk_approval_audit_approval_same_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "actor_id"],
            ["admin_users.tenant_id", "admin_users.id"],
            ondelete="SET NULL (actor_id)",
            name="fk_approval_audit_actor_same_tenant",
        ),
        CheckConstraint(
            "action IN ('created', 'approved', 'rejected', 'expired', 'executed', "
            "'execution_failed', 'discarded', 'notified')",
            name="ck_approval_audit_action",
        ),
        Index("ix_approval_audit_tenant_id", "tenant_id"),
        Index("ix_approval_audit_approval", "tenant_id", "approval_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Monotonic insertion order: audit rows written in one transaction share
    # created_at, so the trail orders by seq, never by random UUID.
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    approval_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # Null actor means the system (producer, expiry/notification sweep).
    actor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    action: Mapped[str] = mapped_column(String(30), nullable=False)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AuditEvent(Base):
    """One append-only audit event outside the approvals queue.

    Settings changes, audit exports and future dashboard actions land
    here; approval decisions keep their own ``approval_audit`` trail and
    the audit API unions both. The application role holds only SELECT
    and INSERT on this table (migration 0013), so rows cannot be edited
    or deleted through the application. Retention is a declared policy
    (``AUDIT_RETENTION_YEARS``); no deletion/legal-hold job enforces it
    yet (issue #40).
    """

    __tablename__ = "audit_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_audit_events_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "actor_id"],
            ["admin_users.tenant_id", "admin_users.id"],
            ondelete="SET NULL (actor_id)",
            name="fk_audit_events_actor_same_tenant",
        ),
        CheckConstraint(
            "actor_type IN ('human', 'system', 'agent')",
            name="ck_audit_events_actor_type",
        ),
        Index("ix_audit_events_tenant_id", "tenant_id"),
        Index("ix_audit_events_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Monotonic insertion order, same rationale as approval_audit.seq.
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Null actor means the system, not a person.
    actor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    actor_type: Mapped[str] = mapped_column(String(20), nullable=False)
    action: Mapped[str] = mapped_column(String(60), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(40), nullable=False)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    entity_label: Mapped[str | None] = mapped_column(String(120))
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
