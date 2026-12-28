"""Onboarding flow: /register collects client + policy, /cancel aborts.

Broker-driven hybrid flow from the previous prototype: the command
starts a durable flow session and the conversation collects one field
per turn. Completion creates (or links, by document) the client and
the policy under the conversation's tenant and links the conversation
to the client. Cancelling creates nothing.

Commands accept English and Portuguese forms (/register, /cadastrar,
/cancel, /cancelar); replies are Portuguese end-user text.
"""

import re
import uuid
from datetime import date

from sqlalchemy import select, update

from app.db.models import Client, Conversation, FlowSession, Message, Policy
from app.db.session import tenant_session
from app.services.channels import InboundMessage

REGISTER_COMMANDS = ("/register", "/cadastrar")
CANCEL_COMMANDS = ("/cancel", "/cancelar")

_FIELDS = (
    "name",
    "document",
    "email",
    "insurer",
    "product",
    "policy_number",
    "ends_on",
)

_QUESTIONS = {
    "name": "Vamos cadastrar! Qual é o nome completo do cliente?",
    "document": "Qual é o CPF ou CNPJ do cliente?",
    "email": "Qual é o e-mail do cliente? (ou digite 'pular')",
    "insurer": "Qual é a seguradora da apólice?",
    "product": "Qual é o produto? (ex.: auto, residencial, vida)",
    "policy_number": "Qual é o número da apólice?",
    "ends_on": "Qual é a data de vencimento da apólice? (DD/MM/AAAA)",
}


def parse_command(body: str | None) -> str | None:
    if not body:
        return None
    first = body.strip().lower().split(maxsplit=1)[0]
    if first in REGISTER_COMMANDS:
        return "register"
    if first in CANCEL_COMMANDS:
        return "cancel"
    return None


async def find_active_session(
    tenant_id: uuid.UUID, conversation_id: uuid.UUID, flow: str
) -> FlowSession | None:
    async with tenant_session(tenant_id) as session:
        row = await session.scalar(
            select(FlowSession)
            .where(
                FlowSession.tenant_id == tenant_id,
                FlowSession.conversation_id == conversation_id,
                FlowSession.flow == flow,
                FlowSession.status == "active",
            )
            .order_by(FlowSession.created_at.desc())
        )
        if row is not None:
            session.expunge(row)
        return row


def _validate(field: str, value: str) -> str | None:
    """Return the normalized value, or None when invalid."""
    value = value.strip()
    if field == "document":
        digits = re.sub(r"\D", "", value)
        return digits if len(digits) in (11, 14) else None
    if field == "email":
        if value.lower() in ("pular", "skip", "-"):
            return ""
        email = value.lower()
        local, separator, domain = email.partition("@")
        return email if separator and local and "." in domain else None
    if field == "ends_on":
        for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
            try:
                from datetime import datetime

                return datetime.strptime(value, fmt).date().isoformat()
            except ValueError:
                continue
        return None
    return value or None


async def _save_session(
    session_row: FlowSession, data: dict[str, str], status: str = "active"
) -> None:
    async with tenant_session(session_row.tenant_id) as session:
        await session.execute(
            update(FlowSession)
            .where(FlowSession.id == session_row.id)
            .values(data=data, status=status)
        )


async def _complete(
    conversation: Conversation, session_row: FlowSession, data: dict[str, str]
) -> str:
    tenant_id = conversation.tenant_id
    async with tenant_session(tenant_id) as session:
        client = await session.scalar(
            select(Client).where(
                Client.tenant_id == tenant_id,
                Client.document == data["document"],
            )
        )
        if client is None:
            client = Client(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                name=data["name"],
                document=data["document"],
                email=data.get("email") or None,
                phone=conversation.contact_id,
            )
            session.add(client)
            await session.flush()
        policy = await session.scalar(
            select(Policy).where(
                Policy.tenant_id == tenant_id,
                Policy.policy_number == data["policy_number"],
            )
        )
        if policy is not None and policy.client_id != client.id:
            return (
                "Essa apólice já está cadastrada para outro cliente. "
                "Um corretor vai verificar e te retornar por aqui."
            )
        if policy is None:
            policy = Policy(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                client_id=client.id,
                insurer=data["insurer"],
                policy_number=data["policy_number"],
                product=data["product"],
                status="active",
                ends_on=date.fromisoformat(data["ends_on"]),
            )
            session.add(policy)
            await session.flush()
        await session.execute(
            update(Conversation)
            .where(Conversation.id == conversation.id)
            .values(client_id=client.id)
        )
        session.add(
            Message(
                tenant_id=tenant_id,
                conversation_id=conversation.id,
                direction="system",
                kind="onboarding",
                body=f"onboarding:completed:{client.id}:{policy.id}",
                status="recorded",
            )
        )
    await _save_session(session_row, data, status="completed")
    return (
        f"Cadastro concluído! Cliente {data['name']} e apólice "
        f"{data['policy_number']} ({data['insurer']}) registrados. "
        "Qualquer dúvida é só chamar."
    )


async def handle_onboarding(
    conversation: Conversation, inbound: InboundMessage, command: str | None
) -> str | None:
    """Advance onboarding; None when this message is not onboarding's."""
    tenant_id = conversation.tenant_id
    session_row = await find_active_session(tenant_id, conversation.id, "onboarding")

    if command == "cancel":
        if session_row is None:
            return "Não há cadastro em andamento para cancelar."
        await _save_session(
            session_row,
            {str(k): str(v) for k, v in (session_row.data or {}).items()},
            status="cancelled",
        )
        return "Cadastro cancelado. Nenhum dado foi registrado."

    if command == "register" and session_row is None:
        session_row = FlowSession(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            conversation_id=conversation.id,
            flow="onboarding",
            data={"_awaiting": "name"},
        )
        async with tenant_session(tenant_id) as session:
            session.add(session_row)
            await session.flush()
            session.expunge(session_row)
        return _QUESTIONS["name"]

    if session_row is None:
        return None

    data = {str(k): str(v) for k, v in (session_row.data or {}).items()}
    awaiting = data.get("_awaiting", "name")
    answer = (inbound.body or "").strip()
    normalized = _validate(awaiting, answer)
    if normalized is None:
        return f"Não consegui validar essa resposta. {_QUESTIONS[awaiting]}"
    data[awaiting] = normalized
    missing = [field for field in _FIELDS if field not in data]
    if missing:
        data["_awaiting"] = missing[0]
        await _save_session(session_row, data)
        return _QUESTIONS[missing[0]]
    data.pop("_awaiting", None)
    return await _complete(conversation, session_row, data)
