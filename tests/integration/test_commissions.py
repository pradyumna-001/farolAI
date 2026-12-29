"""Commissions consolidation + invoice on real PostgreSQL (issue #13).

The CSV below is synthetic test data shaped like a Brazilian insurer
statement; a real portal CSV consolidation is still owed (ADR-003).
Totals asserted here are the CSV's own sums.
"""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.api.routes.admin import get_invoice_provider
from app.main import create_app
from app.services.invoicing import FakeInvoiceProvider
from tests.integration.conftest import Database, reset_app_engine
from tests.integration.test_orchestrator import _admin_headers

# Synthetic statement: commissions 480.00 + 200.10 + 119.90 = 800.00.
STATEMENT_CSV = """Seguradora;Apólice;Cliente;Competência;Prêmio;Comissão
Example Seguros;AUTO-1;Maria Silva;01/2027;2.400,00;480,00
Example Seguros;AUTO-2;João Souza;01/2027;1.000,50;200,10
Example Seguros;AUTO-3;Ana Lima;01/2027;599,50;119,90
Outra Seguradora;RES-1;Pedro Alves;01/2027;800,00;80,00
"""


@pytest.fixture(scope="module")
def fake_provider() -> FakeInvoiceProvider:
    return FakeInvoiceProvider()


@pytest.fixture(scope="module")
def client(database: Database, fake_provider: FakeInvoiceProvider) -> Iterator[TestClient]:
    reset_app_engine()
    app = create_app()
    app.dependency_overrides[get_invoice_provider] = lambda: fake_provider
    with TestClient(app) as test_client:
        yield test_client


def test_import_consolidation_and_invoice(
    client: TestClient, database: Database, fake_provider: FakeInvoiceProvider
) -> None:
    headers_a = _admin_headers(client, database, database.email_a)
    headers_b = _admin_headers(client, database, database.email_b)

    imported = client.post(
        "/admin/commissions/import",
        headers={**headers_a, "Content-Type": "text/csv"},
        content=STATEMENT_CSV.encode(),
    )
    assert imported.status_code == 200, imported.text
    assert imported.json() == {"imported": 4, "duplicates": 0, "errors": []}

    # Re-importing the same statement is idempotent.
    again = client.post(
        "/admin/commissions/import",
        headers={**headers_a, "Content-Type": "text/csv"},
        content=STATEMENT_CSV.encode(),
    )
    assert again.json() == {"imported": 0, "duplicates": 4, "errors": []}

    summary = client.get("/admin/commissions/summary?competence=2027-01", headers=headers_a)
    assert summary.status_code == 200, summary.text
    body = summary.json()
    by_insurer = {item["insurer"]: item for item in body["insurers"]}
    assert by_insurer["Example Seguros"]["rows"] == 3
    assert by_insurer["Example Seguros"]["commission_cents"] == 80000
    assert by_insurer["Example Seguros"]["premium_cents"] == 400000
    assert by_insurer["Outra Seguradora"]["commission_cents"] == 8000
    assert body["total_commission_cents"] == 88000

    # Brokerage B consolidates nothing of A's.
    summary_b = client.get(
        "/admin/commissions/summary?competence=2027-01", headers=headers_b
    ).json()
    assert summary_b["insurers"] == []
    assert summary_b["total_commission_cents"] == 0

    # Issuance is gated by the approvals queue (issue #30): requesting an
    # invoice enqueues a pending approval and does not call the provider.
    invoice = client.post(
        "/admin/invoices",
        headers=headers_a,
        json={"insurer": "Example Seguros", "competence": "2027-01"},
    )
    assert invoice.status_code == 202, invoice.text
    approval = invoice.json()
    assert approval["kind"] == "invoice_issue"
    assert approval["status"] == "pending"
    assert approval["payload"]["amount_cents"] == 80000
    assert fake_provider.issued == []

    approved = client.post(
        f"/dashboard/approvals/{approval['id']}/approve",
        headers=headers_a,
        json={},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"
    assert approved.json()["execution_status"] == "executed"
    assert fake_provider.issued == [("Example Seguros", "2027-01", 80000)]

    invoices = client.get("/admin/invoices", headers=headers_a).json()
    issued = next(row for row in invoices if row["competence"] == "2027-01")
    assert issued["amount_cents"] == 80000
    assert issued["status"] == "issued"
    assert issued["provider_invoice_id"] == "fake-nfse-1"

    duplicate = client.post(
        "/admin/invoices",
        headers=headers_a,
        json={"insurer": "Example Seguros", "competence": "2027-01"},
    )
    assert duplicate.status_code == 409

    empty = client.post(
        "/admin/invoices",
        headers=headers_a,
        json={"insurer": "Example Seguros", "competence": "2027-02"},
    )
    assert empty.status_code == 422
