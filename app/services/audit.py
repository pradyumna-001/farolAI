"""Unified audit trail: approval_audit + audit_events, CSV export.

The approvals queue keeps its own append-only ``approval_audit`` table;
dashboard actions outside it (settings changes, audit exports) land in
``audit_events``. The audit API reads the union, normalized to one row
shape, newest first. Both tables are append-only for the application
role (SELECT + INSERT grants only) and row-level-security scoped.

Retention is a declared policy (``AUDIT_RETENTION_YEARS``, default 5):
the note shown to the broker states the policy, but no deletion or
legal-hold job enforces it yet (issue #40).
"""

import csv
import hashlib
import io
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import Select, case, literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.core.config import get_settings
from app.db.models import AdminUser, ApprovalAudit, ApprovalRequest, AuditEvent

EXPORT_ROW_CAP = 10_000

CSV_COLUMNS = (
    "at",
    "actor_type",
    "actor_email",
    "action",
    "entity_type",
    "entity_id",
    "entity_label",
    "detail",
    "row_hash",
)

# Canonical field separator for row_hash (unit separator: never appears
# in the field values themselves in practice).
_HASH_SEPARATOR = "\x1f"


@dataclass(frozen=True)
class AuditFilters:
    action: str | None = None
    entity_type: str | None = None
    actor_type: str | None = None  # human | system
    date_from: datetime | None = None
    date_to: datetime | None = None

    def as_detail(self) -> dict[str, str]:
        """Non-empty filters, for the audit_exported event detail."""
        detail: dict[str, str] = {}
        if self.action is not None:
            detail["action"] = self.action
        if self.entity_type is not None:
            detail["entity_type"] = self.entity_type
        if self.actor_type is not None:
            detail["actor_type"] = self.actor_type
        if self.date_from is not None:
            detail["date_from"] = self.date_from.isoformat()
        if self.date_to is not None:
            detail["date_to"] = self.date_to.isoformat()
        return detail


@dataclass(frozen=True)
class AuditRow:
    id: uuid.UUID
    at: datetime
    actor_type: str
    actor_id: uuid.UUID | None
    actor_email: str | None
    action: str
    entity_type: str
    entity_id: uuid.UUID | None
    entity_label: str | None
    detail: dict[str, Any]


def retention_years() -> int:
    return get_settings().audit_retention_years


def retention_note(years: int) -> str:
    """End-user-facing retention policy note (pt-BR)."""
    unit = "ano" if years == 1 else "anos"
    return (
        f"Registros de auditoria mantidos por {years} {unit}; "
        "trilha append-only (somente inclusão, sem edição ou exclusão "
        "pela aplicação)."
    )


async def record_audit_event(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    actor_type: str,
    action: str,
    entity_type: str,
    entity_id: uuid.UUID | None = None,
    entity_label: str | None = None,
    detail: dict[str, Any] | None = None,
) -> AuditEvent:
    """Append one event inside the caller's transaction."""
    event = AuditEvent(
        tenant_id=tenant_id,
        actor_id=actor_id,
        actor_type=actor_type,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        entity_label=entity_label[:120] if entity_label is not None else None,
        detail=detail or {},
    )
    session.add(event)
    await session.flush()
    return event


