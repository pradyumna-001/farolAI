"""Admin API flow on real PostgreSQL: login, CRUD, tenant isolation."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.integration.conftest import Database, reset_app_engine


@pytest.fixture(scope="module")
def client(database: Database) -> Iterator[TestClient]:
    # Context manager keeps one event-loop portal for all requests, so
    # pooled asyncpg connections stay bound to a live loop.
    reset_app_engine()
    with TestClient(create_app()) as test_client:
        yield test_client


def _login(client: TestClient, database: Database, email: str) -> dict[str, str]:
    response = client.post(
        "/auth/login",
        json={"email": email, "password": database.admin_password},
    )
    assert response.status_code == 200, response.text
    token = response.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_login_rejects_wrong_password_and_unknown_email_identically(
    client: TestClient, database: Database
) -> None:
    wrong = client.post(
        "/auth/login",
        json={"email": database.email_a, "password": "not-the-password"},
    )
    unknown = client.post(
        "/auth/login",
        json={"email": "nobody@example.com", "password": "not-the-password"},
    )
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_admin_routes_require_a_valid_token(client: TestClient) -> None:
    assert client.get("/admin/clients").status_code == 401
    headers = {"Authorization": "Bearer not-a-token"}
    assert client.get("/admin/clients", headers=headers).status_code == 401


def test_client_and_policy_crud_is_tenant_isolated(client: TestClient, database: Database) -> None:
    headers_a = _login(client, database, database.email_a)
    headers_b = _login(client, database, database.email_b)

    created = client.post(
        "/admin/clients",
        headers=headers_a,
        json={"name": "Maria Silva", "document": "123.456.789-09"},
    )
    assert created.status_code == 201, created.text
    client_a = created.json()
    assert client_a["tenant_id"] == database.tenant_a
    assert client_a["document"] == "12345678909"  # digits only

    duplicate = client.post(
        "/admin/clients",
        headers=headers_a,
        json={"name": "Maria Again", "document": "12345678909"},
    )
    assert duplicate.status_code == 409

    # Brokerage B: list does not contain A's client, direct read is 404,
    # and so are cross-tenant update/delete (existence is not leaked).
    list_b = client.get("/admin/clients", headers=headers_b)
    assert list_b.status_code == 200
    assert client_a["id"] not in [row["id"] for row in list_b.json()]
    assert client.get(f"/admin/clients/{client_a['id']}", headers=headers_b).status_code == 404
    assert (
        client.patch(
            f"/admin/clients/{client_a['id']}",
            headers=headers_b,
            json={"name": "hijacked"},
        ).status_code
        == 404
    )
    assert client.delete(f"/admin/clients/{client_a['id']}", headers=headers_b).status_code == 404

    policy = client.post(
        "/admin/policies",
        headers=headers_a,
        json={
            "client_id": client_a["id"],
            "insurer": "Example Seguros",
            "policy_number": "AUTO-001",
            "product": "auto",
            "status": "active",
            "starts_on": "2026-01-01",
            "ends_on": "2027-01-01",
            "premium_cents": 240000,
        },
    )
    assert policy.status_code == 201, policy.text
    policy_a = policy.json()

    # B cannot attach a policy to A's client, nor read A's policy.
    cross = client.post(
        "/admin/policies",
        headers=headers_b,
        json={
            "client_id": client_a["id"],
            "insurer": "Example Seguros",
            "policy_number": "AUTO-002",
            "product": "auto",
        },
    )
    assert cross.status_code == 404
    assert client.get(f"/admin/policies/{policy_a['id']}", headers=headers_b).status_code == 404

    updated = client.patch(
        f"/admin/policies/{policy_a['id']}",
        headers=headers_a,
        json={"status": "expired"},
    )
    assert updated.status_code == 200
    assert updated.json()["status"] == "expired"

    assert client.delete(f"/admin/policies/{policy_a['id']}", headers=headers_a).status_code == 204
    assert client.delete(f"/admin/clients/{client_a['id']}", headers=headers_a).status_code == 204
    assert client.get(f"/admin/clients/{client_a['id']}", headers=headers_a).status_code == 404
