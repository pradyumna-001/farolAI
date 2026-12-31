"""Dashboard read API (issue #29): KPIs, commissions, claims, portfolio.

Read-only and tenant-scoped like the admin API: the tenant comes from the
signed token, every query filters by it, and the session runs under
row-level security with that tenant as context. A row from another tenant
is indistinguishable from a missing row (404 / empty list).

Commission divergences are defined from data that exists today (there is
no expected-commission model yet): a row diverges when it is not matched
to a policy (``unmatched_policy``), when its commission is not positive
(``nonpositive_commission``), or when its premium differs from the linked
policy's premium (``premium_mismatch``, both premiums > 0).
"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import ColumnElement, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_admin
from app.api.routes.admin import get_invoice_provider
from app.api.routes.webhooks import get_channel
from app.core.config import get_settings
from app.core.security import AdminContext
from app.db.models import (
    AdminUser,
    ApprovalAudit,
    ApprovalRequest,
    ChannelInstance,
    Claim,
    Client,
    ClientFact,
    Commission,
    Conversation,
    Invoice,
    LlmCall,
    Message,
    Policy,
    Tenant,
)
from app.db.session import tenant_session
from app.schemas.approvals import (
    ApprovalAuditRead,
    ApprovalDetailRead,
    ApprovalRead,
    DecisionRequest,
    NotifyStaleRead,
)
from app.schemas.claims import ClaimRead
from app.schemas.clients import ClientRead
from app.schemas.conversations import ConversationRead
from app.schemas.dashboard import (
    AgentLogRead,
    AgentStatusRead,
    ChannelInstanceRead,
    ClientFileRead,
    CommissionsRead,
    DashboardClientRead,
    DivergenceRead,
    InsurerCommissionsRead,
    OverviewRead,
    Page,
)
from app.schemas.facts import FactRead
from app.schemas.policies import PolicyRead
from app.schemas.settings_audit import (
    AuditItemRead,
    AuditPageRead,
    InsurerPortalsIntegrationDetail,
    IntegrationRead,
    InvoiceProviderIntegrationDetail,
    LlmIntegrationDetail,
    ProfileUpdateRequest,
    RetentionRead,
    SettingsRead,
    TeamMemberRead,
    TenantRead,
    WhatsAppIntegrationDetail,
)
from app.services.approvals import (
    ApprovalConflict,
    ApprovalExecutionError,
    ApprovalExecutors,
    ApprovalNotFound,
    decide_approval,
    enqueue_daily_report,
    expire_stale_approvals,
    notify_stale_approvals,
    pending_count,
)
from app.services.audit import (
    EXPORT_ROW_CAP,
    AuditFilters,
    AuditRow,
    audit_union,
    record_audit_event,
    render_audit_csv,
    retention_note,
    retention_years,
    row_from_mapping,
)
from app.services.channels import WhatsAppChannel
from app.services.invoicing import InvoiceProvider

router = APIRouter(prefix="/dashboard", tags=["dashboard"])

Admin = Annotated[AdminContext, Depends(get_current_admin)]
Limit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0)]
Competence = Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}$")]


def _competence(value: str | None) -> str:
    return value or datetime.now(UTC).strftime("%Y-%m")


async def _counts(
    session: AsyncSession, column: Any, tenant_column: Any, tenant_id: uuid.UUID
) -> dict[str, int]:
    rows = (
        await session.execute(
            select(column, func.count()).where(tenant_column == tenant_id).group_by(column)
        )
    ).all()
    return {str(row[0]): int(row[1]) for row in rows}


def _divergence_condition() -> ColumnElement[bool]:
    return or_(
        Commission.policy_id.is_(None),
        Commission.commission_cents <= 0,
        (Commission.premium_cents > 0)
        & (Policy.premium_cents > 0)
        & (Commission.premium_cents != Policy.premium_cents),
    )


async def _divergence_count(session: AsyncSession, tenant_id: uuid.UUID, competence: str) -> int:
    count = await session.scalar(
        select(func.count(Commission.id))
        .outerjoin(
            Policy,
            (Policy.tenant_id == Commission.tenant_id) & (Policy.id == Commission.policy_id),
        )
        .where(
            Commission.tenant_id == tenant_id,
            Commission.competence == competence,
            _divergence_condition(),
        )
    )
    return int(count or 0)


async def _llm_window(
    session: AsyncSession, tenant_id: uuid.UUID, since: datetime
) -> tuple[int, Decimal]:
    row = (
        await session.execute(
            select(
                func.count(LlmCall.id),
                func.coalesce(func.sum(LlmCall.cost_cents), 0),
            ).where(LlmCall.tenant_id == tenant_id, LlmCall.created_at >= since)
        )
    ).one()
    return int(row[0]), Decimal(row[1])


@router.get("/overview", response_model=OverviewRead)
async def overview(admin: Admin, competence: Competence = None) -> OverviewRead:
    period = _competence(competence)
    pending = await pending_count(admin.tenant_id)
    async with tenant_session(admin.tenant_id) as session:
        clients_total = await session.scalar(
            select(func.count(Client.id)).where(Client.tenant_id == admin.tenant_id)
        )
        policies = await _counts(session, Policy.status, Policy.tenant_id, admin.tenant_id)
        claims = await _counts(session, Claim.stage, Claim.tenant_id, admin.tenant_id)
        conversations = await _counts(
            session, Conversation.status, Conversation.tenant_id, admin.tenant_id
        )
        commission_row = (
            await session.execute(
                select(
                    func.count(Commission.id),
                    func.coalesce(func.sum(Commission.premium_cents), 0),
                    func.coalesce(func.sum(Commission.commission_cents), 0),
                ).where(
                    Commission.tenant_id == admin.tenant_id,
                    Commission.competence == period,
                )
            )
        ).one()
        invoices = await _counts(session, Invoice.status, Invoice.tenant_id, admin.tenant_id)
        divergences = await _divergence_count(session, admin.tenant_id, period)
        llm_calls, llm_cost = await _llm_window(
            session, admin.tenant_id, datetime.now(UTC) - timedelta(days=30)
        )
    return OverviewRead(
        competence=period,
        clients_total=int(clients_total or 0),
        policies_by_status=policies,
        claims_by_stage=claims,
        claims_active=sum(n for stage, n in claims.items() if stage != "closed"),
        claims_escalated=claims.get("escalated", 0),
        conversations_by_status=conversations,
        commission_rows=int(commission_row[0]),
        premium_cents=int(commission_row[1]),
        commission_cents=int(commission_row[2]),
        divergences=divergences,
        invoices_by_status=invoices,
        pending_approvals=pending,
        llm_calls_30d=llm_calls,
        llm_cost_cents_30d=llm_cost,
    )


@router.get("/commissions", response_model=CommissionsRead)
async def commissions(
    admin: Admin,
    competence: Competence = None,
    insurer: str | None = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> CommissionsRead:
    period = _competence(competence)
    async with tenant_session(admin.tenant_id) as session:
        insurer_query = (
            select(
                Commission.insurer,
                func.count(Commission.id),
                func.coalesce(func.sum(Commission.premium_cents), 0),
                func.coalesce(func.sum(Commission.commission_cents), 0),
            )
            .where(
                Commission.tenant_id == admin.tenant_id,
                Commission.competence == period,
            )
            .group_by(Commission.insurer)
            .order_by(Commission.insurer)
        )
        if insurer is not None:
            insurer_query = insurer_query.where(Commission.insurer == insurer)
        insurer_rows = (await session.execute(insurer_query)).all()

        divergence_base = (
            select(Commission, Policy.premium_cents)
            .outerjoin(
                Policy,
                (Policy.tenant_id == Commission.tenant_id) & (Policy.id == Commission.policy_id),
            )
            .where(
                Commission.tenant_id == admin.tenant_id,
                Commission.competence == period,
                _divergence_condition(),
            )
        )
        if insurer is not None:
            divergence_base = divergence_base.where(Commission.insurer == insurer)
        total = await session.scalar(select(func.count()).select_from(divergence_base.subquery()))
        divergence_rows = (
            await session.execute(
                divergence_base.order_by(Commission.created_at, Commission.id)
                .limit(limit)
                .offset(offset)
            )
        ).all()

        # Per-insurer divergence counts (same definition, same period).
        divergence_by_insurer = {
            str(row[0]): int(row[1])
            for row in (
                await session.execute(
                    select(Commission.insurer, func.count(Commission.id))
                    .outerjoin(
                        Policy,
                        (Policy.tenant_id == Commission.tenant_id)
                        & (Policy.id == Commission.policy_id),
                    )
                    .where(
                        Commission.tenant_id == admin.tenant_id,
                        Commission.competence == period,
                        _divergence_condition(),
                    )
                    .group_by(Commission.insurer)
                )
            ).all()
        }

    items: list[DivergenceRead] = []
    for commission, policy_premium in divergence_rows:
        reasons: list[str] = []
        if commission.policy_id is None:
            reasons.append("unmatched_policy")
        if commission.commission_cents <= 0:
            reasons.append("nonpositive_commission")
        if (
            policy_premium is not None
            and commission.premium_cents > 0
            and policy_premium > 0
            and commission.premium_cents != policy_premium
        ):
            reasons.append("premium_mismatch")
        items.append(
            DivergenceRead(
                commission_id=commission.id,
                insurer=commission.insurer,
                competence=commission.competence,
                policy_id=commission.policy_id,
                policy_number=commission.policy_number,
                client_name=commission.client_name,
                premium_cents=commission.premium_cents,
                commission_cents=commission.commission_cents,
                reasons=reasons,
            )
        )
    insurers = [
        InsurerCommissionsRead(
            insurer=str(row[0]),
            rows=int(row[1]),
            premium_cents=int(row[2]),
            commission_cents=int(row[3]),
            divergences=divergence_by_insurer.get(str(row[0]), 0),
        )
        for row in insurer_rows
    ]
    return CommissionsRead(
        competence=period,
        insurers=insurers,
        total_premium_cents=sum(item.premium_cents for item in insurers),
        total_commission_cents=sum(item.commission_cents for item in insurers),
        divergences=Page(items=items, total=int(total or 0), limit=limit, offset=offset),
    )


@router.get("/claims", response_model=Page[ClaimRead])
async def claims(
    admin: Admin,
    stage: str = Query(
        default="active",
        pattern="^(active|collecting|classified|open|escalated|closed)$",
    ),
    limit: Limit = 50,
    offset: Offset = 0,
) -> Page[ClaimRead]:
    async with tenant_session(admin.tenant_id) as session:
        query = select(Claim).where(Claim.tenant_id == admin.tenant_id)
        if stage == "active":
            query = query.where(Claim.stage != "closed")
        else:
            query = query.where(Claim.stage == stage)
        total = await session.scalar(select(func.count()).select_from(query.subquery()))
        rows = list(
            await session.scalars(
                query.order_by(Claim.created_at.desc(), Claim.id).limit(limit).offset(offset)
            )
        )
    return Page(
        items=[ClaimRead.model_validate(row) for row in rows],
        total=int(total or 0),
        limit=limit,
        offset=offset,
    )


@router.get("/clients", response_model=Page[DashboardClientRead])
async def clients(
    admin: Admin,
    search: str | None = Query(default=None, max_length=200),
    limit: Limit = 50,
    offset: Offset = 0,
) -> Page[DashboardClientRead]:
    # Aggregates are correlated subqueries: one query for the page,
    # never one query per client row.
    policies_active = (
        select(func.count(Policy.id))
        .where(
            Policy.tenant_id == admin.tenant_id,
            Policy.client_id == Client.id,
            Policy.status == "active",
        )
        .correlate(Client)
        .scalar_subquery()
    )
    claims_active = (
        select(func.count(Claim.id))
        .where(
            Claim.tenant_id == admin.tenant_id,
            Claim.client_id == Client.id,
            Claim.stage != "closed",
        )
        .correlate(Client)
        .scalar_subquery()
    )
    last_conversation = (
        select(func.max(Conversation.last_message_at))
        .where(
            Conversation.tenant_id == admin.tenant_id,
            Conversation.client_id == Client.id,
        )
        .correlate(Client)
        .scalar_subquery()
    )
    async with tenant_session(admin.tenant_id) as session:
        query = select(Client).where(Client.tenant_id == admin.tenant_id)
        if search:
            escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped}%"
            query = query.where(
                or_(
                    Client.name.ilike(pattern, escape="\\"),
                    Client.document.ilike(pattern, escape="\\"),
                    Client.email.ilike(pattern, escape="\\"),
                )
            )
        total = await session.scalar(select(func.count()).select_from(query.subquery()))
        rows = (
            await session.execute(
                query.add_columns(policies_active, claims_active, last_conversation)
                .order_by(Client.created_at, Client.id)
                .limit(limit)
                .offset(offset)
            )
        ).all()
    items = [
        DashboardClientRead(
            **ClientRead.model_validate(row[0]).model_dump(),
            policies_active=int(row[1] or 0),
            claims_active=int(row[2] or 0),
            last_conversation_at=row[3],
        )
        for row in rows
    ]
    return Page(items=items, total=int(total or 0), limit=limit, offset=offset)


@router.get("/clients/{client_id}", response_model=ClientFileRead)
async def client_file(
    client_id: uuid.UUID,
    admin: Admin,
    sublimit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ClientFileRead:
    async with tenant_session(admin.tenant_id) as session:
        client = await session.scalar(
            select(Client).where(Client.id == client_id, Client.tenant_id == admin.tenant_id)
        )
        if client is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="client not found")
        policies = list(
            await session.scalars(
                select(Policy)
                .where(Policy.tenant_id == admin.tenant_id, Policy.client_id == client_id)
                .order_by(Policy.created_at.desc(), Policy.id)
                .limit(sublimit)
            )
        )
        client_claims = list(
            await session.scalars(
                select(Claim)
                .where(Claim.tenant_id == admin.tenant_id, Claim.client_id == client_id)
                .order_by(Claim.created_at.desc(), Claim.id)
                .limit(sublimit)
            )
        )
        conversations = list(
            await session.scalars(
                select(Conversation)
                .where(
                    Conversation.tenant_id == admin.tenant_id,
                    Conversation.client_id == client_id,
                )
                .order_by(Conversation.last_message_at.desc().nulls_last())
                .limit(sublimit)
            )
        )
        facts = list(
            await session.scalars(
                select(ClientFact)
                .where(
                    ClientFact.tenant_id == admin.tenant_id,
                    ClientFact.client_id == client_id,
                )
                .order_by(ClientFact.created_at.desc(), ClientFact.id)
                .limit(sublimit)
            )
        )
    return ClientFileRead(
        client=ClientRead.model_validate(client),
        policies=[PolicyRead.model_validate(row) for row in policies],
        claims=[ClaimRead.model_validate(row) for row in client_claims],
        conversations=[ConversationRead.model_validate(row) for row in conversations],
        facts=[FactRead.model_validate(row) for row in facts],
    )


@router.get("/agent", response_model=AgentStatusRead)
async def agent_status(admin: Admin, limit: Limit = 50) -> AgentStatusRead:
    now = datetime.now(UTC)
    pending = await pending_count(admin.tenant_id)
    async with tenant_session(admin.tenant_id) as session:
        channels = list(
            await session.scalars(
                select(ChannelInstance)
                .where(ChannelInstance.tenant_id == admin.tenant_id)
                .order_by(ChannelInstance.created_at, ChannelInstance.id)
            )
        )
        conversations = await _counts(
            session, Conversation.status, Conversation.tenant_id, admin.tenant_id
        )
        calls_24h, cost_24h = await _llm_window(session, admin.tenant_id, now - timedelta(days=1))
        calls_30d, cost_30d = await _llm_window(session, admin.tenant_id, now - timedelta(days=30))
        last_message = await session.scalar(
            select(func.max(Message.created_at)).where(Message.tenant_id == admin.tenant_id)
        )
        last_llm = await session.scalar(
            select(func.max(LlmCall.created_at)).where(LlmCall.tenant_id == admin.tenant_id)
        )
        # Recent logs are derived from persisted events; there is no
        # separate log table. Each entry labels its source.
        system_messages = list(
            await session.scalars(
                select(Message)
                .where(
                    Message.tenant_id == admin.tenant_id,
                    or_(Message.direction == "system", Message.status == "failed"),
                )
                .order_by(Message.created_at.desc(), Message.id)
                .limit(limit)
            )
        )
        failed_invoices = list(
            await session.scalars(
                select(Invoice)
                .where(Invoice.tenant_id == admin.tenant_id, Invoice.status == "failed")
                .order_by(Invoice.created_at.desc(), Invoice.id)
                .limit(limit)
            )
        )
    logs = [
        AgentLogRead(
            at=message.created_at,
            source="failed_message" if message.status == "failed" else "system_message",
            kind=message.kind,
            detail=message.body,
        )
        for message in system_messages
    ] + [
        AgentLogRead(
            at=invoice.created_at,
            source="failed_invoice",
            kind="invoice",
            detail=invoice.detail,
        )
        for invoice in failed_invoices
    ]
    logs.sort(key=lambda entry: entry.at, reverse=True)
    return AgentStatusRead(
        channels=[ChannelInstanceRead.model_validate(row) for row in channels],
        conversations_by_status=conversations,
        pending_approvals=pending,
        llm_calls_24h=calls_24h,
        llm_cost_cents_24h=cost_24h,
        llm_calls_30d=calls_30d,
        llm_cost_cents_30d=cost_30d,
        last_message_at=last_message,
        last_llm_call_at=last_llm,
        recent_logs=logs[:limit],
    )


# --- Approvals queue (issue #30) -------------------------------------------
# NOTE: /approvals/daily-report and /approvals/notify-stale are declared
# before /approvals/{approval_id} so the literal paths win routing.


def _executors(
    provider: Annotated[InvoiceProvider, Depends(get_invoice_provider)],
    channel: Annotated[WhatsAppChannel, Depends(get_channel)],
) -> ApprovalExecutors:
    return ApprovalExecutors(invoice_provider=provider, channel=channel)


Executors = Annotated[ApprovalExecutors, Depends(_executors)]


@router.get("/approvals", response_model=Page[ApprovalRead])
async def list_approvals(
    admin: Admin,
    status_filter: str | None = Query(
        default=None, alias="status", pattern="^(pending|approved|rejected|expired)$"
    ),
    kind: str | None = Query(
        default=None, pattern="^(invoice_issue|claim_escalation|daily_report)$"
    ),
    limit: Limit = 50,
    offset: Offset = 0,
) -> Page[ApprovalRead]:
    await expire_stale_approvals(admin.tenant_id)
    async with tenant_session(admin.tenant_id) as session:
        query = select(ApprovalRequest).where(ApprovalRequest.tenant_id == admin.tenant_id)
        if status_filter is not None:
            query = query.where(ApprovalRequest.status == status_filter)
        if kind is not None:
            query = query.where(ApprovalRequest.kind == kind)
        total = await session.scalar(select(func.count()).select_from(query.subquery()))
        rows = list(
            await session.scalars(
                query.order_by(ApprovalRequest.created_at.desc(), ApprovalRequest.id)
                .limit(limit)
                .offset(offset)
            )
        )
    return Page(
        items=[ApprovalRead.model_validate(row) for row in rows],
        total=int(total or 0),
        limit=limit,
        offset=offset,
    )


@router.post(
    "/approvals/daily-report",
    response_model=ApprovalRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_daily_report_approval(admin: Admin) -> ApprovalRequest:
    """Enqueue today's daily report for broker approval before sending."""
    return await enqueue_daily_report(admin.tenant_id, admin.admin_id)


