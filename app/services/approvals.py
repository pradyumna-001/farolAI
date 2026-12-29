"""Approvals queue service (issue #30).

A producer enqueues a gated action instead of executing it; the broker
approves or rejects it from the dashboard. Approval records the decision
and its audit row first, then runs the kind's executor and records the
outcome separately, so an executor failure is visible as
``execution_status='failed'`` and never looks like success. Rejected and
expired approvals never execute.

Clock parameters (``now``) exist so tests can simulate time; production
callers omit them. There is no scheduler in the repository yet: expiry
is swept lazily on reads/decisions and stale notification is swept by
:func:`notify_stale_approvals` (exposed as an endpoint) until a worker
exists.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import (
    ApprovalAudit,
    ApprovalRequest,
    ChannelInstance,
    Claim,
    Client,
    Commission,
    Conversation,
    Invoice,
    Message,
)
from app.db.session import tenant_session
from app.services.channels import ChannelError, WhatsAppChannel
from app.services.invoicing import InvoiceError, InvoiceProvider

KINDS = ("invoice_issue", "claim_escalation", "daily_report")


class ApprovalNotFound(Exception):
    """No approval with this id in the caller's tenant (404)."""


class ApprovalConflict(Exception):
    """Approval already decided or expired (409)."""


class ApprovalExecutionError(Exception):
    """The approved action's executor failed; recorded, never hidden."""


@dataclass(frozen=True)
class ApprovalExecutors:
    invoice_provider: InvoiceProvider
    channel: WhatsAppChannel


def _audit(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    approval_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    action: str,
    detail: dict[str, Any] | None = None,
) -> None:
    session.add(
        ApprovalAudit(
            tenant_id=tenant_id,
            approval_id=approval_id,
            actor_id=actor_id,
            action=action,
            detail=detail or {},
        )
    )


def build_approval(
    tenant_id: uuid.UUID,
    kind: str,
    payload: dict[str, Any],
    requested_by: uuid.UUID | None,
    *,
    now: datetime | None = None,
    expires_at: datetime | None = None,
) -> ApprovalRequest:
    if kind not in KINDS:
        raise ValueError(f"unknown approval kind: {kind}")
    created = now or datetime.now(UTC)
    return ApprovalRequest(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        kind=kind,
        payload=payload,
        status="pending",
        requested_by=requested_by,
        expires_at=expires_at or created + timedelta(hours=get_settings().approval_expiry_hours),
        execution_status="not_executed",
        created_at=created,
        updated_at=created,
    )


async def add_approval(session: AsyncSession, approval: ApprovalRequest) -> ApprovalRequest:
    """Insert an approval + its created audit row in the caller's session.

    Producers that also write their own row (invoice issuance) use this so
    both commit or both roll back: no orphan pending_approval invoice
    without an approval to decide it.
    """
    session.add(approval)
    await session.flush()
    _audit(
        session,
        approval.tenant_id,
        approval.id,
        approval.requested_by,
        "created",
        {"kind": approval.kind},
    )
    await session.refresh(approval)
    session.expunge(approval)
    return approval


async def create_approval(
    tenant_id: uuid.UUID,
    kind: str,
    payload: dict[str, Any],
    requested_by: uuid.UUID | None,
    *,
    now: datetime | None = None,
    expires_at: datetime | None = None,
) -> ApprovalRequest:
    approval = build_approval(
        tenant_id, kind, payload, requested_by, now=now, expires_at=expires_at
    )
    async with tenant_session(tenant_id) as session:
        return await add_approval(session, approval)


async def expire_stale_approvals(tenant_id: uuid.UUID, *, now: datetime | None = None) -> int:
    """Pending approvals past expiry become expired; they never execute."""
    moment = now or datetime.now(UTC)
    async with tenant_session(tenant_id) as session:
        stale = list(
            await session.scalars(
                select(ApprovalRequest)
                .where(
                    ApprovalRequest.tenant_id == tenant_id,
                    ApprovalRequest.status == "pending",
                    ApprovalRequest.expires_at <= moment,
                )
                .with_for_update()
            )
        )
        for approval in stale:
            approval.status = "expired"
            approval.execution_status = "discarded"
            _audit(session, tenant_id, approval.id, None, "expired")
            _audit(session, tenant_id, approval.id, None, "discarded")
    return len(stale)


