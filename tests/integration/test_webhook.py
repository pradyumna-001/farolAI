"""WhatsApp webhook on real PostgreSQL: persist, dedupe, isolate."""

import asyncio
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.api.routes.webhooks import get_channel
from app.main import create_app
from app.services.channels.fake import FakeChannel
from tests.integration.conftest import Database, reset_app_engine

CONTACT = "5521999998888"


async def _seed_instance(database: Database, tenant_id: str, instance: str) -> None:
    engine = create_async_engine(database.owner_url)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text("SELECT set_config('app.current_tenant_id', :v, true)"),
                {"v": tenant_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO channel_instances "
                    "(id, tenant_id, provider, instance_name) "
                    "VALUES (:id, :tenant_id, 'evolution', :instance) "
                    "ON CONFLICT (provider, instance_name) DO NOTHING"
                ),
                {"id": str(uuid.uuid4()), "tenant_id": tenant_id, "instance": instance},
            )
    finally:
        await engine.dispose()


@pytest.fixture(scope="module")
def fake_channel() -> FakeChannel:
    return FakeChannel()


@pytest.fixture(scope="module")
def client(database: Database, fake_channel: FakeChannel) -> Iterator[TestClient]:
    asyncio.run(_seed_instance(database, database.tenant_a, "brokerage-a"))
    asyncio.run(_seed_instance(database, database.tenant_b, "brokerage-b"))
    reset_app_engine()
    app = create_app()
    app.dependency_overrides[get_channel] = lambda: fake_channel
    with TestClient(app) as test_client:
        yield test_client


def _payload(instance: str = "brokerage-a", message_id: str = "MSG1") -> dict[str, Any]:
    return {
        "event": "messages.upsert",
        "instance": instance,
        "data": {
            "key": {
                "remoteJid": f"{CONTACT}@s.whatsapp.net",
                "fromMe": False,
                "id": message_id,
            },
            "pushName": "Maria",
            "message": {"conversation": "Olá!"},
        },
    }


def test_webhook_persists_with_tenant_and_replies(
    client: TestClient, database: Database, fake_channel: FakeChannel
) -> None:
    headers = {"X-Webhook-Secret": database.webhook_secret}
    response = client.post("/webhooks/whatsapp/evolution", json=_payload(), headers=headers)
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "processed"}
    assert fake_channel.sent[-1][0] == "brokerage-a"
    assert fake_channel.sent[-1][1] == CONTACT

    async def check() -> None:
        engine = create_async_engine(database.app_url)
        try:
            async with engine.connect() as connection:
                async with connection.begin():
                    await connection.execute(
                        text("SELECT set_config('app.current_tenant_id', :v, true)"),
                        {"v": database.tenant_a},
                    )
                    rows = (
                        await connection.execute(
                            text(
                                "SELECT direction, body FROM messages "
                                "ORDER BY created_at, direction"
                            )
                        )
                    ).all()
                    directions = [row.direction for row in rows]
                    assert "inbound" in directions
                    assert "outbound" in directions
                async with connection.begin():
                    # Brokerage B sees none of A's conversations.
                    await connection.execute(
                        text("SELECT set_config('app.current_tenant_id', :v, true)"),
                        {"v": database.tenant_b},
                    )
                    count = (
                        await connection.execute(
                            text("SELECT count(*) FROM conversations WHERE contact_id = :contact"),
                            {"contact": CONTACT},
                        )
                    ).scalar_one()
                    assert count == 0
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_webhook_duplicate_is_deduped(
    client: TestClient, database: Database, fake_channel: FakeChannel
) -> None:
    headers = {"X-Webhook-Secret": database.webhook_secret}
    before = len(fake_channel.sent)
    response = client.post("/webhooks/whatsapp/evolution", json=_payload(), headers=headers)
    assert response.status_code == 200
    assert response.json() == {"status": "duplicate"}
    assert len(fake_channel.sent) == before  # no second reply


def test_webhook_rejects_wrong_secret_and_unknown_instance(
    client: TestClient, database: Database
) -> None:
    wrong = client.post(
        "/webhooks/whatsapp/evolution",
        json=_payload(message_id="MSG2"),
        headers={"X-Webhook-Secret": "wrong"},
    )
    assert wrong.status_code == 401

    unknown = client.post(
        "/webhooks/whatsapp/evolution",
        json=_payload(instance="no-such-instance", message_id="MSG3"),
        headers={"X-Webhook-Secret": database.webhook_secret},
    )
    assert unknown.status_code == 404

    ignored = client.post(
        "/webhooks/whatsapp/evolution",
        json={"event": "connection.update", "instance": "brokerage-a"},
        headers={"X-Webhook-Secret": database.webhook_secret},
    )
    assert ignored.status_code == 200
    assert ignored.json() == {"status": "ignored"}
