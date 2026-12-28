"""Client schemas for the admin API."""

import re
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _normalize_document(value: str | None) -> str | None:
    if value is None:
        return None
    digits = re.sub(r"\D", "", value)
    if not digits:
        return None
    if len(digits) not in (11, 14):  # CPF / CNPJ
        raise ValueError("document must be a CPF (11 digits) or CNPJ (14 digits)")
    return digits


def _normalize_email(value: str | None) -> str | None:
    if value is None:
        return None
    email = value.strip().lower()
    if not email:
        return None
    local, separator, domain = email.partition("@")
    if not separator or not local or "." not in domain:
        raise ValueError("invalid email address")
    return email


class _ClientFields(BaseModel):
    @field_validator("document", check_fields=False)
    @classmethod
    def _validate_document(cls, value: str | None) -> str | None:
        return _normalize_document(value)

    @field_validator("email", check_fields=False)
    @classmethod
    def _validate_email(cls, value: str | None) -> str | None:
        return _normalize_email(value)


class ClientCreate(_ClientFields):
    name: str = Field(min_length=1, max_length=200)
    document: str | None = None
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=32)


class ClientUpdate(_ClientFields):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    document: str | None = None
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=32)


class ClientRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    name: str
    document: str | None
    email: str | None
    phone: str | None
    created_at: datetime
    updated_at: datetime
