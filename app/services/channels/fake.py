"""In-memory channel for tests and local development.

Records every send instead of delivering it. Never wire this in a
deployed environment: it proves the interface, not delivery.
"""

import uuid
from dataclasses import dataclass, field

from app.services.channels import SendResult


@dataclass
class FakeChannel:
    sent: list[tuple[str, str, str]] = field(default_factory=list)
    fail_with: Exception | None = None

    async def send_text(self, instance_name: str, contact_id: str, text: str) -> SendResult:
        if self.fail_with is not None:
            raise self.fail_with
        self.sent.append((instance_name, contact_id, text))
        return SendResult(provider_message_id=f"fake-{uuid.uuid4().hex}")
