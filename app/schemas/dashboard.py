"""Dashboard read API schemas (issue #29): the frontend contract.

All money is integer cents. All list endpoints return the same envelope:
``{items, total, limit, offset}``. Timestamps are timezone-aware ISO 8601.
The full contract with fixture examples lives in ``docs/dashboard-api.md``.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict

from app.schemas.claims import ClaimRead
from app.schemas.clients import ClientRead
from app.schemas.conversations import ConversationRead
from app.schemas.facts import FactRead
from app.schemas.policies import PolicyRead

T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int


class OverviewRead(BaseModel):
    competence: str
    clients_total: int
    policies_by_status: dict[str, int]
    claims_by_stage: dict[str, int]
    claims_active: int
    claims_escalated: int
    conversations_by_status: dict[str, int]
    commission_rows: int
    premium_cents: int
    commission_cents: int
    divergences: int
    invoices_by_status: dict[str, int]
    pending_approvals: int = 0
    llm_calls_30d: int
    llm_cost_cents_30d: Decimal


class InsurerCommissionsRead(BaseModel):
    insurer: str
    rows: int
    premium_cents: int
    commission_cents: int
    divergences: int


class DivergenceRead(BaseModel):
    commission_id: uuid.UUID
    insurer: str
    competence: str
    policy_id: uuid.UUID | None
    policy_number: str | None
    client_name: str | None
    premium_cents: int
    commission_cents: int
    reasons: list[str]


class CommissionsRead(BaseModel):
    competence: str
    insurers: list[InsurerCommissionsRead]
    total_premium_cents: int
    total_commission_cents: int
    divergences: Page[DivergenceRead]


class DashboardClientRead(ClientRead):
    policies_active: int
    claims_active: int
    last_conversation_at: datetime | None


class ClientFileRead(BaseModel):
    client: ClientRead
    policies: list[PolicyRead]
    claims: list[ClaimRead]
    conversations: list[ConversationRead]
    facts: list[FactRead]


class ChannelInstanceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    provider: str
    instance_name: str
    phone_number: str | None
    is_active: bool


class AgentLogRead(BaseModel):
    at: datetime
    source: str  # system_message | failed_message | failed_invoice
    kind: str
    detail: str | None


class AgentStatusRead(BaseModel):
    channels: list[ChannelInstanceRead]
    conversations_by_status: dict[str, int]
    pending_approvals: int = 0
    llm_calls_24h: int
    llm_cost_cents_24h: Decimal
    llm_calls_30d: int
    llm_cost_cents_30d: Decimal
    last_message_at: datetime | None
    last_llm_call_at: datetime | None
    recent_logs: list[AgentLogRead]
