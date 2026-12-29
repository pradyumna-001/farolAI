"""Admin CRUD for clients and policies.

Tenant isolation is enforced twice: every query filters by the tenant
from the signed token (defense in depth) and the session runs under
row-level security with that tenant as the transaction context, so a
missing filter still cannot leak another brokerage's rows. A row from
another tenant is indistinguishable from a missing row: 404.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_admin
from app.api.routes.webhooks import get_channel
from app.core.security import AdminContext
from app.db.models import (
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
)
from app.db.session import tenant_session
from app.graph.claims import run_claim_turn
from app.schemas.approvals import ApprovalRead
from app.schemas.claims import ClaimRead, RelayRequest
from app.schemas.clients import ClientCreate, ClientRead, ClientUpdate
from app.schemas.conversations import ConversationRead, LlmCostRead
from app.schemas.facts import FactCreate, FactRead
from app.schemas.invoices import InvoiceCreate, InvoiceRead
from app.schemas.policies import PolicyCreate, PolicyRead, PolicyUpdate
from app.services.approvals import add_approval, build_approval, create_approval
from app.services.channels import ChannelError, WhatsAppChannel
from app.services.commissions import import_commissions_csv
from app.services.invoicing import (
    FocusNfeProvider,
    InvoiceProvider,
)
from app.services.memory import remember_fact

router = APIRouter(prefix="/admin", tags=["admin"])

Admin = Annotated[AdminContext, Depends(get_current_admin)]
Limit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0)]


def _not_found(resource: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{resource} not found")


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


async def _get_client(session: AsyncSession, tenant_id: uuid.UUID, client_id: uuid.UUID) -> Client:
    client = await session.scalar(
        select(Client).where(Client.id == client_id, Client.tenant_id == tenant_id)
    )
    if client is None:
        raise _not_found("client")
    return client


async def _get_policy(session: AsyncSession, tenant_id: uuid.UUID, policy_id: uuid.UUID) -> Policy:
    policy = await session.scalar(
        select(Policy).where(Policy.id == policy_id, Policy.tenant_id == tenant_id)
    )
    if policy is None:
        raise _not_found("policy")
    return policy


@router.post("/clients", response_model=ClientRead, status_code=status.HTTP_201_CREATED)
async def create_client(payload: ClientCreate, admin: Admin) -> Client:
    async with tenant_session(admin.tenant_id) as session:
        client = Client(tenant_id=admin.tenant_id, **payload.model_dump())
        session.add(client)
        try:
            await session.flush()
        except IntegrityError:
            raise _conflict("a client with this document already exists") from None
        await session.refresh(client)
        return client


@router.get("/clients", response_model=list[ClientRead])
async def list_clients(admin: Admin, limit: Limit = 50, offset: Offset = 0) -> list[Client]:
    async with tenant_session(admin.tenant_id) as session:
        result = await session.scalars(
            select(Client)
            .where(Client.tenant_id == admin.tenant_id)
            .order_by(Client.created_at, Client.id)
            .limit(limit)
            .offset(offset)
        )
        return list(result)


@router.get("/clients/{client_id}", response_model=ClientRead)
async def get_client(client_id: uuid.UUID, admin: Admin) -> Client:
    async with tenant_session(admin.tenant_id) as session:
        return await _get_client(session, admin.tenant_id, client_id)


@router.patch("/clients/{client_id}", response_model=ClientRead)
async def update_client(client_id: uuid.UUID, payload: ClientUpdate, admin: Admin) -> Client:
    async with tenant_session(admin.tenant_id) as session:
        client = await _get_client(session, admin.tenant_id, client_id)
        for field, value in payload.model_dump(exclude_unset=True).items():
            if field == "name" and value is None:
                continue  # required field: null means "leave unchanged"
            setattr(client, field, value)
        try:
            await session.flush()
        except IntegrityError:
            raise _conflict("a client with this document already exists") from None
        await session.refresh(client)
        return client


@router.delete("/clients/{client_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_client(client_id: uuid.UUID, admin: Admin) -> Response:
    async with tenant_session(admin.tenant_id) as session:
        client = await _get_client(session, admin.tenant_id, client_id)
        await session.delete(client)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/policies", response_model=PolicyRead, status_code=status.HTTP_201_CREATED)
async def create_policy(payload: PolicyCreate, admin: Admin) -> Policy:
    async with tenant_session(admin.tenant_id) as session:
        # Same 404 whether the client is missing or another tenant's.
        await _get_client(session, admin.tenant_id, payload.client_id)
        policy = Policy(tenant_id=admin.tenant_id, **payload.model_dump())
        session.add(policy)
        try:
            await session.flush()
        except IntegrityError:
            raise _conflict("a policy with this policy_number already exists") from None
        await session.refresh(policy)
        return policy


@router.get("/policies", response_model=list[PolicyRead])
async def list_policies(
    admin: Admin,
    limit: Limit = 50,
    offset: Offset = 0,
    client_id: uuid.UUID | None = None,
) -> list[Policy]:
    async with tenant_session(admin.tenant_id) as session:
        query = (
            select(Policy)
            .where(Policy.tenant_id == admin.tenant_id)
            .order_by(Policy.created_at, Policy.id)
            .limit(limit)
            .offset(offset)
        )
        if client_id is not None:
            query = query.where(Policy.client_id == client_id)
        return list(await session.scalars(query))


@router.get("/policies/{policy_id}", response_model=PolicyRead)
async def get_policy(policy_id: uuid.UUID, admin: Admin) -> Policy:
    async with tenant_session(admin.tenant_id) as session:
        return await _get_policy(session, admin.tenant_id, policy_id)


@router.patch("/policies/{policy_id}", response_model=PolicyRead)
async def update_policy(policy_id: uuid.UUID, payload: PolicyUpdate, admin: Admin) -> Policy:
    async with tenant_session(admin.tenant_id) as session:
        policy = await _get_policy(session, admin.tenant_id, policy_id)
        changes = payload.model_dump(exclude_unset=True)
        if "client_id" in changes and changes["client_id"] is not None:
            await _get_client(session, admin.tenant_id, changes["client_id"])
        for field, value in changes.items():
            if value is not None or field in ("starts_on", "ends_on"):
                setattr(policy, field, value)
        starts_on, ends_on = policy.starts_on, policy.ends_on
        if starts_on and ends_on and ends_on < starts_on:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="ends_on must be on or after starts_on",
            )
        try:
            await session.flush()
        except IntegrityError:
            raise _conflict("a policy with this policy_number already exists") from None
        await session.refresh(policy)
        return policy


@router.delete("/policies/{policy_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_policy(policy_id: uuid.UUID, admin: Admin) -> Response:
    async with tenant_session(admin.tenant_id) as session:
        policy = await _get_policy(session, admin.tenant_id, policy_id)
        await session.delete(policy)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _get_conversation(
    session: AsyncSession, tenant_id: uuid.UUID, conversation_id: uuid.UUID
) -> Conversation:
    conversation = await session.scalar(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.tenant_id == tenant_id,
        )
    )
    if conversation is None:
        raise _not_found("conversation")
    return conversation


@router.get("/conversations", response_model=list[ConversationRead])
async def list_conversations(
    admin: Admin,
    limit: Limit = 50,
    offset: Offset = 0,
    status_filter: str | None = Query(default=None, alias="status", pattern="^(bot|human|closed)$"),
) -> list[Conversation]:
    async with tenant_session(admin.tenant_id) as session:
        query = (
            select(Conversation)
            .where(Conversation.tenant_id == admin.tenant_id)
            .order_by(Conversation.last_message_at.desc().nulls_last())
            .limit(limit)
            .offset(offset)
        )
        if status_filter is not None:
            query = query.where(Conversation.status == status_filter)
        return list(await session.scalars(query))


@router.get("/conversations/{conversation_id}", response_model=ConversationRead)
async def get_conversation(conversation_id: uuid.UUID, admin: Admin) -> Conversation:
    async with tenant_session(admin.tenant_id) as session:
        return await _get_conversation(session, admin.tenant_id, conversation_id)


async def _set_conversation_status(
    conversation_id: uuid.UUID, admin: Admin, new_status: str
) -> Conversation:
    async with tenant_session(admin.tenant_id) as session:
        conversation = await _get_conversation(session, admin.tenant_id, conversation_id)
        conversation.status = new_status
        session.add(
            Message(
                tenant_id=admin.tenant_id,
                conversation_id=conversation_id,
                direction="system",
                kind="handoff",
                body=f"status:{new_status}",
                status="recorded",
            )
        )
        await session.flush()
        await session.refresh(conversation)
        return conversation


@router.post("/conversations/{conversation_id}/handoff", response_model=ConversationRead)
async def handoff_conversation(conversation_id: uuid.UUID, admin: Admin) -> Conversation:
    """A human takes over: the bot stops replying on this thread."""
    return await _set_conversation_status(conversation_id, admin, "human")


@router.post(
    "/conversations/{conversation_id}/return-to-bot",
    response_model=ConversationRead,
)
async def return_conversation_to_bot(conversation_id: uuid.UUID, admin: Admin) -> Conversation:
    """Hand the thread back to the orchestrator."""
    return await _set_conversation_status(conversation_id, admin, "bot")


@router.get("/conversations/{conversation_id}/llm-cost", response_model=LlmCostRead)
async def conversation_llm_cost(conversation_id: uuid.UUID, admin: Admin) -> LlmCostRead:
    async with tenant_session(admin.tenant_id) as session:
        await _get_conversation(session, admin.tenant_id, conversation_id)
        row = (
            await session.execute(
                select(
                    func.count(LlmCall.id),
                    func.coalesce(func.sum(LlmCall.prompt_tokens), 0),
                    func.coalesce(func.sum(LlmCall.completion_tokens), 0),
                    func.coalesce(func.sum(LlmCall.cost_cents), 0),
                ).where(
                    LlmCall.tenant_id == admin.tenant_id,
                    LlmCall.conversation_id == conversation_id,
                )
            )
        ).one()
    return LlmCostRead(
        conversation_id=conversation_id,
        calls=int(row[0]),
        prompt_tokens=int(row[1]),
        completion_tokens=int(row[2]),
        cost_cents=row[3],
    )


async def _get_claim(session: AsyncSession, tenant_id: uuid.UUID, claim_id: uuid.UUID) -> Claim:
    claim = await session.scalar(
        select(Claim).where(Claim.id == claim_id, Claim.tenant_id == tenant_id)
    )
    if claim is None:
        raise _not_found("claim")
    return claim


@router.get("/claims", response_model=list[ClaimRead])
async def list_claims(
    admin: Admin,
    limit: Limit = 50,
    offset: Offset = 0,
    stage_filter: str | None = Query(
        default=None,
        alias="stage",
        pattern="^(collecting|classified|open|escalated|closed)$",
    ),
) -> list[Claim]:
    async with tenant_session(admin.tenant_id) as session:
        query = (
            select(Claim)
            .where(Claim.tenant_id == admin.tenant_id)
            .order_by(Claim.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        if stage_filter is not None:
            query = query.where(Claim.stage == stage_filter)
        return list(await session.scalars(query))


@router.get("/claims/{claim_id}", response_model=ClaimRead)
async def get_claim(claim_id: uuid.UUID, admin: Admin) -> Claim:
    async with tenant_session(admin.tenant_id) as session:
        return await _get_claim(session, admin.tenant_id, claim_id)


async def _send_claim_reply(
    admin: Admin, claim: Claim, reply_text: str, channel: WhatsAppChannel
) -> str:
    """Send a claim reply to the client; return sent/failed/no_conversation."""
    if claim.conversation_id is None:
        return "no_conversation"
    async with tenant_session(admin.tenant_id) as session:
        conversation = await _get_conversation(session, admin.tenant_id, claim.conversation_id)
        instance = await session.scalar(
            select(ChannelInstance)
            .where(
                ChannelInstance.tenant_id == admin.tenant_id,
                ChannelInstance.is_active.is_(True),
            )
            .order_by(ChannelInstance.created_at)
        )
        contact_id = conversation.contact_id
        instance_name = instance.instance_name if instance else None
    if instance_name is None:
        return "no_conversation"
    status_value = "sent"
    provider_message_id: str | None = None
    try:
        result = await channel.send_text(instance_name, contact_id, reply_text)
        provider_message_id = result.provider_message_id
    except ChannelError:
        status_value = "failed"
    async with tenant_session(admin.tenant_id) as session:
        await session.execute(
            pg_insert(Message)
            .values(
                tenant_id=admin.tenant_id,
                conversation_id=claim.conversation_id,
                direction="outbound",
                kind="text",
                body=reply_text,
                provider_message_id=provider_message_id,
                status=status_value,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "provider_message_id"])
        )
    return status_value


@router.post("/claims/{claim_id}/relay", response_model=ClaimRead)
async def relay_claim_update(
    claim_id: uuid.UUID,
    payload: RelayRequest,
    admin: Admin,
    channel: Annotated[WhatsAppChannel, Depends(get_channel)],
) -> Claim:
    """Relay a broker update to the client over WhatsApp."""
    async with tenant_session(admin.tenant_id) as session:
        claim = await _get_claim(session, admin.tenant_id, claim_id)
        session.expunge(claim)
    if claim.stage == "closed":
        raise _conflict("claim is already closed")
    result = run_claim_turn(
        {
            "stage": claim.stage,
            "protocol": claim.protocol,
            "action": "relay",
            "relay_message": payload.message,
        }
    )
    reply = result.get("reply") or payload.message
    await _send_claim_reply(admin, claim, reply, channel)
    return claim


@router.post("/claims/{claim_id}/close", response_model=ClaimRead)
async def close_claim(
    claim_id: uuid.UUID,
    admin: Admin,
    channel: Annotated[WhatsAppChannel, Depends(get_channel)],
) -> Claim:
    async with tenant_session(admin.tenant_id) as session:
        claim = await _get_claim(session, admin.tenant_id, claim_id)
        session.expunge(claim)
    result = run_claim_turn({"stage": claim.stage, "protocol": claim.protocol, "action": "close"})
    async with tenant_session(admin.tenant_id) as session:
        updated = await _get_claim(session, admin.tenant_id, claim_id)
        updated.stage = "closed"
        await session.flush()
        await session.refresh(updated)
        session.expunge(updated)
    reply = result.get("reply")
    if reply:
        await _send_claim_reply(admin, updated, reply, channel)
    return updated


@router.post("/claims/{claim_id}/escalate", response_model=ApprovalRead, status_code=202)
async def escalate_claim(claim_id: uuid.UUID, admin: Admin) -> ApprovalRequest:
    """Enqueue a claim escalation for broker approval (issue #30).

    The claim is not escalated until the approval is approved. The
    automatic severe-claim safety escalation in the claims graph stays
    immediate and is not gated by this queue.
    """
    async with tenant_session(admin.tenant_id) as session:
        claim = await _get_claim(session, admin.tenant_id, claim_id)
        if claim.stage == "closed":
            raise _conflict("claim is already closed")
        if claim.stage == "escalated":
            raise _conflict("claim is already escalated")
        protocol = claim.protocol
    return await create_approval(
        admin.tenant_id,
        "claim_escalation",
        {"claim_id": str(claim_id), "protocol": protocol},
        admin.admin_id,
    )


def get_invoice_provider() -> InvoiceProvider:
    return FocusNfeProvider()


@router.post("/commissions/import")
async def import_commissions(
    request: Request, admin: Admin, insurer: str | None = None
) -> dict[str, object]:
    """Import an insurer commission statement CSV (raw request body)."""
    content = (await request.body()).decode("utf-8-sig", errors="replace")
    if not content.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="empty CSV body",
        )
    report = await import_commissions_csv(admin.tenant_id, content, insurer)
    return {
        "imported": report.imported,
        "duplicates": report.duplicates,
        "errors": [{"line": error.line, "message": error.message} for error in report.errors],
    }


@router.get("/commissions/summary")
async def commissions_summary(
    admin: Admin, competence: str = Query(pattern=r"^\d{4}-\d{2}$")
) -> dict[str, object]:
    async with tenant_session(admin.tenant_id) as session:
        rows = (
            await session.execute(
                select(
                    Commission.insurer,
                    func.count(Commission.id),
                    func.coalesce(func.sum(Commission.premium_cents), 0),
                    func.coalesce(func.sum(Commission.commission_cents), 0),
                )
                .where(
                    Commission.tenant_id == admin.tenant_id,
                    Commission.competence == competence,
                )
                .group_by(Commission.insurer)
                .order_by(Commission.insurer)
            )
        ).all()
    insurers = [
        {
            "insurer": row[0],
            "rows": int(row[1]),
            "premium_cents": int(row[2]),
            "commission_cents": int(row[3]),
        }
        for row in rows
    ]
    return {
        "competence": competence,
        "insurers": insurers,
        "total_commission_cents": sum(int(row[3]) for row in rows),
    }


@router.post("/invoices", response_model=ApprovalRead, status_code=202)
async def issue_invoice(payload: InvoiceCreate, admin: Admin) -> ApprovalRequest:
    """Consolidate one insurer/competence and enqueue NFS-e issuance.

    Issuance is gated by the approvals queue (issue #30): the invoice is
    created as ``pending_approval`` and the provider is called only when
    the broker approves the returned approval request.
    """
    async with tenant_session(admin.tenant_id) as session:
        amount = (
            await session.execute(
                select(func.coalesce(func.sum(Commission.commission_cents), 0)).where(
                    Commission.tenant_id == admin.tenant_id,
                    Commission.insurer == payload.insurer,
                    Commission.competence == payload.competence,
                )
            )
        ).scalar_one()
        if int(amount) <= 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="no commissions for this insurer/competence",
            )
        invoice = Invoice(
            id=uuid.uuid4(),
            tenant_id=admin.tenant_id,
            insurer=payload.insurer,
            competence=payload.competence,
            amount_cents=int(amount),
            status="pending_approval",
        )
        session.add(invoice)
        # Invoice + approval commit together (no orphan pending invoice).
        approval = build_approval(
            admin.tenant_id,
            "invoice_issue",
            {
                "invoice_id": str(invoice.id),
                "insurer": payload.insurer,
                "competence": payload.competence,
                "amount_cents": int(amount),
            },
            admin.admin_id,
        )
        try:
            return await add_approval(session, approval)
        except IntegrityError:
            raise _conflict("invoice already exists for this insurer/competence") from None


@router.get("/invoices", response_model=list[InvoiceRead])
async def list_invoices(admin: Admin, limit: Limit = 50) -> list[Invoice]:
    async with tenant_session(admin.tenant_id) as session:
        return list(
            await session.scalars(
                select(Invoice)
                .where(Invoice.tenant_id == admin.tenant_id)
                .order_by(Invoice.created_at.desc())
                .limit(limit)
            )
        )


@router.get("/clients/{client_id}/facts", response_model=list[FactRead])
async def list_client_facts(client_id: uuid.UUID, admin: Admin) -> list[ClientFact]:
    async with tenant_session(admin.tenant_id) as session:
        await _get_client(session, admin.tenant_id, client_id)
        return list(
            await session.scalars(
                select(ClientFact)
                .where(
                    ClientFact.tenant_id == admin.tenant_id,
                    ClientFact.client_id == client_id,
                )
                .order_by(ClientFact.created_at.desc())
            )
        )


@router.post("/clients/{client_id}/facts", response_model=FactRead, status_code=201)
async def create_client_fact(client_id: uuid.UUID, payload: FactCreate, admin: Admin) -> ClientFact:
    async with tenant_session(admin.tenant_id) as session:
        await _get_client(session, admin.tenant_id, client_id)
    await remember_fact(
        admin.tenant_id, client_id, None, payload.kind, payload.fact, source="broker"
    )
    async with tenant_session(admin.tenant_id) as session:
        fact = await session.scalar(
            select(ClientFact).where(
                ClientFact.tenant_id == admin.tenant_id,
                ClientFact.client_id == client_id,
                ClientFact.fact == payload.fact,
            )
        )
        assert fact is not None
        session.expunge(fact)
        return fact


@router.delete("/clients/{client_id}/facts/{fact_id}", status_code=204)
async def delete_client_fact(client_id: uuid.UUID, fact_id: uuid.UUID, admin: Admin) -> Response:
    async with tenant_session(admin.tenant_id) as session:
        await _get_client(session, admin.tenant_id, client_id)
        fact = await session.scalar(
            select(ClientFact).where(
                ClientFact.id == fact_id,
                ClientFact.tenant_id == admin.tenant_id,
                ClientFact.client_id == client_id,
            )
        )
        if fact is None:
            raise _not_found("fact")
        await session.delete(fact)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
