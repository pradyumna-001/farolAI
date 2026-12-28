"""Claims E2E on real PostgreSQL + fake channel (issue #9).

Simple claim: FNOL multi-turn -> classify -> open with protocol ->
admin relay -> close. Severe claim: escalate to human with structured
summary, bot silent afterwards. Real-WhatsApp proof is still owed
(no test chip); this proves the full flow behind the channel.
"""

import asyncio
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.routes.webhooks import get_channel
from app.main import create_app
from app.services.channels.fake import FakeChannel
from tests.integration.conftest import Database, reset_app_engine
from tests.integration.test_orchestrator import _admin_headers
from tests.integration.test_webhook import _seed_instance


@pytest.fixture(scope="module")
def fake_channel() -> FakeChannel:
    return FakeChannel()


@pytest.fixture(scope="module")
def client(database: Database, fake_channel: FakeChannel) -> Iterator[TestClient]:
    asyncio.run(_seed_instance(database, database.tenant_a, "brokerage-a"))
    reset_app_engine()
    app = create_app()
    app.dependency_overrides[get_channel] = lambda: fake_channel
    with TestClient(app) as test_client:
        yield test_client


def _send(client: TestClient, database: Database, contact: str, body: str) -> dict[str, Any]:
    payload = {
        "event": "messages.upsert",
        "instance": "brokerage-a",
        "data": {
            "key": {
                "remoteJid": f"{contact}@s.whatsapp.net",
                "fromMe": False,
                "id": f"MSG-{uuid.uuid4().hex}",
            },
            "pushName": "Cliente",
            "message": {"conversation": body},
        },
    }
    response = client.post(
        "/webhooks/whatsapp/evolution",
        json=payload,
        headers={"X-Webhook-Secret": database.webhook_secret},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_simple_claim_fnol_to_closure(
    client: TestClient, database: Database, fake_channel: FakeChannel
) -> None:
    contact = "5521777776666"
    headers_a = _admin_headers(client, database, database.email_a)
    headers_b = _admin_headers(client, database, database.email_b)

    assert _send(client, database, contact, "Vidro do carro quebrado")["status"] == "processed"
    assert "Quando aconteceu" in fake_channel.sent[-1][2]
    _send(client, database, contact, "ontem à noite")
    _send(client, database, contact, "Centro, Saquarema")
    _send(client, database, contact, "ABC1D23")
    assert "protocolo é FAROL-" in fake_channel.sent[-1][2]

    claims = client.get("/admin/claims?stage=open", headers=headers_a).json()
    mine = [c for c in claims if c["description"] == "Vidro do carro quebrado"]
    assert len(mine) == 1
    claim = mine[0]
    assert claim["severity"] == "simple"
    assert claim["claim_type"] == "glass"
    assert claim["protocol"].startswith("FAROL-")

    # Cross-tenant claim access is 404.
    assert client.get(f"/admin/claims/{claim['id']}", headers=headers_b).status_code == 404

    relayed = client.post(
        f"/admin/claims/{claim['id']}/relay",
        headers=headers_a,
        json={"message": "A vistoria foi agendada para amanhã às 9h."},
    )
    assert relayed.status_code == 200, relayed.text
    assert "vistoria foi agendada" in fake_channel.sent[-1][2]
    assert claim["protocol"] in fake_channel.sent[-1][2]

    closed = client.post(f"/admin/claims/{claim['id']}/close", headers=headers_a)
    assert closed.status_code == 200
    assert closed.json()["stage"] == "closed"
    assert "encerrado" in fake_channel.sent[-1][2]


def test_severe_claim_escalates_to_human(
    client: TestClient, database: Database, fake_channel: FakeChannel
) -> None:
    contact = "5521666665555"
    headers_a = _admin_headers(client, database, database.email_a)

    _send(client, database, contact, "Colisão com terceiros, passageiro ferido")
    _send(client, database, contact, "agora há pouco")
    _send(client, database, contact, "Rodovia Amaral Peixoto, km 10")
    _send(client, database, contact, "XYZ9A88")
    assert "corretor humano" in fake_channel.sent[-1][2]
    assert "192" in fake_channel.sent[-1][2]

    claims = client.get("/admin/claims?stage=escalated", headers=headers_a).json()
    mine = [c for c in claims if "terceiros" in (c["description"] or "")]
    assert len(mine) == 1
    claim = mine[0]
    assert claim["severity"] == "severe"
    assert "SEVERE CLAIM ESCALATION" in claim["summary"]
    assert "XYZ9A88" in claim["summary"]

    # Conversation is human-owned now: bot stays silent.
    conversations = client.get("/admin/conversations?status=human", headers=headers_a).json()
    assert contact in [c["contact_id"] for c in conversations]
    sent_before = len(fake_channel.sent)
    _send(client, database, contact, "estão vindo?")
    assert len(fake_channel.sent) == sent_before
