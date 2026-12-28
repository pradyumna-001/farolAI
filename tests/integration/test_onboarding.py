"""Onboarding E2E on real PostgreSQL + fake channel (issue #10)."""

import asyncio
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.api.routes.webhooks import get_channel
from app.main import create_app
from app.services.channels.fake import FakeChannel
from tests.integration.conftest import Database, reset_app_engine
from tests.integration.test_claims_e2e import _send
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


def test_register_flow_lands_client_and_policy_under_tenant(
    client: TestClient, database: Database, fake_channel: FakeChannel
) -> None:
    contact = "5521555554444"
    headers_a = _admin_headers(client, database, database.email_a)
    headers_b = _admin_headers(client, database, database.email_b)

    _send(client, database, contact, "/register")
    assert "nome completo" in fake_channel.sent[-1][2]
    _send(client, database, contact, "Maria Silva")
    _send(client, database, contact, "123")  # invalid document, re-asked
    assert "validar" in fake_channel.sent[-1][2]
    _send(client, database, contact, "123.456.789-09")
    _send(client, database, contact, "maria@example.com")
    _send(client, database, contact, "Example Seguros")
    _send(client, database, contact, "auto")
    _send(client, database, contact, "AUTO-100")
    _send(client, database, contact, "31/12/2027")
    assert "Cadastro concluído" in fake_channel.sent[-1][2]

    clients_a = client.get("/admin/clients", headers=headers_a).json()
    maria = [c for c in clients_a if c["document"] == "12345678909"]
    assert len(maria) == 1
    assert maria[0]["tenant_id"] == database.tenant_a
    assert maria[0]["phone"] == contact

    policies_a = client.get("/admin/policies", headers=headers_a).json()
    mine = [p for p in policies_a if p["policy_number"] == "AUTO-100"]
    assert len(mine) == 1
    assert mine[0]["client_id"] == maria[0]["id"]
    assert mine[0]["ends_on"] == "2027-12-31"
    assert mine[0]["status"] == "active"

    # Brokerage B sees neither.
    clients_b = client.get("/admin/clients", headers=headers_b).json()
    assert "12345678909" not in [c["document"] for c in clients_b]


def test_cancel_creates_nothing(
    client: TestClient, database: Database, fake_channel: FakeChannel
) -> None:
    contact = "5521444443333"
    headers_a = _admin_headers(client, database, database.email_a)

    _send(client, database, contact, "/cadastrar")
    _send(client, database, contact, "João Cancelado")
    _send(client, database, contact, "/cancelar")
    assert "cancelado" in fake_channel.sent[-1][2]

    clients_a = client.get("/admin/clients", headers=headers_a).json()
    assert "João Cancelado" not in [c["name"] for c in clients_a]

    # After cancelling, a fresh registration can start again.
    _send(client, database, contact, "/register")
    assert "nome completo" in fake_channel.sent[-1][2]
    _send(client, database, contact, "/cancel")
