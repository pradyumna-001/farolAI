"""Settings + audit trail on real PostgreSQL (dashboard screens #8/#9).

Seeded rows are synthetic fixture data. Audit fixture timestamps sit in
2020 so date-range filters isolate them from rows other test modules
create in the shared session database at real "now". Integration
credentials are sentinel env values: the settings payload must report
configured state without ever containing a sentinel. Channel-instance
fixture timestamps sit in 2099 so the active-instance choice is
deterministic regardless of instances other modules seed.
"""

import asyncio
import csv
import hashlib
import io
import json
import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.main import create_app
from tests.integration.conftest import Database, reset_app_engine
from tests.integration.test_orchestrator import _admin_headers

SENTINELS = {
    "EVOLUTION_API_KEY": "sentinel-evolution-key-0001",
    "FOCUS_NFE_TOKEN": "sentinel-focus-token-0002",
    "LLM_API_KEY": "sentinel-llm-key-0003",
    "LLM_MODEL": "fixture-model-x",
    "INVOICE_TAKER_DOCUMENT": "12345678000199",
}

RANGE = "date_from=2019-12-31T00:00:00Z&date_to=2020-01-10T00:00:00Z"


def _at(day: int) -> datetime:
    return datetime(2020, 1, day, 10, 0, tzinfo=UTC)


async def _seed(database: Database) -> dict[str, str]:
    ids = {
        name: str(uuid.uuid4())
        for name in (
            "approval",
            "audit_created",
            "audit_approved",
            "event_fixture",
            "event_system",
            "event_agent",
            "event_b",
        )
    }
    engine = create_async_engine(database.owner_url)
    try:
        async with engine.begin() as connection:
            admin_ids: dict[str, str] = {}
            for key, tenant_id, email in (
                ("a", database.tenant_a, database.email_a),
                ("b", database.tenant_b, database.email_b),
            ):
                await connection.execute(
                    text("SELECT set_config('app.current_tenant_id', :v, true)"),
                    {"v": tenant_id},
                )
                admin_ids[key] = str(
                    (
                        await connection.execute(
                            text("SELECT id FROM admin_users WHERE email = :email"),
                            {"email": email},
                        )
                    ).scalar_one()
                )
            ids["admin_a"] = admin_ids["a"]
            ids["admin_b"] = admin_ids["b"]

            await connection.execute(
                text("SELECT set_config('app.current_tenant_id', :v, true)"),
                {"v": database.tenant_a},
            )
            # Active instance older than the inactive one: the settings
            # screen must prefer active over merely most recent.
            await connection.execute(
                text(
                    "INSERT INTO channel_instances (id, tenant_id, provider, "
                    "instance_name, phone_number, is_active, created_at, updated_at) "
                    "VALUES (:id, :t, 'evolution', 'settings-a', '5511999991111', "
                    "true, '2099-01-01T00:00:00Z', '2099-01-01T00:00:00Z'), "
                    "(:id2, :t, 'evolution', 'settings-a-inactive', NULL, "
                    "false, '2099-06-01T00:00:00Z', '2099-06-01T00:00:00Z')"
                ),
                {"id": str(uuid.uuid4()), "id2": str(uuid.uuid4()), "t": database.tenant_a},
            )
            await connection.execute(
                text(
                    "INSERT INTO approval_requests (id, tenant_id, kind, payload, "
                    "status, decided_by, decided_at, expires_at, created_at, "
                    "updated_at) VALUES (:id, :t, 'daily_report', '{}'::jsonb, "
                    "'approved', :admin, :decided, :expires, :created, :decided)"
                ),
                {
                    "id": ids["approval"],
                    "t": database.tenant_a,
                    "admin": ids["admin_a"],
                    "created": _at(1),
                    "decided": _at(2),
                    "expires": _at(5),
                },
            )
            for row_id, actor, action, when in (
                (ids["audit_created"], None, "created", _at(1)),
                (ids["audit_approved"], ids["admin_a"], "approved", _at(2)),
            ):
                await connection.execute(
                    text(
                        "INSERT INTO approval_audit (id, tenant_id, approval_id, "
                        "actor_id, action, detail, created_at) VALUES "
                        "(:id, :t, :approval, :actor, :action, "
                        "CAST(:detail AS jsonb), :created)"
                    ),
                    {
                        "id": row_id,
                        "t": database.tenant_a,
                        "approval": ids["approval"],
                        "actor": actor,
                        "action": action,
                        "detail": json.dumps({"fixture": action}),
                        "created": when,
                    },
                )
            events_a = (
                (
                    ids["event_fixture"],
                    ids["admin_a"],
                    "human",
                    "fixture_event",
                    "fixture",
                    "=2+2 formula",
                    _at(3),
                ),
                (
                    ids["event_system"],
                    None,
                    "system",
                    "fixture_system",
                    "fixture",
                    "system fixture",
                    _at(4),
                ),
                (
                    ids["event_agent"],
                    None,
                    "agent",
                    "fixture_agent",
                    "fixture",
                    "agent fixture",
                    _at(5),
                ),
            )
            for row_id, actor, actor_type, action, entity_type, label, when in events_a:
                await connection.execute(
                    text(
                        "INSERT INTO audit_events (id, tenant_id, actor_id, "
                        "actor_type, action, entity_type, entity_label, detail, "
                        "created_at) VALUES (:id, :t, :actor, :actor_type, "
                        ":action, :entity_type, :label, CAST(:detail AS jsonb), "
                        ":created)"
                    ),
                    {
                        "id": row_id,
                        "t": database.tenant_a,
                        "actor": actor,
                        "actor_type": actor_type,
                        "action": action,
                        "entity_type": entity_type,
                        "label": label,
                        "detail": json.dumps({"fixture": action}),
                        "created": when,
                    },
                )

            await connection.execute(
                text("SELECT set_config('app.current_tenant_id', :v, true)"),
                {"v": database.tenant_b},
            )
            await connection.execute(
                text(
                    "INSERT INTO audit_events (id, tenant_id, actor_id, actor_type, "
                    "action, entity_type, entity_label, detail, created_at) VALUES "
                    "(:id, :t, :actor, 'human', 'fixture_event', 'fixture', "
                    "'B fixture label', '{}'::jsonb, :created)"
                ),
                {
                    "id": ids["event_b"],
                    "t": database.tenant_b,
                    "actor": ids["admin_b"],
                    "created": _at(3),
                },
            )
    finally:
        await engine.dispose()
    return ids