async def pending_count(tenant_id: uuid.UUID) -> int:
    await expire_stale_approvals(tenant_id)
    async with tenant_session(tenant_id) as session:
        count = await session.scalar(
            select(func.count(ApprovalRequest.id)).where(
                ApprovalRequest.tenant_id == tenant_id,
                ApprovalRequest.status == "pending",
            )
        )
    return int(count or 0)


async def _execute_invoice(
    tenant_id: uuid.UUID, payload: dict[str, Any], executors: ApprovalExecutors
) -> dict[str, Any]:
    invoice_id = uuid.UUID(str(payload["invoice_id"]))
    async with tenant_session(tenant_id) as session:
        invoice = await session.scalar(
            select(Invoice).where(Invoice.id == invoice_id, Invoice.tenant_id == tenant_id)
        )
        if invoice is None:
            raise ApprovalExecutionError("invoice not found")
        if invoice.status != "pending_approval":
            raise ApprovalExecutionError(f"invoice is {invoice.status}, not pending_approval")
        insurer, competence, amount = invoice.insurer, invoice.competence, invoice.amount_cents
    try:
        result = await executors.invoice_provider.issue(
            insurer=insurer, competence=competence, amount_cents=amount
        )
    except InvoiceError as exc:
        async with tenant_session(tenant_id) as session:
            await session.execute(
                update(Invoice)
                .where(Invoice.id == invoice_id, Invoice.tenant_id == tenant_id)
                .values(status="failed", detail=str(exc))
            )
        raise ApprovalExecutionError(str(exc)) from exc
    async with tenant_session(tenant_id) as session:
        await session.execute(
            update(Invoice)
            .where(Invoice.id == invoice_id, Invoice.tenant_id == tenant_id)
            .values(
                status="issued",
                provider_invoice_id=result.provider_invoice_id,
                detail=result.detail,
            )
        )
    return {"invoice_id": str(invoice_id), "provider_invoice_id": result.provider_invoice_id}


async def _execute_claim_escalation(
    tenant_id: uuid.UUID, payload: dict[str, Any], executors: ApprovalExecutors
) -> dict[str, Any]:
    del executors  # escalation is a state change; no outbound send here
    claim_id = uuid.UUID(str(payload["claim_id"]))
    async with tenant_session(tenant_id) as session:
        claim = await session.scalar(
            select(Claim).where(Claim.id == claim_id, Claim.tenant_id == tenant_id)
        )
        if claim is None:
            raise ApprovalExecutionError("claim not found")
        if claim.stage == "closed":
            raise ApprovalExecutionError("claim is already closed")
        claim.stage = "escalated"
        if claim.conversation_id is not None:
            await session.execute(
                update(Conversation)
                .where(
                    Conversation.id == claim.conversation_id,
                    Conversation.tenant_id == tenant_id,
                )
                .values(status="human", intent="claim")
            )
            session.add(
                Message(
                    tenant_id=tenant_id,
                    conversation_id=claim.conversation_id,
                    direction="system",
                    kind="claim",
                    body=f"claim:{claim.protocol}:escalated:approved",
                    status="recorded",
                )
            )
        protocol = claim.protocol
    return {"claim_id": str(claim_id), "protocol": protocol, "stage": "escalated"}


async def _send_to_broker(
    tenant_id: uuid.UUID, channel: WhatsAppChannel, text: str
) -> dict[str, Any]:
    number = get_settings().approval_notify_whatsapp_number.strip()
    if not number:
        raise ApprovalExecutionError("broker WhatsApp number is not configured")
    async with tenant_session(tenant_id) as session:
        instance = await session.scalar(
            select(ChannelInstance)
            .where(
                ChannelInstance.tenant_id == tenant_id,
                ChannelInstance.is_active.is_(True),
            )
            .order_by(ChannelInstance.created_at)
        )
        instance_name = instance.instance_name if instance else None
    if instance_name is None:
        raise ApprovalExecutionError("no active WhatsApp instance for this tenant")
    try:
        result = await channel.send_text(instance_name, number, text)
    except ChannelError as exc:
        raise ApprovalExecutionError(f"WhatsApp send failed: {exc}") from exc
    return {"instance_name": instance_name, "provider_message_id": result.provider_message_id}


