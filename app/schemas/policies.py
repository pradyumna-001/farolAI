"""Policy schemas for the admin API."""

import uuid
from datetime import date, datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

PolicyStatus = Literal["pending", "active", "expired", "cancelled"]


class PolicyCreate(BaseModel):
    client_id: uuid.UUID
    insurer: str = Field(min_length=1, max_length=200)
    policy_number: str = Field(min_length=1, max_length=80)
    product: str = Field(min_length=1, max_length=120)
    status: PolicyStatus = "pending"
    starts_on: date | None = None
    ends_on: date | None = None
    premium_cents: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _dates_in_order(self) -> Self:
        if self.starts_on and self.ends_on and self.ends_on < self.starts_on:
            raise ValueError("ends_on must be on or after starts_on")
        return self


class PolicyUpdate(BaseModel):
    client_id: uuid.UUID | None = None
    insurer: str | None = Field(default=None, min_length=1, max_length=200)
    policy_number: str | None = Field(default=None, min_length=1, max_length=80)
    product: str | None = Field(default=None, min_length=1, max_length=120)
    status: PolicyStatus | None = None
    starts_on: date | None = None
    ends_on: date | None = None
    premium_cents: int | None = Field(default=None, ge=0)


class PolicyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    client_id: uuid.UUID
    insurer: str
    policy_number: str
    product: str
    status: str
    starts_on: date | None
    ends_on: date | None
    premium_cents: int
    created_at: datetime
    updated_at: datetime
