"""Renewal reply qualification.

When a client answers a proactive renewal message, the reply is
qualified deterministically: interested -> ``qualified`` (broker
follows up with the quote), declined -> ``declined``. Decline phrases
are checked first so "não quero renovar" never reads as interest.
"""

import re
import unicodedata
import uuid

from sqlalchemy import select, update

from app.db.models import Conversation, Message, RenewalOutreach
from app.db.session import tenant_session
from app.services.channels import InboundMessage

_DECLINED = ("nao quero", "sem interesse", "nao tenho interesse", "nao vou renovar")
_INTERESTED = ("sim", "quero", "renovar", "interesse", "pode", "vamos")


def _normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def qualify_reply(body: str | None) -> str | None:
    if not body:
        return None
    normalized = _normalize(body)
    if any(phrase in normalized for phrase in _DECLINED):
        return "declined"
    if normalized.strip() == "nao":
        return "declined"
    if any(re.search(rf"\b{word}\b", normalized) for word in _INTERESTED):
        return "qualified"
    return None


async def handle_renewal_reply(conversation: Conversation, inbound: InboundMessage) -> str | None:
    """Qualify a reply to a sent outreach; None when not applicable."""
    verdict = qualify_reply(inbound.body)
    if verdict is None:
        return None
    tenant_id = conversation.tenant_id
    async with tenant_session(tenant_id) as session:
        outreach = await session.scalar(
            select(RenewalOutreach)
            .where(
                RenewalOutreach.tenant_id == tenant_id,
                RenewalOutreach.conversation_id == conversation.id,
                RenewalOutreach.status == "sent",
            )
            .order_by(RenewalOutreach.created_at.desc())
        )
        if outreach is None:
            return None
        outreach_id: uuid.UUID = outreach.id
        await session.execute(
            update(RenewalOutreach)
            .where(RenewalOutreach.id == outreach_id)
            .values(status=verdict, detail=(inbound.body or "")[:200])
        )
        session.add(
            Message(
                tenant_id=tenant_id,
                conversation_id=conversation.id,
                direction="system",
                kind="renewal",
                body=f"renewal:{verdict}",
                status="recorded",
            )
        )
    if verdict == "qualified":
        return (
            "Perfeito! Vou preparar a cotação da renovação e o corretor "
            "te passa os valores por aqui. Obrigado!"
        )
    return (
        "Entendido, obrigado pelo retorno. Se mudar de ideia antes do "
        "vencimento, é só chamar por aqui."
    )
