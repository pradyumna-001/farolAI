"""Evolution API adapter: the only Evolution-aware code (ADR-002)."""

from typing import Any

import httpx

from app.core.config import get_settings
from app.services.channels import ChannelError, InboundMessage, SendResult


class EvolutionChannel:
    """Sends via Evolution API v2 ``POST /message/sendText/{instance}``."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        settings = get_settings()
        self._base_url = (base_url or settings.evolution_base_url).rstrip("/")
        self._api_key = api_key if api_key is not None else settings.evolution_api_key
        self._transport = transport

    async def send_text(self, instance_name: str, contact_id: str, text: str) -> SendResult:
        if not self._api_key:
            raise ChannelError("Evolution API key is not configured")
        url = f"{self._base_url}/message/sendText/{instance_name}"
        try:
            async with httpx.AsyncClient(timeout=15.0, transport=self._transport) as client:
                response = await client.post(
                    url,
                    headers={"apikey": self._api_key},
                    json={"number": contact_id, "text": text},
                )
        except httpx.HTTPError as exc:
            raise ChannelError(f"Evolution send failed: {exc}") from exc
        if response.status_code >= 300:
            raise ChannelError(f"Evolution send failed with HTTP {response.status_code}")
        payload: Any = response.json()
        message_id = None
        if isinstance(payload, dict):
            key = payload.get("key")
            if isinstance(key, dict):
                raw_id = key.get("id")
                message_id = str(raw_id) if raw_id else None
        return SendResult(provider_message_id=message_id)


_KIND_BY_MESSAGE_KEY = {
    "conversation": "text",
    "extendedTextMessage": "text",
    "imageMessage": "image",
    "audioMessage": "audio",
    "documentMessage": "document",
    "videoMessage": "video",
    "stickerMessage": "sticker",
}


def parse_evolution_webhook(payload: dict[str, Any]) -> InboundMessage | None:
    """Normalize a ``messages.upsert`` webhook; None means ignore.

    Ignored: other events, messages sent by the brokerage itself
    (``fromMe``), group chats, and payloads without a sender/message id.
    Media messages keep their kind and caption (when present) as body.
    """
    if payload.get("event") != "messages.upsert":
        return None
    instance_name = payload.get("instance")
    data = payload.get("data")
    if not isinstance(instance_name, str) or not isinstance(data, dict):
        return None
    key = data.get("key")
    if not isinstance(key, dict) or key.get("fromMe"):
        return None
    remote_jid = key.get("remoteJid")
    message_id = key.get("id")
    if not isinstance(remote_jid, str) or not isinstance(message_id, str):
        return None
    if remote_jid.endswith("@g.us") or "@" not in remote_jid:
        return None
    contact_id = remote_jid.split("@", 1)[0]
    if not contact_id.isdigit():
        return None

    message = data.get("message")
    kind = "other"
    body: str | None = None
    if isinstance(message, dict):
        for message_key, mapped_kind in _KIND_BY_MESSAGE_KEY.items():
            content = message.get(message_key)
            if content is None:
                continue
            kind = mapped_kind
            if message_key == "conversation" and isinstance(content, str):
                body = content
            elif isinstance(content, dict):
                text = content.get("text") or content.get("caption")
                body = str(text) if text else None
            break

    push_name = data.get("pushName")
    return InboundMessage(
        instance_name=instance_name,
        contact_id=contact_id,
        contact_name=str(push_name) if push_name else None,
        provider_message_id=message_id,
        kind=kind,
        body=body,
    )
