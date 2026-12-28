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

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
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