@router.post("/approvals/notify-stale", response_model=NotifyStaleRead)
async def notify_stale(
    admin: Admin,
    channel: Annotated[WhatsAppChannel, Depends(get_channel)],
) -> NotifyStaleRead:
    """Sweep: WhatsApp-notify the broker about long-waiting approvals."""
    try:
        notified = await notify_stale_approvals(admin.tenant_id, channel)
    except ApprovalExecutionError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from None
    return NotifyStaleRead(notified=notified)


@router.get("/approvals/{approval_id}", response_model=ApprovalDetailRead)
async def get_approval(approval_id: uuid.UUID, admin: Admin) -> ApprovalDetailRead:
    await expire_stale_approvals(admin.tenant_id)
    async with tenant_session(admin.tenant_id) as session:
        approval = await session.scalar(
            select(ApprovalRequest).where(
                ApprovalRequest.id == approval_id,
                ApprovalRequest.tenant_id == admin.tenant_id,
            )
        )
        if approval is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="approval not found")
        audit = list(
            await session.scalars(
                select(ApprovalAudit)
                .where(
                    ApprovalAudit.tenant_id == admin.tenant_id,
                    ApprovalAudit.approval_id == approval_id,
                )
                .order_by(ApprovalAudit.seq)
            )
        )
    return ApprovalDetailRead(
        **ApprovalRead.model_validate(approval).model_dump(),
        audit=[ApprovalAuditRead.model_validate(row) for row in audit],
    )


