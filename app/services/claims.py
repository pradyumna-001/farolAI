"""Claims service: one graph turn per inbound message, state in DB."""

import uuid

from sqlalchemy import select, update

from app.db.models import Claim, Conversation, Message
from app.db.session import tenant_session
from app.graph.claims import ClaimState, run_claim_turn
from app.services.channels import InboundMessage

# Only a collecting claim consumes conversation turns as FNOL answers.
# An open claim is referenced, not re-collected.
COLLECTING_STAGES = ("collecting", "classified")


async def find_claim(
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    stages: tuple[str, ...] = COLLECTING_STAGES,
) -> Claim | None:
    async with tenant_session(tenant_id) as session:
        claim = await session.scalar(
            select(Claim)
            .where(
                Claim.tenant_id == tenant_id,
                Claim.conversation_id == conversation_id,
                Claim.stage.in_(stages),
            )
            .order_by(Claim.created_at.desc())
        )
        if claim is not None:
            session.expunge(claim)
        return claim


def _protocol(claim_id: uuid.UUID) -> str:
    return f"FAROL-{claim_id.hex[:8].upper()}"


async def handle_claim_message(conversation: Conversation, inbound: InboundMessage) -> str | None:
    """Advance the conversation's claim by one turn; return the reply."""
    tenant_id = conversation.tenant_id
    claim = await find_claim(tenant_id, conversation.id)
    if claim is None:
        claim = Claim(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            conversation_id=conversation.id,
            client_id=conversation.client_id,
            stage="collecting",
            collected_info={},
        )
        claim.protocol = _protocol(claim.id)
        async with tenant_session(tenant_id) as session:
            session.add(claim)
            await session.flush()
            session.expunge(claim)

    collected = {
        str(key): str(value)
        for key, value in (claim.collected_info or {}).items()
        if key != "_awaiting"
    }
    state: ClaimState = {
        "stage": claim.stage,
        "collected": collected,
        "awaiting": (claim.collected_info or {}).get("_awaiting"),
        "latest_message": inbound.body or "",
        "severity": claim.severity,
        "claim_type": claim.claim_type,
        "protocol": claim.protocol,
    }
    result = run_claim_turn(state)

    new_collected = dict(result.get("collected") or collected)
    if result.get("awaiting"):
        new_collected["_awaiting"] = str(result["awaiting"])
    async with tenant_session(tenant_id) as session:
        await session.execute(
            update(Claim)
            .where(Claim.id == claim.id, Claim.tenant_id == tenant_id)
            .values(
                stage=result.get("stage", claim.stage),
                severity=result.get("severity"),
                claim_type=result.get("claim_type"),
                description=new_collected.get("description"),
                location=new_collected.get("location"),
                collected_info=new_collected,
                summary=result.get("summary") or claim.summary,
            )
        )
        session.add(
            Message(
                tenant_id=tenant_id,
                conversation_id=conversation.id,
                direction="system",
                kind="claim",
                body=(
                    f"claim:{claim.protocol}:{result.get('stage')}:{result.get('severity') or '-'}"
                ),
                status="recorded",
            )
        )
        if result.get("escalate"):
            await session.execute(
                update(Conversation)
                .where(Conversation.id == conversation.id)
                .values(status="human", intent="claim")
            )
    return result.get("reply")