def _aware(value: datetime | None) -> datetime | None:
    """Naive filter bounds are read as UTC, never as server-local time."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _approval_branch(tenant_id: uuid.UUID, filters: AuditFilters) -> Select[tuple[Any, ...]]:
    # admin_users is joined by explicit columns only: the application
    # role has a column-level grant that excludes password_hash, so the
    # ORM entity must never be selected here.
    query = (
        select(
            ApprovalAudit.id.label("id"),
            ApprovalAudit.created_at.label("at"),
            case(
                (ApprovalAudit.actor_id.is_not(None), literal("human")),
                else_=literal("system"),
            ).label("actor_type"),
            ApprovalAudit.actor_id.label("actor_id"),
            AdminUser.email.label("actor_email"),
            ApprovalAudit.action.label("action"),
            literal("approval").label("entity_type"),
            ApprovalAudit.approval_id.label("entity_id"),
            ApprovalRequest.kind.label("entity_label"),
            ApprovalAudit.detail.label("detail"),
            ApprovalAudit.seq.label("seq"),
        )
        .join(
            ApprovalRequest,
            (ApprovalRequest.tenant_id == ApprovalAudit.tenant_id)
            & (ApprovalRequest.id == ApprovalAudit.approval_id),
        )
        .outerjoin(
            AdminUser,
            (AdminUser.tenant_id == ApprovalAudit.tenant_id)
            & (AdminUser.id == ApprovalAudit.actor_id),
        )
        .where(ApprovalAudit.tenant_id == tenant_id)
    )
    if filters.action is not None:
        query = query.where(ApprovalAudit.action == filters.action)
    if filters.actor_type == "human":
        query = query.where(ApprovalAudit.actor_id.is_not(None))
    elif filters.actor_type == "system":
        query = query.where(ApprovalAudit.actor_id.is_(None))
    date_from, date_to = _aware(filters.date_from), _aware(filters.date_to)
    if date_from is not None:
        query = query.where(ApprovalAudit.created_at >= date_from)
    if date_to is not None:
        query = query.where(ApprovalAudit.created_at <= date_to)
    return cast("Select[tuple[Any, ...]]", query)


def _event_branch(tenant_id: uuid.UUID, filters: AuditFilters) -> Select[tuple[Any, ...]]:
    query = (
        select(
            AuditEvent.id.label("id"),
            AuditEvent.created_at.label("at"),
            AuditEvent.actor_type.label("actor_type"),
            AuditEvent.actor_id.label("actor_id"),
            AdminUser.email.label("actor_email"),
            AuditEvent.action.label("action"),
            AuditEvent.entity_type.label("entity_type"),
            AuditEvent.entity_id.label("entity_id"),
            AuditEvent.entity_label.label("entity_label"),
            AuditEvent.detail.label("detail"),
            AuditEvent.seq.label("seq"),
        )
        .outerjoin(
            AdminUser,
            (AdminUser.tenant_id == AuditEvent.tenant_id) & (AdminUser.id == AuditEvent.actor_id),
        )
        .where(AuditEvent.tenant_id == tenant_id)
    )
    if filters.action is not None:
        query = query.where(AuditEvent.action == filters.action)
    if filters.entity_type is not None:
        query = query.where(AuditEvent.entity_type == filters.entity_type)
    if filters.actor_type is not None:
        query = query.where(AuditEvent.actor_type == filters.actor_type)
    date_from, date_to = _aware(filters.date_from), _aware(filters.date_to)
    if date_from is not None:
        query = query.where(AuditEvent.created_at >= date_from)
    if date_to is not None:
        query = query.where(AuditEvent.created_at <= date_to)
    return cast("Select[tuple[Any, ...]]", query)


def audit_union(tenant_id: uuid.UUID, filters: AuditFilters) -> Select[tuple[Any, ...]]:
    """Normalized union of both trails, newest first when ordered.

    ``seq`` rides along as a deterministic tiebreaker only (rows written
    in one transaction share ``created_at``); it is not part of the API
    row shape.
    """
    branches: list[Select[tuple[Any, ...]]] = []
    if filters.entity_type is None or filters.entity_type == "approval":
        branches.append(_approval_branch(tenant_id, filters))
    if filters.entity_type != "approval":
        branches.append(_event_branch(tenant_id, filters))
    combined = union_all(*branches) if len(branches) > 1 else branches[0]
    subquery = combined.subquery()
    order: list[ColumnElement[Any]] = [
        subquery.c.at.desc(),
        subquery.c.seq.desc(),
        subquery.c.id.desc(),
    ]
    return select(subquery).order_by(*order)


def row_from_mapping(row: Any) -> AuditRow:
    detail = row.detail if isinstance(row.detail, dict) else {}
    return AuditRow(
        id=row.id,
        at=row.at,
        actor_type=str(row.actor_type),
        actor_id=row.actor_id,
        actor_email=row.actor_email,
        action=str(row.action),
        entity_type=str(row.entity_type),
        entity_id=row.entity_id,
        entity_label=row.entity_label,
        detail=detail,
    )


def _compact_detail(detail: dict[str, Any]) -> str:
    return json.dumps(detail, separators=(",", ":"), sort_keys=True, ensure_ascii=False)


def row_hash(row: AuditRow) -> str:
    """sha256 hex over the row's canonical fields.

    Canonical form: at (ISO 8601), actor_type, actor_email, action,
    entity_type, entity_id, entity_label and detail (compact JSON with
    sorted keys), empty string for nulls, joined by the unit separator
    U+001F, UTF-8 encoded. Computed over raw values, before the
    CSV-injection prefix is applied to cells.
    """
    fields = [
        row.at.isoformat(),
        row.actor_type,
        row.actor_email or "",
        row.action,
        row.entity_type,
        str(row.entity_id) if row.entity_id is not None else "",
        row.entity_label or "",
        _compact_detail(row.detail),
    ]
    return hashlib.sha256(_HASH_SEPARATOR.join(fields).encode("utf-8")).hexdigest()


def _csv_safe(value: str) -> str:
    """Neutralize spreadsheet formula injection (=, +, -, @ prefixes)."""
    if value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def render_audit_csv(rows: list[AuditRow]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        writer.writerow(
            [
                _csv_safe(row.at.isoformat()),
                _csv_safe(row.actor_type),
                _csv_safe(row.actor_email or ""),
                _csv_safe(row.action),
                _csv_safe(row.entity_type),
                _csv_safe(str(row.entity_id) if row.entity_id is not None else ""),
                _csv_safe(row.entity_label or ""),
                _csv_safe(_compact_detail(row.detail)),
                row_hash(row),
            ]
        )
    return buffer.getvalue()
