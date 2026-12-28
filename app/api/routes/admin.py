"""Admin CRUD for clients and policies.

Tenant isolation is enforced twice: every query filters by the tenant
from the signed token (defense in depth) and the session runs under
row-level security with that tenant as the transaction context, so a
missing filter still cannot leak another brokerage's rows. A row from
another tenant is indistinguishable from a missing row: 404.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_admin
from app.core.security import AdminContext
from app.db.models import Client, Conversation, LlmCall, Message, Policy
from app.db.session import tenant_session
from app.schemas.clients import ClientCreate, ClientRead, ClientUpdate
from app.schemas.conversations import ConversationRead, LlmCostRead
from app.schemas.policies import PolicyCreate, PolicyRead, PolicyUpdate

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