@pytest.fixture(scope="module")
def seeded(database: Database) -> dict[str, str]:
    return asyncio.run(_seed(database))


@pytest.fixture(scope="module")
def client(database: Database, seeded: dict[str, str]) -> Iterator[TestClient]:
    previous = {name: os.environ.get(name) for name in SENTINELS}
    os.environ.update(SENTINELS)
    os.environ.pop("AUDIT_RETENTION_YEARS", None)
    get_settings.cache_clear()
    reset_app_engine()
    with TestClient(create_app()) as test_client:
        yield test_client
    for name, value in previous.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    get_settings.cache_clear()
    reset_app_engine()


def _get(client: TestClient, path: str, headers: dict[str, str]) -> Any:
    response = client.get(path, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_settings_and_audit_require_token(client: TestClient) -> None:
    assert client.get("/dashboard/settings").status_code == 401
    assert client.get("/dashboard/audit").status_code == 401
    assert client.get("/dashboard/audit/export").status_code == 401
    assert client.patch("/dashboard/settings/profile", json={"name": "X"}).status_code == 401


def test_settings_shape_configured_state_and_no_secrets(
    client: TestClient, database: Database
) -> None:
    headers_a = _admin_headers(client, database, database.email_a)
    response = client.get("/dashboard/settings", headers=headers_a)
    assert response.status_code == 200, response.text
    for sentinel in SENTINELS.values():
        # The model name is non-secret detail and may appear; every
        # credential/document sentinel must not.
        if sentinel != SENTINELS["LLM_MODEL"]:
            assert sentinel not in response.text
    assert "password_hash" not in response.text
    assert database.webhook_secret not in response.text

    body = response.json()
    assert set(body) == {"tenant", "integrations", "team", "retention"}
    assert set(body["tenant"]) == {"id", "name", "slug", "created_at", "updated_at"}
    assert body["tenant"]["id"] == database.tenant_a
    assert body["tenant"]["slug"] == "brokerage-a"

    integrations = body["integrations"]
    assert [item["key"] for item in integrations] == [
        "whatsapp",
        "invoice_provider",
        "llm",
        "insurer_portals",
    ]
    for item in integrations:
        assert set(item) == {"key", "configured", "credentials_configured", "detail"}
    by_key = {item["key"]: item for item in integrations}
    assert by_key["whatsapp"]["configured"] is True
    assert by_key["whatsapp"]["credentials_configured"] is True
    assert by_key["whatsapp"]["detail"] == {
        "provider": "evolution",
        "instance_name": "settings-a",
        "phone_number": "5511999991111",
        "is_active": True,
    }
    assert by_key["invoice_provider"]["configured"] is True
    assert by_key["invoice_provider"]["credentials_configured"] is True
    assert by_key["invoice_provider"]["detail"] == {
        "provider": "focus_nfe",
        "environment": "sandbox",
        "taker_document_configured": True,
    }
    assert by_key["llm"]["configured"] is True
    assert by_key["llm"]["credentials_configured"] is True
    assert by_key["llm"]["detail"] == {"model": "fixture-model-x"}
    assert by_key["insurer_portals"]["configured"] is False
    assert by_key["insurer_portals"]["credentials_configured"] is False
    assert by_key["insurer_portals"]["detail"] == {"stored_credentials": 0}

    assert [member["email"] for member in body["team"]] == [database.email_a]
    assert set(body["team"][0]) == {"id", "email", "is_active", "created_at"}
    assert body["team"][0]["is_active"] is True

    assert body["retention"]["years"] == 5
    assert "5 anos" in body["retention"]["note"]
    assert "append-only" in body["retention"]["note"]

    headers_b = _admin_headers(client, database, database.email_b)
    body_b = _get(client, "/dashboard/settings", headers_b)
    assert body_b["tenant"]["slug"] == "brokerage-b"
    assert [member["email"] for member in body_b["team"]] == [database.email_b]


def test_profile_patch_persists_audits_and_validates(
    client: TestClient, database: Database
) -> None:
    headers_a = _admin_headers(client, database, database.email_a)
    response = client.patch(
        "/dashboard/settings/profile",
        json={"name": "  Brokerage A Renamed  ", "slug": "hacked-slug"},
        headers=headers_a,
    )
    assert response.status_code == 200, response.text
    tenant = response.json()
    assert set(tenant) == {"id", "name", "slug", "created_at", "updated_at"}
    assert tenant["name"] == "Brokerage A Renamed"
    assert tenant["slug"] == "brokerage-a"  # slug is immutable

    settings = _get(client, "/dashboard/settings", headers_a)
    assert settings["tenant"]["name"] == "Brokerage A Renamed"

    audit = _get(
        client,
        "/dashboard/audit?action=tenant_profile_updated&entity_type=tenant",
        headers_a,
    )
    renamed = [item for item in audit["items"] if item["detail"]["name"] == "Brokerage A Renamed"]
    assert len(renamed) == 1
    event = renamed[0]
    assert event["actor_type"] == "human"
    assert event["actor_email"] == database.email_a
    assert event["entity_id"] == database.tenant_a
    assert event["entity_label"] == "Brokerage A Renamed"
    assert event["detail"]["previous_name"] == "Brokerage A"

    for payload in ({"name": "   "}, {"name": "x" * 201}, {}):
        invalid = client.patch("/dashboard/settings/profile", json=payload, headers=headers_a)
        assert invalid.status_code == 422, invalid.text

    # Restore the fixture name for other modules sharing the database.
    restored = client.patch(
        "/dashboard/settings/profile", json={"name": "Brokerage A"}, headers=headers_a
    )
    assert restored.status_code == 200, restored.text


def test_audit_union_filters_and_isolation(
    client: TestClient, database: Database, seeded: dict[str, str]
) -> None:
    headers_a = _admin_headers(client, database, database.email_a)
    headers_b = _admin_headers(client, database, database.email_b)

    body = _get(client, f"/dashboard/audit?{RANGE}&limit=200", headers_a)
    assert set(body) == {"items", "total", "limit", "offset", "retention"}
    assert body["total"] == 5
    assert body["limit"] == 200
    assert body["offset"] == 0
    assert body["retention"]["years"] == 5
    assert [item["action"] for item in body["items"]] == [
        "fixture_agent",
        "fixture_system",
        "fixture_event",
        "approved",
        "created",
    ]
    by_action = {item["action"]: item for item in body["items"]}
    assert set(by_action["approved"]) == {
        "id",
        "at",
        "actor_type",
        "actor_id",
        "actor_email",
        "action",
        "entity_type",
        "entity_id",
        "entity_label",
        "detail",
    }
    approved = by_action["approved"]
    assert approved["id"] == seeded["audit_approved"]
    assert approved["actor_type"] == "human"
    assert approved["actor_id"] == seeded["admin_a"]
    assert approved["actor_email"] == database.email_a
    assert approved["entity_type"] == "approval"
    assert approved["entity_id"] == seeded["approval"]
    assert approved["entity_label"] == "daily_report"
    assert approved["detail"] == {"fixture": "approved"}

    created = by_action["created"]
    assert created["actor_type"] == "system"
    assert created["actor_id"] is None
    assert created["actor_email"] is None
    assert by_action["fixture_agent"]["actor_type"] == "agent"
    assert seeded["event_b"] not in [item["id"] for item in body["items"]]

    body_b = _get(client, f"/dashboard/audit?{RANGE}&limit=200", headers_b)
    assert body_b["total"] == 1
    assert body_b["items"][0]["id"] == seeded["event_b"]
    assert body_b["items"][0]["entity_label"] == "B fixture label"

    def actions(path: str) -> list[str]:
        return [item["action"] for item in _get(client, path, headers_a)["items"]]

    assert actions(f"/dashboard/audit?{RANGE}&action=approved") == ["approved"]
    assert actions(f"/dashboard/audit?{RANGE}&entity_type=approval") == ["approved", "created"]
    assert actions(f"/dashboard/audit?{RANGE}&entity_type=fixture") == [
        "fixture_agent",
        "fixture_system",
        "fixture_event",
    ]
    assert actions(f"/dashboard/audit?{RANGE}&actor_type=human") == [
        "fixture_event",
        "approved",
    ]
    assert actions(f"/dashboard/audit?{RANGE}&actor_type=system") == [
        "fixture_system",
        "created",
    ]
    # Inclusive bounds, naive values read as UTC.
    assert actions(
        "/dashboard/audit?date_from=2020-01-03T10:00:00&date_to=2020-01-03T10:00:00"
    ) == ["fixture_event"]

    page = _get(client, f"/dashboard/audit?{RANGE}&limit=2&offset=2", headers_a)
    assert page["total"] == 5
    assert [item["action"] for item in page["items"]] == ["fixture_event", "approved"]

    for path in (
        "/dashboard/audit?actor_type=agent",
        "/dashboard/audit?limit=0",
        "/dashboard/audit?limit=201",
        "/dashboard/audit?date_from=not-a-date",
    ):
        assert client.get(path, headers=headers_a).status_code == 422, path


def _export_rows(
    client: TestClient, path: str, headers: dict[str, str]
) -> tuple[Any, list[dict[str, str]]]:
    response = client.get(path, headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"] == 'attachment; filename="audit-export.csv"'
    assert response.headers["x-audit-export-truncated"] == "false"
    rows = list(csv.DictReader(io.StringIO(response.text)))
    return response, rows


def test_audit_export_csv_hash_injection_guard_and_self_audit(
    client: TestClient, database: Database, seeded: dict[str, str]
) -> None:
    headers_a = _admin_headers(client, database, database.email_a)
    headers_b = _admin_headers(client, database, database.email_b)

    response, rows = _export_rows(client, f"/dashboard/audit/export?{RANGE}", headers_a)
    header = response.text.splitlines()[0]
    assert header == (
        "at,actor_type,actor_email,action,entity_type,entity_id,entity_label,detail,row_hash"
    )
    assert [row["action"] for row in rows] == [
        "fixture_agent",
        "fixture_system",
        "fixture_event",
        "approved",
        "created",
    ]
    assert all(len(row["row_hash"]) == 64 for row in rows)
    assert all(all(c in "0123456789abcdef" for c in row["row_hash"]) for row in rows)
    # The export event itself is outside the 2020 range, so it is absent.
    assert "audit_exported" not in [row["action"] for row in rows]
    assert "B fixture label" not in response.text
    for sentinel in SENTINELS.values():
        assert sentinel not in response.text

    by_action = {row["action"]: row for row in rows}
    # CSV-injection guard prefixes the formula-like label.
    assert by_action["fixture_event"]["entity_label"] == "'=2+2 formula"
    # row_hash recomputes from the documented canonical fields.
    approved = by_action["approved"]
    detail = json.dumps(
        json.loads(approved["detail"]),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=False,
    )
    canonical = "\x1f".join(
        [
            approved["at"],
            approved["actor_type"],
            approved["actor_email"],
            approved["action"],
            approved["entity_type"],
            approved["entity_id"],
            approved["entity_label"],
            detail,
        ]
    )
    assert hashlib.sha256(canonical.encode("utf-8")).hexdigest() == approved["row_hash"]
    assert approved["entity_id"] == seeded["approval"]
    assert approved["detail"] == '{"fixture":"approved"}'

    # Cross-tenant export contains only the caller's rows.
    _, rows_b = _export_rows(
        client, f"/dashboard/audit/export?{RANGE}&action=fixture_event", headers_b
    )
    assert [row["entity_label"] for row in rows_b] == ["B fixture label"]

    # The export is itself audited before generation: with a matching
    # filter the just-written event is the newest row of the file.
    _, exported = _export_rows(client, "/dashboard/audit/export?action=audit_exported", headers_a)
    assert exported
    assert exported[0]["action"] == "audit_exported"
    assert exported[0]["actor_type"] == "human"
    assert exported[0]["actor_email"] == database.email_a
    assert exported[0]["entity_type"] == "audit_export"
    assert json.loads(exported[0]["detail"]) == {"filters": {"action": "audit_exported"}}

    audit = _get(client, "/dashboard/audit?action=audit_exported&limit=200", headers_a)
    assert audit["total"] >= 1
    assert all(item["entity_type"] == "audit_export" for item in audit["items"])


async def _app_role_statement(database: Database, statement: str) -> None:
    engine = create_async_engine(database.app_url)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text("SELECT set_config('app.current_tenant_id', :v, true)"),
                {"v": database.tenant_a},
            )
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


def test_app_role_grants_are_append_only_and_column_scoped(database: Database) -> None:
    denied = (
        "UPDATE audit_events SET action = 'tampered'",
        "DELETE FROM audit_events",
        "UPDATE approval_audit SET action = 'tampered'",
        "DELETE FROM approval_audit",
        "SELECT password_hash FROM admin_users",
        "UPDATE tenants SET slug = 'tampered'",
    )
    for statement in denied:
        with pytest.raises(DBAPIError):
            asyncio.run(_app_role_statement(database, statement))


def test_settings_unconfigured_without_env_and_retention_override(
    client: TestClient, database: Database
) -> None:
    """Empty credential env reports unconfigured; retention years follow env.

    Runs last in the module: it swaps process env/settings and restores
    them afterwards for the shared session database.
    """
    saved = {name: os.environ.get(name) for name in (*SENTINELS, "AUDIT_RETENTION_YEARS")}
    for name in SENTINELS:
        os.environ.pop(name, None)
    os.environ["AUDIT_RETENTION_YEARS"] = "7"
    get_settings.cache_clear()
    reset_app_engine()
    try:
        with TestClient(create_app()) as bare_client:
            headers = _admin_headers(bare_client, database, database.email_a)
            body = _get(bare_client, "/dashboard/settings", headers)
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        get_settings.cache_clear()
        reset_app_engine()

    by_key = {item["key"]: item for item in body["integrations"]}
    # Active instance exists, but without the API key it is unconfigured.
    assert by_key["whatsapp"]["configured"] is False
    assert by_key["whatsapp"]["credentials_configured"] is False
    assert by_key["whatsapp"]["detail"]["instance_name"] == "settings-a"
    assert by_key["invoice_provider"]["configured"] is False
    assert by_key["invoice_provider"]["credentials_configured"] is False
    assert by_key["invoice_provider"]["detail"]["environment"] == "sandbox"
    assert by_key["invoice_provider"]["detail"]["taker_document_configured"] is False
    assert by_key["llm"]["configured"] is False
    assert by_key["llm"]["credentials_configured"] is False
    assert by_key["llm"]["detail"] == {"model": None}
    assert body["retention"]["years"] == 7
    assert "7 anos" in body["retention"]["note"]