async def _decide(
    approval_id: uuid.UUID,
    payload: DecisionRequest,
    admin: Admin,
    executors: ApprovalExecutors,
    *,
    approve: bool,
) -> ApprovalRequest:
    try:
        return await decide_approval(
            admin.tenant_id,
            approval_id,
            admin.admin_id,
            approve=approve,
            note=payload.note,
            executors=executors,
        )
    except ApprovalNotFound:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="approval not found"
        ) from None
    except ApprovalConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None


@router.post("/approvals/{approval_id}/approve", response_model=ApprovalRead)
async def approve_approval(
    approval_id: uuid.UUID,
    payload: DecisionRequest,
    admin: Admin,
    executors: Executors,
) -> ApprovalRequest:
    return await _decide(approval_id, payload, admin, executors, approve=True)


@router.post("/approvals/{approval_id}/reject", response_model=ApprovalRead)
async def reject_approval(
    approval_id: uuid.UUID,
    payload: DecisionRequest,
    admin: Admin,
    executors: Executors,
) -> ApprovalRequest:
    return await _decide(approval_id, payload, admin, executors, approve=False)


# --- Settings + audit trail ------------------------------------------------
# Integration entries report configured state only; secret values from the
# environment are never serialized, only whether they are present.


def _retention() -> RetentionRead:
    years = retention_years()
    return RetentionRead(years=years, note=retention_note(years))


