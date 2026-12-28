"""Renewal cadence worker: proactive 60/30-day outreach.

Run once (cron/systemd timer in production):
    python -m app.workers.renewal --once
Or as a daily loop:
    python -m app.workers.renewal

Candidates come from the ``farolai_renewal_candidates`` definer
function; each send then happens inside that brokerage's tenant
context. Rerunning is idempotent: one outreach per policy/cadence/end
date, enforced by a unique constraint. Missing phone or channel
instance is recorded as a failed outreach, never silently skipped.
"""

import argparse
import asyncio
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.models import ChannelInstance, Conversation, Message, RenewalOutreach
from app.db.session import plain_session, tenant_session
from app.services.channels import ChannelError, WhatsAppChannel
from app.services.channels.evolution import EvolutionChannel


@dataclass(frozen=True)
class RenewalRunResult:
    candidates: int
    sent: int
    failed: int


def renewal_message(client_name: str, insurer: str, policy_number: str, ends_on: date) -> str:
    first_name = client_name.split()[0] if client_name.split() else client_name
    return (
        f"Olá, {first_name}! Sua apólice {policy_number} da {insurer} "
        f"vence em {ends_on.strftime('%d/%m/%Y')}. "
        "Quer que eu já prepare a renovação para você não ficar sem cobertura? "
        "Responda SIM para renovar ou NÃO se não tiver interesse."
    )


async def _candidates(today: date) -> list[dict[str, object]]:
    async with plain_session() as session:
        rows = (
            await session.execute(
                text("SELECT * FROM farolai_renewal_candidates(:today)"),
                {"today": today},
            )
        ).mappings()
        return [dict(row) for row in rows]


async def _send_candidate(candidate: dict[str, object], channel: WhatsAppChannel) -> bool:
    tenant_id = candidate["tenant_id"]
    assert isinstance(tenant_id, uuid.UUID)
    phone = re.sub(r"\D", "", str(candidate["phone"] or ""))
    ends_on = candidate["ends_on"]
    assert isinstance(ends_on, date)
    body = renewal_message(
        str(candidate["client_name"]),
        str(candidate["insurer"]),
        str(candidate["policy_number"]),
        ends_on,
    )

    conversation_id: uuid.UUID | None = None
    instance_name: str | None = None
    if phone:
        async with tenant_session(tenant_id) as session:
            conversation_id = (
                await session.execute(
                    pg_insert(Conversation)
                    .values(
                        tenant_id=tenant_id,
                        channel="whatsapp",
                        contact_id=phone,
                        contact_name=str(candidate["client_name"]),
                        client_id=candidate["client_id"],
                        intent="renewal",
                        last_message_at=datetime.now(UTC),
                    )
                    .on_conflict_do_update(
                        index_elements=["tenant_id", "channel", "contact_id"],
                        set_={"intent": "renewal"},
                    )
                    .returning(Conversation.id)
                )
            ).scalar_one()
            instance = await session.scalar(
                select(ChannelInstance)
                .where(
                    ChannelInstance.tenant_id == tenant_id,
                    ChannelInstance.is_active.is_(True),
                )
                .order_by(ChannelInstance.created_at)
            )
            instance_name = instance.instance_name if instance else None

    status_value = "sent"
    detail: str | None = None
    provider_message_id: str | None = None
    if not phone:
        status_value, detail = "failed", "client has no phone"
    elif instance_name is None:
        status_value, detail = "failed", "no active channel instance"
    else:
        try:
            result = await channel.send_text(instance_name, phone, body)
            provider_message_id = result.provider_message_id
        except ChannelError as exc:
            status_value, detail = "failed", str(exc)

    async with tenant_session(tenant_id) as session:
        await session.execute(
            pg_insert(RenewalOutreach)
            .values(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                policy_id=candidate["policy_id"],
                client_id=candidate["client_id"],
                conversation_id=conversation_id,
                cadence_days=candidate["cadence_days"],
                policy_ends_on=ends_on,
                status=status_value,
                detail=detail,
                sent_at=datetime.now(UTC) if status_value == "sent" else None,
            )
            .on_conflict_do_nothing(
                index_elements=[
                    "tenant_id",
                    "policy_id",
                    "cadence_days",
                    "policy_ends_on",
                ]
            )
        )
        if conversation_id is not None:
            await session.execute(
                pg_insert(Message)
                .values(
                    tenant_id=tenant_id,
                    conversation_id=conversation_id,
                    direction="outbound",
                    kind="text",
                    body=body,
                    provider_message_id=provider_message_id,
                    status=status_value,
                )
                .on_conflict_do_nothing(index_elements=["tenant_id", "provider_message_id"])
            )
    return status_value == "sent"


async def run_renewal_cadence(today: date, channel: WhatsAppChannel) -> RenewalRunResult:
    candidates = await _candidates(today)
    sent = 0
    for candidate in candidates:
        if await _send_candidate(candidate, channel):
            sent += 1
    return RenewalRunResult(candidates=len(candidates), sent=sent, failed=len(candidates) - sent)


async def _main_async(once: bool) -> None:
    channel = EvolutionChannel()
    while True:
        result = await run_renewal_cadence(datetime.now(UTC).date(), channel)
        print(
            f"renewal cadence: candidates={result.candidates} "
            f"sent={result.sent} failed={result.failed}"
        )
        if once:
            return
        await asyncio.sleep(24 * 60 * 60)


def main() -> None:
    parser = argparse.ArgumentParser(prog="farolai-renewal-worker")
    parser.add_argument("--once", action="store_true", help="run one cadence pass")
    args = parser.parse_args()
    asyncio.run(_main_async(args.once))


if __name__ == "__main__":
    main()
