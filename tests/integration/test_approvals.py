"""Approvals queue E2E on real PostgreSQL (issue #30).

Per kind: the action is blocked while pending, executes on approve, is
discarded on reject, and audit rows are written. Expired approvals never
execute. Cross-tenant list/get/approve/reject are empty/404. The fake
invoice provider and fake WhatsApp channel prove gating and execution,
not real Focus NFe issuance or real WhatsApp delivery (still owed).
Seeded numbers are fixture data, never measurements.
"""

import asyncio
import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.api.routes.admin import get_invoice_provider
from app.api.routes.webhooks import get_channel
from app.core.config import get_settings
from app.main import create_app
from app.services.channels.fake import FakeChannel
from app.services.invoicing import FakeInvoiceProvider, InvoiceError
from tests.integration.conftest import Database, reset_app_engine
from tests.integration.test_orchestrator import _admin_headers

BROKER_NUMBER = "5511999990000"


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
                    "INSERT INTO channel_instances (id, tenant_id, provider, "
                    "instance_name) VALUES (:id, :t, 'evolution', :instance) "
                    "ON CONFLICT (provider, instance_name) DO NOTHING"
                ),
                {"id": str(uuid.uuid4()), "t": tenant_id, "instance": instance},
            )
    finally:
        await engine.dispose()


async def _seed_claim(database: Database, tenant_id: str, marker: str) -> tuple[str, str]:
    conversation_id, claim_id = str(uuid.uuid4()), str(uuid.uuid4())
    engine = create_async_engine(database.owner_url)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text("SELECT set_config('app.current_tenant_id', :v, true)"),
                {"v": tenant_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO conversations (id, tenant_id, contact_id, status) "
                    "VALUES (:id, :t, :contact, 'bot')"
                ),
                {"id": conversation_id, "t": tenant_id, "contact": f"5511777{marker}0000"},
            )
            await connection.execute(
                text(
                    "INSERT INTO claims (id, tenant_id, conversation_id, stage, "
                    "description, protocol) VALUES (:id, :t, :conv, 'open', "
                    ":desc, :protocol)"
                ),
                {
                    "id": claim_id,
                    "t": tenant_id,
                    "conv": conversation_id,
                    "desc": f"approval fixture claim {marker}",
                    "protocol": f"APPR-{marker}",
                },
            )
    finally:
        await engine.dispose()
    return claim_id, conversation_id


async def _seed_approval(
    database: Database,
    tenant_id: str,
    *,
    created_at: datetime,
    expires_at: datetime,
) -> str:
    approval_id = str(uuid.uuid4())
    engine = create_async_engine(database.owner_url)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text("SELECT set_config('app.current_tenant_id', :v, true)"),
                {"v": tenant_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO approval_requests (id, tenant_id, kind, payload, "
                    "status, expires_at, created_at, updated_at) VALUES "
                    "(:id, :t, 'daily_report', CAST(:payload AS jsonb), 'pending', "
                    ":expires, :created, :created)"
                ),
                {
                    "id": approval_id,
                    "t": tenant_id,
                    "payload": '{"report_date": "2099-01-01", "text": "fixture report"}',
                    "expires": expires_at,
                    "created": created_at,
                },
            )
    finally:
        await engine.dispose()
    return approval_id


@pytest.fixture(scope="module")
def fake_channel() -> FakeChannel:
    return FakeChannel()


@pytest.fixture(scope="module")
def fake_provider() -> FakeInvoiceProvider:
    return FakeInvoiceProvider()


@pytest.fixture(scope="module")
def client(
    database: Database,
    fake_channel: FakeChannel,
    fake_provider: FakeInvoiceProvider,
) -> Iterator[TestClient]:
    asyncio.run(_seed_instance(database, database.tenant_a, "approvals-a"))
    asyncio.run(_seed_instance(database, database.tenant_b, "approvals-b"))
    os.environ["APPROVAL_NOTIFY_WHATSAPP_NUMBER"] = BROKER_NUMBER
    get_settings.cache_clear()
    reset_app_engine()
    app = create_app()
    app.dependency_overrides[get_channel] = lambda: fake_channel
    app.dependency_overrides[get_invoice_provider] = lambda: fake_provider
    with TestClient(app) as test_client:
        yield test_client


def _audit_actions(client: TestClient, approval_id: str, headers: dict[str, str]) -> list[str]:
    response = client.get(f"/dashboard/approvals/{approval_id}", headers=headers)
    assert response.status_code == 200, response.text
    return [row["action"] for row in response.json()["audit"]]


