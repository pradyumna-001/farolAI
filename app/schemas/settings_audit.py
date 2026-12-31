"""Settings + audit schemas (dashboard settings/audit screens).

Integration entries report configured state only: no secret value ever
appears in these payloads, only ``configured`` /
``credentials_configured`` booleans and non-secret detail. The contract
with fixture examples lives in ``docs/dashboard-api.md``.
"""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator


class TenantRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    created_at: datetime
    updated_at: datetime


class WhatsAppIntegrationDetail(BaseModel):
    provider: str
    instance_name: str
    phone_number: str | None
    is_active: bool


class InvoiceProviderIntegrationDetail(BaseModel):
    provider: Literal["focus_nfe"]
    environment: Literal["sandbox", "production"]
    taker_document_configured: bool


class LlmIntegrationDetail(BaseModel):
    model: str | None


class InsurerPortalsIntegrationDetail(BaseModel):
    stored_credentials: int


IntegrationDetail = (
    WhatsAppIntegrationDetail
    | InvoiceProviderIntegrationDetail
    | LlmIntegrationDetail
    | InsurerPortalsIntegrationDetail
)


class IntegrationRead(BaseModel):
    key: Literal["whatsapp", "invoice_provider", "llm", "insurer_portals"]
    configured: bool
    credentials_configured: bool
    detail: IntegrationDetail | None


class TeamMemberRead(BaseModel):
    id: uuid.UUID
    email: str
    is_active: bool
    created_at: datetime


class RetentionRead(BaseModel):
    years: int
    # End-user-facing policy note (pt-BR). Policy only: no deletion or
    # legal-hold job enforces it yet (issue #40).
    note: str


class SettingsRead(BaseModel):
    tenant: TenantRead
    integrations: list[IntegrationRead]
    team: list[TeamMemberRead]
    retention: RetentionRead


class ProfileUpdateRequest(BaseModel):
    name: str

    @field_validator("name")
    @classmethod
    def _trimmed_name(cls, value: str) -> str:
        trimmed = value.strip()
        if not 1 <= len(trimmed) <= 200:
            raise ValueError("name must have between 1 and 200 characters after trimming")
        return trimmed


class AuditItemRead(BaseModel):
    id: uuid.UUID
    at: datetime
    actor_type: str  # human | system | agent
    actor_id: uuid.UUID | None
    actor_email: str | None
    action: str
    entity_type: str
    entity_id: uuid.UUID | None
    entity_label: str | None
    detail: dict[str, Any]


class AuditPageRead(BaseModel):
    items: list[AuditItemRead]
    total: int
    limit: int
    offset: int
    retention: RetentionRead
