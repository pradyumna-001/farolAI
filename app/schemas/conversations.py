"""Conversation schemas for the admin API."""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class ConversationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    channel: str
    contact_id: str
    contact_name: str | None
    client_id: uuid.UUID | None
    status: str
    intent: str | None
    last_message_at: datetime | None
    created_at: datetime
    updated_at: datetime


class LlmCostRead(BaseModel):
    conversation_id: uuid.UUID
    calls: int
    prompt_tokens: int
    completion_tokens: int
    cost_cents: Decimal
