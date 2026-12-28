"""Orchestrator + handoff + LLM cost on real PostgreSQL (issue #7)."""

import asyncio
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.api.routes.webhooks import get_channel, get_llm
from app.main import create_app
from app.services.channels.fake import FakeChannel
from app.services.llm import FakeLlm
from tests.integration.conftest import Database, reset_app_engine
from tests.integration.test_webhook import _seed_instance

CONTACT = "5521888887777"


@pytest.fixture(scope="module")
def fake_channel() -> FakeChannel:
    return FakeChannel()


@pytest.fixture(scope="module")
def client(database: Database, fake_channel: FakeChannel) -> Iterator[TestClient]:
    asyncio.run(_seed_instance(database, database.tenant_a, "brokerage-a"))
    reset_app_engine()
    app = create_app()
    app.dependency_overrides[get_channel] = lambda: fake_channel
    app.dependency_overrides[get_llm] = lambda: FakeLlm(
        reply="Claro, posso ajudar com isso.", calls=[]
    )
    with TestClient(app) as test_client:
        yield test_client


def _send(client: TestClient, database: Database, body: str) -> dict[str, Any]:
    payload = {
        "event": "messages.upsert",
        "instance": "brokerage-a",
        "data": {
            "key": {
                "remoteJid": f"{CONTACT}@s.whatsapp.net",
                "fromMe": False,
                "id": f"MSG-{uuid.uuid4().hex}",
            },
            "pushName": "João",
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


def _admin_headers(client: TestClient, database: Database, email: str) -> dict[str, str]:
    response = client.post(
        "/auth/login",
        json={"email": email, "password": database.admin_password},
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_route_handoff_return_and_llm_cost(
    client: TestClient, database: Database, fake_channel: FakeChannel
) -> None:
    headers_a = _admin_headers(client, database, database.email_a)
    headers_b = _admin_headers(client, database, database.email_b)

    # Claim intent is routed deterministically and logged.
    assert _send(client, database, "Sofri um acidente agora")["status"] == "processed"
    assert "Quando aconteceu" in fake_channel.sent[-1][2]  # FNOL collect turn

    conversations = client.get("/admin/conversations", headers=headers_a).json()
    mine = [c for c in conversations if c["contact_id"] == CONTACT]
    assert len(mine) == 1
    conversation = mine[0]
    assert conversation["intent"] == "claim"
    assert conversation["status"] == "bot"
    conversation_id = conversation["id"]

    # Cross-tenant: brokerage B cannot see or hand off A's conversation.
    assert (
        client.get(f"/admin/conversations/{conversation_id}", headers=headers_b).status_code == 404
    )
    assert (
        client.post(
            f"/admin/conversations/{conversation_id}/handoff", headers=headers_b
        ).status_code
        == 404
    )

    # Human handoff: bot goes silent, inbound still persisted.
    assert _send(client, database, "quero um atendente")["status"] == "processed"
    assert "atendente humano" in fake_channel.sent[-1][2]
    sent_before = len(fake_channel.sent)
    assert _send(client, database, "alguém aí?")["status"] == "processed"
    assert len(fake_channel.sent) == sent_before  # no bot reply while human

    # Return to bot resumes replies.
    returned = client.post(
        f"/admin/conversations/{conversation_id}/return-to-bot", headers=headers_a
    )
    assert returned.status_code == 200
    assert returned.json()["status"] == "bot"

    # Finish the FNOL collection: the claim opens as simple.
    assert _send(client, database, "hoje às 9h")["status"] == "processed"
    assert _send(client, database, "Centro")["status"] == "processed"
    assert _send(client, database, "ABC1D23")["status"] == "processed"
    assert "protocolo" in fake_channel.sent[-1][2]

    # Unknown intent goes to the LLM; cost is recorded and summable.
    assert _send(client, database, "vocês atendem aos sábados?")["status"] == "processed"
    assert fake_channel.sent[-1][2] == "Claro, posso ajudar com isso."
    assert _send(client, database, "e no domingo de manhã?")["status"] == "processed"

    cost = client.get(f"/admin/conversations/{conversation_id}/llm-cost", headers=headers_a)
    assert cost.status_code == 200, cost.text
    body = cost.json()
    # FakeLlm fixture: 100 prompt + 50 completion tokens per call at
    # 10c/30c per 1k = 2.5 cents per call, two calls.
    assert body["calls"] == 2
    assert body["prompt_tokens"] == 200
    assert body["completion_tokens"] == 100
    assert Decimal(str(body["cost_cents"])) == Decimal("5.0000")

    # Route log is persisted as system messages.
    async def check_routes() -> None:
        engine = create_async_engine(database.app_url)
        try:
            async with engine.connect() as connection, connection.begin():
                await connection.execute(
                    text("SELECT set_config('app.current_tenant_id', :v, true)"),
                    {"v": database.tenant_a},
                )
                routes = (
                    await connection.execute(
                        text(
                            "SELECT body FROM messages "
                            "WHERE conversation_id = :id "
                            "AND direction = 'system' AND kind = 'route' "
                            "ORDER BY created_at"
                        ),
                        {"id": conversation_id},
                    )
                ).scalars()
                assert list(routes) == [
                    "route:claim",
                    "route:human",
                    "route:claim",
                    "route:claim",
                    "route:claim",
                    "route:unknown",
                    "route:unknown",
                ]
        finally:
            await engine.dispose()

    asyncio.run(check_routes())
