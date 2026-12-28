"""Inbound conversation handling: persist, reply, record.

Order matters: the inbound message is committed before any reply is
sent, so a provider send failure never loses the client's message and
a provider webhook retry dedupes on ``provider_message_id`` instead of
double-processing. Send failures are recorded as outbound messages
with ``status='failed'`` (fail visible), not swallowed.
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.models import Conversation, Message
from app.db.session import plain_session, tenant_session
from app.services.channels import ChannelError, InboundMessage, WhatsAppChannel

# Given the conversation and the inbound message, produce the reply
# text, or None to stay silent (e.g. human handoff owns the thread).
ReplyFn = Callable[[Conversation, InboundMessage], Awaitable[str | None]]


@dataclass(frozen=True)
class InboundOutcome:
    status: str  # processed, duplicate, unknown_instance, inactive_instance, send_failed
    tenant_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None


async def _resolve_tenant(instance_name: str) -> tuple[uuid.UUID, bool] | None:
    async with plain_session() as session:
        row = (
            await session.execute(
                text("SELECT * FROM farolai_resolve_channel_instance(:instance)"),
                {"instance": instance_name},
            )
        ).first()
    if row is None:
        return None
    return row.tenant_id, bool(row.is_active)


async def handle_inbound(
    inbound: InboundMessage, channel: WhatsAppChannel, reply_fn: ReplyFn
) -> InboundOutcome:
    resolved = await _resolve_tenant(inbound.instance_name)
    if resolved is None:
        return InboundOutcome(status="unknown_instance")
    tenant_id, is_active = resolved
    if not is_active:
        return InboundOutcome(status="inactive_instance", tenant_id=tenant_id)

    now = datetime.now(UTC)
    async with tenant_session(tenant_id) as session:
        conversation_id = (
            await session.execute(
                pg_insert(Conversation)
                .values(
                    tenant_id=tenant_id,
                    channel="whatsapp",
                    contact_id=inbound.contact_id,
                    contact_name=inbound.contact_name,
                    last_message_at=now,
                )
                .on_conflict_do_update(
                    index_elements=["tenant_id", "channel", "contact_id"],
                    set_={
                        "contact_name": inbound.contact_name,
                        "last_message_at": now,
                    },
                )
                .returning(Conversation.id)
            )
        ).scalar_one()
        message_id = (
            await session.execute(
                pg_insert(Message)
                .values(
                    tenant_id=tenant_id,
                    conversation_id=conversation_id,
                    direction="inbound",
                    kind=inbound.kind,
                    body=inbound.body,
                    provider_message_id=inbound.provider_message_id,
                    status="received",
                )
                .on_conflict_do_nothing(index_elements=["tenant_id", "provider_message_id"])
                .returning(Message.id)
            )
        ).scalar_one_or_none()
        if message_id is None:
            return InboundOutcome(
                status="duplicate",
                tenant_id=tenant_id,
                conversation_id=conversation_id,
            )
        conversation = (
            await session.scalars(select(Conversation).where(Conversation.id == conversation_id))
        ).one()
        # Detach a snapshot for the reply function; the session commits
        # on exit and expire_on_commit=False keeps attributes readable.
        session.expunge(conversation)

    reply_text = await reply_fn(conversation, inbound)
    if reply_text is None:
        return InboundOutcome(
            status="processed",
            tenant_id=tenant_id,
            conversation_id=conversation_id,
        )

    send_status = "sent"
    provider_message_id: str | None = None
    try:
        result = await channel.send_text(inbound.instance_name, inbound.contact_id, reply_text)
        provider_message_id = result.provider_message_id
    except ChannelError:
        send_status = "failed"

    async with tenant_session(tenant_id) as session:
        # ON CONFLICT DO NOTHING: a provider id collision must never
        # turn an already-sent reply into a webhook 500.
        await session.execute(
            pg_insert(Message)
            .values(
                tenant_id=tenant_id,
                conversation_id=conversation_id,
                direction="outbound",
                kind="text",
                body=reply_text,
                provider_message_id=provider_message_id,
                status=send_status,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "provider_message_id"])
        )
        await session.execute(
            update(Conversation)
            .where(Conversation.id == conversation_id)
            .values(last_message_at=datetime.now(UTC))
        )

    return InboundOutcome(
        status="processed" if send_status == "sent" else "send_failed",
        tenant_id=tenant_id,
        conversation_id=conversation_id,
    )
