"""Invoice schemas for the admin API."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class InvoiceCreate(BaseModel):
    insurer: str = Field(min_length=1, max_length=200)
    competence: str = Field(pattern=r"^\d{4}-\d{2}$")


class InvoiceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    insurer: str
    competence: str
    amount_cents: int
    status: str
    provider: str
    provider_invoice_id: str | None
    detail: str | None
    created_at: datetime
    updated_at: datetime
