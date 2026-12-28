"""WhatsApp channel interface (ADR-002).

Agents and services only see this module: inbound messages arrive as
normalized :class:`InboundMessage` events and outbound sends go through
:class:`WhatsAppChannel`. Provider adapters (Evolution today) are the
only code that knows provider APIs, credentials or session quirks.
Delivery failures are typed :class:`ChannelError` results at this
boundary, never silent drops.
"""

from dataclasses import dataclass
from typing import Protocol


class ChannelError(Exception):
    """A send failed at the provider boundary (fail visible)."""


@dataclass(frozen=True)
class InboundMessage:
    instance_name: str
    contact_id: str  # phone digits (JID user part)
    contact_name: str | None
    provider_message_id: str
    kind: str  # text, image, audio, document, other
    body: str | None


@dataclass(frozen=True)
class SendResult:
    provider_message_id: str | None


class WhatsAppChannel(Protocol):
    async def send_text(self, instance_name: str, contact_id: str, text: str) -> SendResult:
        """Send one text message; raise ChannelError on failure."""
        ...