def _import_and_request_invoice(
    client: TestClient, headers: dict[str, str], competence: str
) -> dict[str, Any]:
    csv = (
        "Seguradora;Apólice;Cliente;Competência;Prêmio;Comissão\n"
        f"Approval Seguros;APPR-1;Fixture Client;{competence[5:]}/{competence[:4]};"
        "1.000,00;200,00\n"
    )
    imported = client.post(
        "/admin/commissions/import",
        headers={**headers, "Content-Type": "text/csv"},
        content=csv.encode(),
    )
    assert imported.status_code == 200, imported.text
    response = client.post(
        "/admin/invoices",
        headers=headers,
        json={"insurer": "Approval Seguros", "competence": competence},
    )
    assert response.status_code == 202, response.text
    return response.json()


def test_invoice_blocked_while_pending_and_discarded_on_reject(
    client: TestClient,
    database: Database,
    fake_provider: FakeInvoiceProvider,
) -> None:
    headers_a = _admin_headers(client, database, database.email_a)
    headers_b = _admin_headers(client, database, database.email_b)
    issued_before = list(fake_provider.issued)

    approval = _import_and_request_invoice(client, headers_a, "2099-02")
    assert approval["status"] == "pending"
    assert fake_provider.issued == issued_before  # blocked while pending

    # Cross-tenant: invisible in list, 404 on get/approve/reject.
    list_b = client.get("/dashboard/approvals?limit=200", headers=headers_b).json()
    assert approval["id"] not in [row["id"] for row in list_b["items"]]
    assert (
        client.get(f"/dashboard/approvals/{approval['id']}", headers=headers_b).status_code == 404
    )
    assert (
        client.post(
            f"/dashboard/approvals/{approval['id']}/approve", headers=headers_b, json={}
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/dashboard/approvals/{approval['id']}/reject", headers=headers_b, json={}
        ).status_code
        == 404
    )
    assert fake_provider.issued == issued_before

    rejected = client.post(
        f"/dashboard/approvals/{approval['id']}/reject",
        headers=headers_a,
        json={"note": "fixture reject"},
    )
    assert rejected.status_code == 200, rejected.text
    body = rejected.json()
    assert body["status"] == "rejected"
    assert body["execution_status"] == "discarded"
    assert body["decided_by"] is not None
    assert body["decision_note"] == "fixture reject"
    assert fake_provider.issued == issued_before  # discarded, never executed
    assert _audit_actions(client, approval["id"], headers_a) == [
        "created",
        "rejected",
        "discarded",
    ]
    # A decided approval cannot be decided again.
    assert (
        client.post(
            f"/dashboard/approvals/{approval['id']}/approve", headers=headers_a, json={}
        ).status_code
        == 409
    )
    invoices = client.get("/admin/invoices", headers=headers_a).json()
    row = next(item for item in invoices if item["competence"] == "2099-02")
    assert row["status"] == "pending_approval"


def test_invoice_executor_failure_is_visible(
    client: TestClient,
    database: Database,
    fake_provider: FakeInvoiceProvider,
) -> None:
    headers_a = _admin_headers(client, database, database.email_a)
    approval = _import_and_request_invoice(client, headers_a, "2099-03")
    fake_provider.fail_with = InvoiceError("fixture provider failure")
    try:
        approved = client.post(
            f"/dashboard/approvals/{approval['id']}/approve",
            headers=headers_a,
            json={},
        )
    finally:
        fake_provider.fail_with = None
    assert approved.status_code == 200, approved.text
    body = approved.json()
    assert body["status"] == "approved"
    assert body["execution_status"] == "failed"
    assert "fixture provider failure" in body["execution_error"]
    assert _audit_actions(client, approval["id"], headers_a) == [
        "created",
        "approved",
        "execution_failed",
    ]
    invoices = client.get("/admin/invoices", headers=headers_a).json()
    row = next(item for item in invoices if item["competence"] == "2099-03")
    assert row["status"] == "failed"


