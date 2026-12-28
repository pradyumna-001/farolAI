"""Claim schemas for the admin API."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ClaimRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    conversation_id: uuid.UUID | None
    client_id: uuid.UUID | None
    policy_id: uuid.UUID | None
    claim_type: str | None
    severity: str | None
    stage: str
    description: str | None
    location: str | None
    collected_info: dict[str, Any]
    protocol: str | None
    summary: str | None
    created_at: datetime
    updated_at: datetime

    @field_validator("collected_info")
    @classmethod
    def _hide_internal_keys(cls, value: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in value.items() if not k.startswith("_")}


class RelayRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