@router.get("/settings", response_model=SettingsRead)
async def dashboard_settings(admin: Admin) -> SettingsRead:
    settings = get_settings()
    async with tenant_session(admin.tenant_id) as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.id == admin.tenant_id))
        if tenant is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="tenant not found")
        # Prefer the most recent active instance; fall back to the most
        # recent instance at all so the screen can show what exists.
        instance = await session.scalar(
            select(ChannelInstance)
            .where(ChannelInstance.tenant_id == admin.tenant_id)
            .order_by(
                ChannelInstance.is_active.desc(),
                ChannelInstance.created_at.desc(),
                ChannelInstance.id.desc(),
            )
            .limit(1)
        )
        # Explicit columns only: the app role's grant on admin_users
        # excludes password_hash, so the entity must not be selected.
        team_rows = (
            await session.execute(
                select(
                    AdminUser.id,
                    AdminUser.email,
                    AdminUser.is_active,
                    AdminUser.created_at,
                )
                .where(AdminUser.tenant_id == admin.tenant_id)
                .order_by(AdminUser.created_at, AdminUser.id)
            )
        ).all()

    whatsapp_key = bool(settings.evolution_api_key.strip())
    focus_token = bool(settings.focus_nfe_token.strip())
    llm_key = bool(settings.llm_api_key.strip())
    llm_model = settings.llm_model.strip() or None
    integrations = [
        IntegrationRead(
            key="whatsapp",
            configured=bool(instance is not None and instance.is_active and whatsapp_key),
            credentials_configured=whatsapp_key,
            detail=(
                WhatsAppIntegrationDetail(
                    provider=instance.provider,
                    instance_name=instance.instance_name,
                    phone_number=instance.phone_number,
                    is_active=instance.is_active,
                )
                if instance is not None
                else None
            ),
        ),
        IntegrationRead(
            key="invoice_provider",
            configured=focus_token,
            credentials_configured=focus_token,
            detail=InvoiceProviderIntegrationDetail(
                provider="focus_nfe",
                environment=(
                    "sandbox"
                    if "homologacao" in settings.focus_nfe_base_url.lower()
                    else "production"
                ),
                taker_document_configured=bool(settings.invoice_taker_document.strip()),
            ),
        ),
        IntegrationRead(
            key="llm",
            configured=bool(llm_key and llm_model),
            credentials_configured=llm_key,
            detail=LlmIntegrationDetail(model=llm_model),
        ),
        # Insurer portals: ADR-004 is a spike and there is no persisted
        # credential store yet, so this is honestly always unconfigured.
        IntegrationRead(
            key="insurer_portals",
            configured=False,
            credentials_configured=False,
            detail=InsurerPortalsIntegrationDetail(stored_credentials=0),
        ),
    ]
    return SettingsRead(
        tenant=TenantRead.model_validate(tenant),
        integrations=integrations,
        team=[
            TeamMemberRead(
                id=row.id, email=row.email, is_active=row.is_active, created_at=row.created_at
            )
            for row in team_rows
        ],
        retention=_retention(),
    )


