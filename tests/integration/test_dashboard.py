"""Dashboard read API on real PostgreSQL (issue #29).

Seeded rows are synthetic fixture data (competence 2099-01 isolates the
commission sums from other tests sharing the session database); asserted
numbers are the fixture's own sums, never measurements. Every endpoint is
checked for tenant isolation: brokerage B never sees A's rows, and A's
client file answers 404 to B.
"""

import asyncio
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.main import create_app
from tests.integration.conftest import Database, reset_app_engine
from tests.integration.test_orchestrator import _admin_headers

COMPETENCE = "2099-01"


async def _seed(database: Database, tenant_id: str, marker: str, commission: int) -> dict[str, str]:
    ids = {name: str(uuid.uuid4()) for name in ("client", "policy", "conversation", "claim")}
    engine = create_async_engine(database.owner_url)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text("SELECT set_config('app.current_tenant_id', :v, true)"),
                {"v": tenant_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO clients (id, tenant_id, name, email) "
                    "VALUES (:id, :t, :name, :email)"
                ),
                {
                    "id": ids["client"],
                    "t": tenant_id,
                    "name": f"Dashboard Fixture {marker}",
                    "email": f"fixture-{marker.lower()}@example.com",
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO policies (id, tenant_id, client_id, insurer, "
                    "policy_number, product, status, premium_cents) VALUES "
                    "(:id, :t, :c, 'Fixture Seguros', :number, 'auto', 'active', 240000)"
                ),
                {
                    "id": ids["policy"],
                    "t": tenant_id,
                    "c": ids["client"],
                    "number": f"DASH-{marker}-1",
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO conversations (id, tenant_id, contact_id, client_id, "
                    "status, last_message_at) VALUES (:id, :t, :contact, :c, 'bot', now())"
                ),
                {
                    "id": ids["conversation"],
                    "t": tenant_id,
                    "contact": f"5511{marker}0000000"[:13],
                    "c": ids["client"],
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO claims (id, tenant_id, conversation_id, client_id, "
                    "policy_id, claim_type, severity, stage, description, protocol) "
                    "VALUES (:id, :t, :conv, :c, :p, 'collision', 'severe', "
                    "'escalated', :desc, :protocol)"
                ),
                {
                    "id": ids["claim"],
                    "t": tenant_id,
                    "conv": ids["conversation"],
                    "c": ids["client"],
                    "p": ids["policy"],
                    "desc": f"fixture claim {marker}",
                    "protocol": f"DASH-{marker}",
                },
            )
            # Matched, consistent commission row.
            await connection.execute(
                text(
                    "INSERT INTO commissions (id, tenant_id, policy_id, client_id, "
                    "insurer, policy_number, competence, premium_cents, "
                    "commission_cents, external_id) VALUES (:id, :t, :p, :c, "
                    "'Fixture Seguros', :number, :comp, 240000, :commission, :ext)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "t": tenant_id,
                    "p": ids["policy"],
                    "c": ids["client"],
                    "number": f"DASH-{marker}-1",
                    "comp": COMPETENCE,
                    "commission": commission,
                    "ext": f"dash-{marker}-ok",
                },
            )
            # Unmatched + nonpositive divergence row.
            await connection.execute(
                text(
                    "INSERT INTO commissions (id, tenant_id, insurer, policy_number, "
                    "competence, premium_cents, commission_cents, external_id) "
                    "VALUES (:id, :t, 'Fixture Seguros', :number, :comp, 10000, 0, :ext)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "t": tenant_id,
                    "number": f"DASH-{marker}-UNKNOWN",
                    "comp": COMPETENCE,
                    "ext": f"dash-{marker}-unmatched",
                },
            )
            # Premium-mismatch divergence row (linked policy premium 240000).
            await connection.execute(
                text(
                    "INSERT INTO commissions (id, tenant_id, policy_id, insurer, "
                    "policy_number, competence, premium_cents, commission_cents, "
                    "external_id) VALUES (:id, :t, :p, 'Fixture Seguros', :number, "
                    ":comp, 99900, 5000, :ext)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "t": tenant_id,
                    "p": ids["policy"],
                    "number": f"DASH-{marker}-1",
                    "comp": COMPETENCE,
                    "ext": f"dash-{marker}-mismatch",
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO client_facts (id, tenant_id, client_id, kind, fact, "
                    "source) VALUES (:id, :t, :c, 'preference', :fact, 'broker')"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "t": tenant_id,
                    "c": ids["client"],
                    "fact": f"fixture fact {marker}",
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO messages (id, tenant_id, conversation_id, direction, "
                    "kind, body, status) VALUES (:id, :t, :conv, 'system', 'route', "
                    ":body, 'recorded')"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "t": tenant_id,
                    "conv": ids["conversation"],
                    "body": f"route:fixture-{marker}",
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO llm_calls (id, tenant_id, conversation_id, purpose, "
                    "model, prompt_tokens, completion_tokens, cost_cents) VALUES "
                    "(:id, :t, :conv, 'fixture', 'fixture-model', 10, 5, 1.2500)"
                ),
                {"id": str(uuid.uuid4()), "t": tenant_id, "conv": ids["conversation"]},
            )
            await connection.execute(
                text(
                    "INSERT INTO channel_instances (id, tenant_id, provider, "
                    "instance_name) VALUES (:id, :t, 'evolution', :instance) "
                    "ON CONFLICT (provider, instance_name) DO NOTHING"
                ),
                {"id": str(uuid.uuid4()), "t": tenant_id, "instance": f"dash-{marker.lower()}"},
            )
    finally:
        await engine.dispose()
    return ids


@pytest.fixture(scope="module")
def seeded(database: Database) -> dict[str, dict[str, str]]:
    return {
        "a": asyncio.run(_seed(database, database.tenant_a, "A", 48000)),
        "b": asyncio.run(_seed(database, database.tenant_b, "B", 77700)),
    }


@pytest.fixture(scope="module")
def client(database: Database, seeded: dict[str, dict[str, str]]) -> Iterator[TestClient]:
    reset_app_engine()
    with TestClient(create_app()) as test_client:
        yield test_client


def _get(client: TestClient, path: str, headers: dict[str, str]) -> Any:
    response = client.get(path, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_dashboard_requires_token(client: TestClient) -> None:
    assert client.get("/dashboard/overview").status_code == 401
    assert client.get("/dashboard/claims").status_code == 401


def test_overview_and_commissions_are_tenant_scoped(
    client: TestClient, database: Database, seeded: dict[str, dict[str, str]]
) -> None:
    headers_a = _admin_headers(client, database, database.email_a)
    headers_b = _admin_headers(client, database, database.email_b)

    overview_a = _get(client, f"/dashboard/overview?competence={COMPETENCE}", headers_a)
    # Fixture sums: 48000 + 0 + 5000 commission, 240000+10000+99900 premium.
    assert overview_a["commission_rows"] == 3
    assert overview_a["commission_cents"] == 53000
    assert overview_a["premium_cents"] == 349900
    assert overview_a["divergences"] == 2
    assert overview_a["claims_escalated"] >= 1
    assert overview_a["clients_total"] >= 1

    overview_b = _get(client, f"/dashboard/overview?competence={COMPETENCE}", headers_b)
    assert overview_b["commission_cents"] == 82700  # B's fixture only
    assert overview_b["commission_rows"] == 3

    commissions_a = _get(client, f"/dashboard/commissions?competence={COMPETENCE}", headers_a)
    assert commissions_a["total_commission_cents"] == 53000
    assert commissions_a["insurers"] == [
        {
            "insurer": "Fixture Seguros",
            "rows": 3,
            "premium_cents": 349900,
            "commission_cents": 53000,
            "divergences": 2,
        }
    ]
    divergences = commissions_a["divergences"]
    assert divergences["total"] == 2
    reasons = sorted(tuple(sorted(item["reasons"])) for item in divergences["items"])
    assert reasons == [
        ("nonpositive_commission", "unmatched_policy"),
        ("premium_mismatch",),
    ]
    assert all("DASH-B" not in (item["policy_number"] or "") for item in divergences["items"])

    # Pagination + insurer filter.
    page = _get(
        client,
        f"/dashboard/commissions?competence={COMPETENCE}&limit=1&offset=1",
        headers_a,
    )
    assert page["divergences"]["total"] == 2
    assert len(page["divergences"]["items"]) == 1
    filtered = _get(
        client,
        f"/dashboard/commissions?competence={COMPETENCE}&insurer=Nope",
        headers_a,
    )
    assert filtered["insurers"] == []
    assert filtered["divergences"]["total"] == 0


def test_claims_clients_and_client_file_isolation(
    client: TestClient, database: Database, seeded: dict[str, dict[str, str]]
) -> None:
    headers_a = _admin_headers(client, database, database.email_a)
    headers_b = _admin_headers(client, database, database.email_b)
    claim_a, claim_b = seeded["a"]["claim"], seeded["b"]["claim"]

    escalated_a = _get(client, "/dashboard/claims?stage=escalated&limit=200", headers_a)
    ids_a = [item["id"] for item in escalated_a["items"]]
    assert claim_a in ids_a
    assert claim_b not in ids_a
    active_b = _get(client, "/dashboard/claims?limit=200", headers_b)
    assert claim_b in [item["id"] for item in active_b["items"]]
    assert claim_a not in [item["id"] for item in active_b["items"]]

    found = _get(client, "/dashboard/clients?search=Dashboard%20Fixture%20A", headers_a)
    assert [item["id"] for item in found["items"]] == [seeded["a"]["client"]]
    row = found["items"][0]
    assert row["policies_active"] == 1
    assert row["claims_active"] == 1
    assert row["last_conversation_at"] is not None
    # B searching A's fixture name finds nothing.
    assert (
        _get(client, "/dashboard/clients?search=Dashboard%20Fixture%20A", headers_b)["items"] == []
    )

    file_a = _get(client, f"/dashboard/clients/{seeded['a']['client']}", headers_a)
    assert file_a["client"]["name"] == "Dashboard Fixture A"
    assert [p["policy_number"] for p in file_a["policies"]] == ["DASH-A-1"]
    assert [c["id"] for c in file_a["claims"]] == [claim_a]
    assert [c["id"] for c in file_a["conversations"]] == [seeded["a"]["conversation"]]
    assert [f["fact"] for f in file_a["facts"]] == ["fixture fact A"]
    # Cross-tenant client file is 404, existence not leaked.
    assert (
        client.get(f"/dashboard/clients/{seeded['a']['client']}", headers=headers_b).status_code
        == 404
    )


def test_agent_status_and_logs_are_tenant_scoped(
    client: TestClient, database: Database, seeded: dict[str, dict[str, str]]
) -> None:
    headers_a = _admin_headers(client, database, database.email_a)
    headers_b = _admin_headers(client, database, database.email_b)

    agent_a = _get(client, "/dashboard/agent", headers_a)
    assert "dash-a" in [c["instance_name"] for c in agent_a["channels"]]
    assert "dash-b" not in [c["instance_name"] for c in agent_a["channels"]]
    details = [log["detail"] for log in agent_a["recent_logs"]]
    assert "route:fixture-A" in details
    assert "route:fixture-B" not in details
    assert Decimal(str(agent_a["llm_cost_cents_30d"])) >= Decimal("1.25")
    assert agent_a["last_llm_call_at"] is not None

    agent_b = _get(client, "/dashboard/agent", headers_b)
    assert "route:fixture-A" not in [log["detail"] for log in agent_b["recent_logs"]]