async def _execute_daily_report(
    tenant_id: uuid.UUID, payload: dict[str, Any], executors: ApprovalExecutors
) -> dict[str, Any]:
    text = str(payload.get("text") or "")
    if not text:
        raise ApprovalExecutionError("daily report payload has no text")
    return await _send_to_broker(tenant_id, executors.channel, text)


_EXECUTORS = {
    "invoice_issue": _execute_invoice,
    "claim_escalation": _execute_claim_escalation,
    "daily_report": _execute_daily_report,
}


async def decide_approval(
    tenant_id: uuid.UUID,
    approval_id: uuid.UUID,
    actor_id: uuid.UUID,
    *,
    approve: bool,
    note: str | None,
    executors: ApprovalExecutors,
    now: datetime | None = None,
) -> ApprovalRequest:
    """Record the broker's decision; execute only on approve, only once."""
    moment = now or datetime.now(UTC)
    async with tenant_session(tenant_id) as session:
        approval = await session.scalar(
            select(ApprovalRequest)
            .where(
                ApprovalRequest.id == approval_id,
                ApprovalRequest.tenant_id == tenant_id,
            )
            .with_for_update()
        )
        if approval is None:
            raise ApprovalNotFound("approval not found")
        if approval.status == "pending" and approval.expires_at <= moment:
            approval.status = "expired"
            approval.execution_status = "discarded"
            _audit(session, tenant_id, approval.id, None, "expired")
            _audit(session, tenant_id, approval.id, None, "discarded")
            await session.flush()
            session.expunge(approval)
            expired = approval
        elif approval.status != "pending":
            raise ApprovalConflict(f"approval is already {approval.status}")
        else:
            expired = None
            approval.status = "approved" if approve else "rejected"
            approval.decided_by = actor_id
            approval.decided_at = moment
            approval.decision_note = note
            if not approve:
                approval.execution_status = "discarded"
            _audit(
                session,
                tenant_id,
                approval.id,
                actor_id,
                "approved" if approve else "rejected",
                {"note": note} if note else {},
            )
            if not approve:
                _audit(session, tenant_id, approval.id, actor_id, "discarded")
            await session.flush()
            await session.refresh(approval)
            session.expunge(approval)
    if expired is not None:
        raise ApprovalConflict("approval expired before decision")
    if not approve:
        return approval

    # Decision is committed; now execute and record the outcome.
    try:
        result = await _EXECUTORS[approval.kind](tenant_id, approval.payload, executors)
        error: str | None = None
    except Exception as exc:  # executor failure is data, not a crash
        result, error = {}, str(exc)
    async with tenant_session(tenant_id) as session:
        updated = await session.scalar(
            select(ApprovalRequest).where(
                ApprovalRequest.id == approval_id,
                ApprovalRequest.tenant_id == tenant_id,
            )
        )
        assert updated is not None
        updated.execution_status = "failed" if error else "executed"
        updated.executed_at = datetime.now(UTC)
        updated.execution_result = result or None
        updated.execution_error = error
        _audit(
            session,
            tenant_id,
            approval_id,
            actor_id,
            "execution_failed" if error else "executed",
            {"error": error} if error else result,
        )
        await session.flush()
        await session.refresh(updated)
        session.expunge(updated)
        return updated