@router.patch("/settings/profile", response_model=TenantRead)
async def update_profile(payload: ProfileUpdateRequest, admin: Admin) -> TenantRead:
    """Rename the brokerage. The slug is immutable; the change is audited."""
    async with tenant_session(admin.tenant_id) as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.id == admin.tenant_id))
        if tenant is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="tenant not found")
        previous_name = tenant.name
        # Raw UPDATE of name/updated_at only: the app role holds a
        # column-level UPDATE grant on tenants and nothing more.
        row = (
            await session.execute(
                text(
                    "UPDATE tenants SET name = :name, updated_at = now() "
                    "WHERE id = :id "
                    "RETURNING id, name, slug, created_at, updated_at"
                ),
                {"name": payload.name, "id": admin.tenant_id},
            )
        ).one()
        await record_audit_event(
            session,
            tenant_id=admin.tenant_id,
            actor_id=admin.admin_id,
            actor_type="human",
            action="tenant_profile_updated",
            entity_type="tenant",
            entity_id=admin.tenant_id,
            entity_label=payload.name,
            detail={"name": payload.name, "previous_name": previous_name},
        )
    return TenantRead(
        id=row.id,
        name=row.name,
        slug=row.slug,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _audit_item(row: AuditRow) -> AuditItemRead:
    return AuditItemRead(
        id=row.id,
        at=row.at,
        actor_type=row.actor_type,
        actor_id=row.actor_id,
        actor_email=row.actor_email,
        action=row.action,
        entity_type=row.entity_type,
        entity_id=row.entity_id,
        entity_label=row.entity_label,
        detail=row.detail,
    )


@router.get("/audit", response_model=AuditPageRead)
async def list_audit(
    admin: Admin,
    action: str | None = Query(default=None, max_length=60),
    entity_type: str | None = Query(default=None, max_length=40),
    actor_type: str | None = Query(default=None, pattern="^(human|system)$"),
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> AuditPageRead:
    """Unified audit trail (approval_audit + audit_events), newest first.

    ``date_from``/``date_to`` are inclusive ISO 8601 bounds; naive values
    are read as UTC.
    """
    filters = AuditFilters(
        action=action,
        entity_type=entity_type,
        actor_type=actor_type,
        date_from=date_from,
        date_to=date_to,
    )
    async with tenant_session(admin.tenant_id) as session:
        query = audit_union(admin.tenant_id, filters)
        total = await session.scalar(select(func.count()).select_from(query.subquery()))
        rows = (await session.execute(query.limit(limit).offset(offset))).all()
    return AuditPageRead(
        items=[_audit_item(row_from_mapping(row)) for row in rows],
        total=int(total or 0),
        limit=limit,
        offset=offset,
        retention=_retention(),
    )


@router.get("/audit/export")
async def export_audit(
    admin: Admin,
    action: str | None = Query(default=None, max_length=60),
    entity_type: str | None = Query(default=None, max_length=40),
    actor_type: str | None = Query(default=None, pattern="^(human|system)$"),
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> Response:
    """CSV export of the filtered trail, newest first, capped rows.

    The export itself is audited before the file is generated, so the
    ``audit_exported`` event is part of the export whenever the filters
    match it.
    """
    filters = AuditFilters(
        action=action,
        entity_type=entity_type,
        actor_type=actor_type,
        date_from=date_from,
        date_to=date_to,
    )
    async with tenant_session(admin.tenant_id) as session:
        await record_audit_event(
            session,
            tenant_id=admin.tenant_id,
            actor_id=admin.admin_id,
            actor_type="human",
            action="audit_exported",
            entity_type="audit_export",
            detail={"filters": filters.as_detail()},
        )
        # One extra row tells us whether the cap truncated the export;
        # that fact rides in a header, never silently dropped.
        rows = (
            await session.execute(audit_union(admin.tenant_id, filters).limit(EXPORT_ROW_CAP + 1))
        ).all()
    truncated = len(rows) > EXPORT_ROW_CAP
    return Response(
        content=render_audit_csv([row_from_mapping(row) for row in rows[:EXPORT_ROW_CAP]]),
        media_type="text/csv",
        headers={
            "Content-Disposition": 'attachment; filename="audit-export.csv"',
            "X-Audit-Export-Truncated": "true" if truncated else "false",
        },
    )
