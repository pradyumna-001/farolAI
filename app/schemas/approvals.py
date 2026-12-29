"""Approvals queue schemas (issue #30)."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ApprovalRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    kind: str
    payload: dict[str, Any]
    status: str
    requested_by: uuid.UUID | None
    decided_by: uuid.UUID | None
    decided_at: datetime | None
    decision_note: str | None
    expires_at: datetime
    execution_status: str
    executed_at: datetime | None
    execution_result: dict[str, Any] | None
    execution_error: str | None
    notified_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ApprovalAuditRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    actor_id: uuid.UUID | None
    action: str
    detail: dict[str, Any]
    created_at: datetime


class ApprovalDetailRead(ApprovalRead):
    audit: list[ApprovalAuditRead]


class DecisionRequest(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


class NotifyStaleRead(BaseModel):
    notified: int