async def build_daily_report_text(tenant_id: uuid.UUID, report_date: date) -> str:
    """Daily report body (end-user Portuguese) from the tenant's own KPIs."""
    competence = report_date.strftime("%Y-%m")
    async with tenant_session(tenant_id) as session:
        clients = await session.scalar(
            select(func.count(Client.id)).where(Client.tenant_id == tenant_id)
        )
        claims_active = await session.scalar(
            select(func.count(Claim.id)).where(
                Claim.tenant_id == tenant_id, Claim.stage != "closed"
            )
        )
        claims_escalated = await session.scalar(
            select(func.count(Claim.id)).where(
                Claim.tenant_id == tenant_id, Claim.stage == "escalated"
            )
        )
        commission = await session.scalar(
            select(func.coalesce(func.sum(Commission.commission_cents), 0)).where(
                Commission.tenant_id == tenant_id,
                Commission.competence == competence,
            )
        )
        pending = await session.scalar(
            select(func.count(ApprovalRequest.id)).where(
                ApprovalRequest.tenant_id == tenant_id,
                ApprovalRequest.status == "pending",
            )
        )
    commission_reais = (
        f"{int(commission or 0) / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    )
    return (
        f"Relatório diário Farol AI — {report_date.strftime('%d/%m/%Y')}\n"
        f"Clientes: {int(clients or 0)}\n"
        f"Sinistros ativos: {int(claims_active or 0)} "
        f"(escalados: {int(claims_escalated or 0)})\n"
        f"Comissões da competência {competence}: R$ {commission_reais}\n"
        f"Aprovações pendentes: {int(pending or 0)}"
    )


async def enqueue_daily_report(
    tenant_id: uuid.UUID,
    requested_by: uuid.UUID | None,
    *,
    report_date: date | None = None,
    now: datetime | None = None,
) -> ApprovalRequest:
    day = report_date or (now or datetime.now(UTC)).date()
    # One pending daily report per day: re-enqueueing returns the existing
    # approval instead of stacking duplicates for the broker to decide.
    async with tenant_session(tenant_id) as session:
        existing = await session.scalar(
            select(ApprovalRequest).where(
                ApprovalRequest.tenant_id == tenant_id,
                ApprovalRequest.kind == "daily_report",
                ApprovalRequest.status == "pending",
                ApprovalRequest.payload["report_date"].astext == day.isoformat(),
            )
        )
        if existing is not None:
            session.expunge(existing)
            return existing
    text = await build_daily_report_text(tenant_id, day)
    return await create_approval(
        tenant_id,
        "daily_report",
        {"report_date": day.isoformat(), "text": text},
        requested_by,
        now=now,
    )


async def notify_stale_approvals(
    tenant_id: uuid.UUID,
    channel: WhatsAppChannel,
    *,
    now: datetime | None = None,
) -> int:
    """WhatsApp-notify the broker once per approval waiting past threshold."""
    moment = now or datetime.now(UTC)
    await expire_stale_approvals(tenant_id, now=moment)
    threshold = moment - timedelta(hours=get_settings().approval_notify_after_hours)
    async with tenant_session(tenant_id) as session:
        stale = list(
            await session.scalars(
                select(ApprovalRequest)
                .where(
                    ApprovalRequest.tenant_id == tenant_id,
                    ApprovalRequest.status == "pending",
                    ApprovalRequest.notified_at.is_(None),
                    ApprovalRequest.created_at <= threshold,
                )
                .order_by(ApprovalRequest.created_at)
            )
        )
        pending = [(row.id, row.kind, row.created_at) for row in stale]
    notified = 0
    for approval_id, kind, created_at in pending:
        waiting_hours = max(0, int((moment - created_at).total_seconds() // 3600))
        text = (
            "Farol AI: uma aprovação está aguardando sua decisão "
            f"há {waiting_hours}h (tipo: {kind}). Abra o painel para aprovar ou rejeitar."
        )
        try:
            await _send_to_broker(tenant_id, channel, text)
        except ApprovalExecutionError:
            raise
        async with tenant_session(tenant_id) as session:
            await session.execute(
                update(ApprovalRequest)
                .where(
                    ApprovalRequest.id == approval_id,
                    ApprovalRequest.tenant_id == tenant_id,
                    ApprovalRequest.notified_at.is_(None),
                )
                .values(notified_at=moment)
            )
            _audit(session, tenant_id, approval_id, None, "notified")
        notified += 1
    return notified
