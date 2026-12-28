"""Client fact schemas for the admin API."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class FactCreate(BaseModel):
    kind: Literal["preference", "profile", "policy", "claim", "note"] = "note"
    fact: str = Field(min_length=1, max_length=500)


class FactRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    client_id: uuid.UUID
    conversation_id: uuid.UUID | None
    kind: str
    fact: str
    source: str
    created_at: datetime
    updated_at: datetime
