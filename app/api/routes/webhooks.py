"""Provider webhooks. Normalized at the boundary (ADR-002)."""

import hmac
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status

from app.core.config import get_settings
from app.db.models import Conversation
from app.services.channels import InboundMessage, WhatsAppChannel
from app.services.channels.evolution import EvolutionChannel, parse_evolution_webhook
from app.services.conversations import handle_inbound

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


def get_channel() -> WhatsAppChannel:
    return EvolutionChannel()


async def _ack_reply(conversation: Conversation, inbound: InboundMessage) -> str | None:
    # Replaced by the orchestrator in the next slice; human-owned
    # threads already stay silent here.
    if conversation.status != "bot":
        return None
    return "Olá! Recebemos sua mensagem e já vamos te atender."


@router.post("/whatsapp/evolution")
async def evolution_webhook(
    request: Request,
    channel: Annotated[WhatsAppChannel, Depends(get_channel)],
    x_webhook_secret: str | None = Header(default=None),
) -> dict[str, str]:
    settings = get_settings()
    secret = settings.whatsapp_webhook_secret
    if secret:
        if not x_webhook_secret or not hmac.compare_digest(x_webhook_secret, secret):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="invalid webhook secret",
            )
    elif settings.app_env not in ("local", "test"):
        # Settings validation already requires the secret outside
        # local/test; this is defense in depth, fail closed.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="webhook secret is not configured",
        )

    payload: Any = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="payload must be a JSON object",
        )
    inbound = parse_evolution_webhook(payload)
    if inbound is None:
        return {"status": "ignored"}

    outcome = await handle_inbound(inbound, channel, _ack_reply)
    if outcome.status == "unknown_instance":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="unknown instance")
    if outcome.status == "inactive_instance":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="inactive instance")
    return {"status": outcome.status}