def test_claim_escalation_approve_and_reject(client: TestClient, database: Database) -> None:
    headers_a = _admin_headers(client, database, database.email_a)
    headers_b = _admin_headers(client, database, database.email_b)

    claim_id, conversation_id = asyncio.run(_seed_claim(database, database.tenant_a, "1"))
    # Cross-tenant escalate is 404.
    assert client.post(f"/admin/claims/{claim_id}/escalate", headers=headers_b).status_code == 404
    approval = client.post(f"/admin/claims/{claim_id}/escalate", headers=headers_a)
    assert approval.status_code == 202, approval.text
    approval_id = approval.json()["id"]
    # Blocked while pending: claim still open, conversation still bot-owned.
    claim = client.get(f"/admin/claims/{claim_id}", headers=headers_a).json()
    assert claim["stage"] == "open"

    approved = client.post(
        f"/dashboard/approvals/{approval_id}/approve", headers=headers_a, json={}
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["execution_status"] == "executed"
    claim = client.get(f"/admin/claims/{claim_id}", headers=headers_a).json()
    assert claim["stage"] == "escalated"
    conversation = client.get(f"/admin/conversations/{conversation_id}", headers=headers_a).json()
    assert conversation["status"] == "human"
    assert _audit_actions(client, approval_id, headers_a) == [
        "created",
        "approved",
        "executed",
    ]

    claim2_id, _ = asyncio.run(_seed_claim(database, database.tenant_a, "2"))
    approval2 = client.post(f"/admin/claims/{claim2_id}/escalate", headers=headers_a)
    assert approval2.status_code == 202, approval2.text
    rejected = client.post(
        f"/dashboard/approvals/{approval2.json()['id']}/reject",
        headers=headers_a,
        json={},
    )
    assert rejected.json()["execution_status"] == "discarded"
    claim2 = client.get(f"/admin/claims/{claim2_id}", headers=headers_a).json()
    assert claim2["stage"] == "open"  # discarded: never escalated


def test_daily_report_approve_sends_reject_discards(
    client: TestClient, database: Database, fake_channel: FakeChannel
) -> None:
    headers_a = _admin_headers(client, database, database.email_a)
    sent_before = len(fake_channel.sent)

    created = client.post("/dashboard/approvals/daily-report", headers=headers_a)
    assert created.status_code == 201, created.text
    approval = created.json()
    assert approval["kind"] == "daily_report"
    assert "Relatório diário" in approval["payload"]["text"]
    assert len(fake_channel.sent) == sent_before  # blocked while pending

    approved = client.post(
        f"/dashboard/approvals/{approval['id']}/approve", headers=headers_a, json={}
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["execution_status"] == "executed"
    assert len(fake_channel.sent) == sent_before + 1
    instance, number, text_sent = fake_channel.sent[-1]
    assert number == BROKER_NUMBER
    assert "Relatório diário" in text_sent
    assert _audit_actions(client, approval["id"], headers_a) == [
        "created",
        "approved",
        "executed",
    ]

    created2 = client.post("/dashboard/approvals/daily-report", headers=headers_a)
    rejected = client.post(
        f"/dashboard/approvals/{created2.json()['id']}/reject",
        headers=headers_a,
        json={},
    )
    assert rejected.json()["execution_status"] == "discarded"
    assert len(fake_channel.sent) == sent_before + 1  # nothing more sent


def test_expired_approval_never_executes(
    client: TestClient, database: Database, fake_channel: FakeChannel
) -> None:
    headers_a = _admin_headers(client, database, database.email_a)
    now = datetime.now(UTC)
    # Simulated clock: created 80h ago, expired 8h ago (default expiry 72h).
    approval_id = asyncio.run(
        _seed_approval(
            database,
            database.tenant_a,
            created_at=now - timedelta(hours=80),
            expires_at=now - timedelta(hours=8),
        )
    )
    sent_before = len(fake_channel.sent)
    response = client.post(
        f"/dashboard/approvals/{approval_id}/approve", headers=headers_a, json={}
    )
    assert response.status_code == 409, response.text
    assert len(fake_channel.sent) == sent_before  # never executed
    detail = client.get(f"/dashboard/approvals/{approval_id}", headers=headers_a).json()
    assert detail["status"] == "expired"
    assert detail["execution_status"] == "discarded"
    assert [row["action"] for row in detail["audit"]] == ["expired", "discarded"]


def test_stale_approval_notifies_broker_once(
    client: TestClient, database: Database, fake_channel: FakeChannel
) -> None:
    headers_a = _admin_headers(client, database, database.email_a)
    now = datetime.now(UTC)
    # Waiting 10h: beyond the 4h notify threshold, inside the 72h expiry.
    approval_id = asyncio.run(
        _seed_approval(
            database,
            database.tenant_a,
            created_at=now - timedelta(hours=10),
            expires_at=now + timedelta(hours=62),
        )
    )
    sent_before = len(fake_channel.sent)
    sweep = client.post("/dashboard/approvals/notify-stale", headers=headers_a)
    assert sweep.status_code == 200, sweep.text
    assert sweep.json()["notified"] >= 1
    new_messages = fake_channel.sent[sent_before:]
    assert any(
        number == BROKER_NUMBER and "aguardando sua decisão" in text_sent
        for _, number, text_sent in new_messages
    )
    detail = client.get(f"/dashboard/approvals/{approval_id}", headers=headers_a).json()
    assert detail["notified_at"] is not None
    assert "notified" in [row["action"] for row in detail["audit"]]

    # Second sweep does not re-notify the same approval.
    sent_before = len(fake_channel.sent)
    sweep2 = client.post("/dashboard/approvals/notify-stale", headers=headers_a)
    assert sweep2.status_code == 200, sweep2.text
    assert len(fake_channel.sent) == sent_before
