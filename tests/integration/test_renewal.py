"""Renewal cadence with simulated clock on real PostgreSQL (issue #11)."""

import asyncio
import uuid
from collections.abc import Iterator
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.api.routes.webhooks import get_channel
from app.main import create_app
from app.services.channels.fake import FakeChannel
from app.workers.renewal import run_renewal_cadence
from tests.integration.conftest import Database, reset_app_engine
from tests.integration.test_claims_e2e import _send
from tests.integration.test_orchestrator import _admin_headers
from tests.integration.test_webhook import _seed_instance

TODAY = date(2027, 1, 15)


async def _seed_policy(
    database: Database,
    *,
    name: str,
    phone: str | None,
    policy_number: str,
    ends_on: date,
) -> None:
    engine = create_async_engine(database.owner_url)
    client_id = str(uuid.uuid4())
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text("SELECT set_config('app.current_tenant_id', :v, true)"),
                {"v": database.tenant_a},
            )
            await connection.execute(
                text(
                    "INSERT INTO clients (id, tenant_id, name, phone) "
                    "VALUES (:id, :tenant_id, :name, :phone)"
                ),
                {
                    "id": client_id,
                    "tenant_id": database.tenant_a,
                    "name": name,
                    "phone": phone,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO policies "
                    "(id, tenant_id, client_id, insurer, policy_number, "
                    "product, status, ends_on) VALUES "
                    "(:id, :tenant_id, :client_id, 'Example Seguros', "
                    ":policy_number, 'auto', 'active', :ends_on)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "tenant_id": database.tenant_a,
                    "client_id": client_id,
                    "policy_number": policy_number,
                    "ends_on": ends_on,
                },
            )
    finally:
        await engine.dispose()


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


def test_cadence_60_30_idempotent_and_qualification(
    client: TestClient, database: Database, fake_channel: FakeChannel
) -> None:
    # 30-day window, 60-day window, outside window, and no-phone failure.
    asyncio.run(
        _seed_policy(
            database,
            name="Renata Trinta",
            phone="5521333332222",
            policy_number="REN-30",
            ends_on=TODAY + timedelta(days=30),
        )
    )
    asyncio.run(
        _seed_policy(
            database,
            name="Sessenta Dias",
            phone="5521222221111",
            policy_number="REN-60",
            ends_on=TODAY + timedelta(days=60),
        )
    )
    asyncio.run(
        _seed_policy(
            database,
            name="Fora Janela",
            phone="5521111110000",
            policy_number="REN-90",
            ends_on=TODAY + timedelta(days=90),
        )
    )
    asyncio.run(
        _seed_policy(
            database,
            name="Sem Telefone",
            phone=None,
            policy_number="REN-NOPHONE",
            ends_on=TODAY + timedelta(days=10),
        )
    )

    reset_app_engine()
    result = asyncio.run(run_renewal_cadence(TODAY, fake_channel))
    assert result.candidates == 3
    assert result.sent == 2
    assert result.failed == 1  # no-phone recorded as failed, not skipped

    sent_texts = [text for _, _, text in fake_channel.sent]
    assert any("REN-30" in text for text in sent_texts)
    assert any("REN-60" in text for text in sent_texts)
    assert not any("REN-90" in text for text in sent_texts)

    # Rerunning the same simulated day sends nothing again.
    before = len(fake_channel.sent)
    reset_app_engine()
    rerun = asyncio.run(run_renewal_cadence(TODAY, fake_channel))
    assert rerun.candidates == 0
    assert len(fake_channel.sent) == before

    # Client replies SIM -> qualified.
    reset_app_engine()
    _send(client, database, "5521333332222", "SIM, quero renovar")
    assert "cotação da renovação" in fake_channel.sent[-1][2]

    # The 60-day client declines.
    _send(client, database, "5521222221111", "não quero renovar")
    assert "obrigado pelo retorno" in fake_channel.sent[-1][2]

    async def check_statuses() -> None:
        engine = create_async_engine(database.app_url)
        try:
            async with engine.connect() as connection, connection.begin():
                await connection.execute(
                    text("SELECT set_config('app.current_tenant_id', :v, true)"),
                    {"v": database.tenant_a},
                )
                rows = (
                    await connection.execute(
                        text(
                            "SELECT p.policy_number, r.cadence_days, r.status "
                            "FROM renewal_outreach r "
                            "JOIN policies p ON p.id = r.policy_id "
                            "ORDER BY p.policy_number"
                        )
                    )
                ).all()
                by_policy = {row.policy_number: (row.cadence_days, row.status) for row in rows}
                assert by_policy["REN-30"] == (30, "qualified")
                assert by_policy["REN-60"] == (60, "declined")
                assert by_policy["REN-NOPHONE"] == (30, "failed")
        finally:
            await engine.dispose()

    asyncio.run(check_statuses())

    # Admin of brokerage B cannot see A's outreach through conversations.
    headers_b = _admin_headers(client, database, database.email_b)
    conversations_b = client.get("/admin/conversations", headers=headers_b).json()
    assert "5521333332222" not in [c["contact_id"] for c in conversations_b]
