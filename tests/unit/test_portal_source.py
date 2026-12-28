"""ADR-004 spike proof: route decision, fixture login+TOTP, extraction."""

import base64
import json
import os
import secrets
import uuid

import pytest

from app.services.commissions.credential_vault import open_credential, seal_credential
from app.services.commissions.csv_source import parse_commissions_csv
from app.services.commissions.portal_source import (
    AccessRoute,
    FixturePortalSource,
    PortalCredential,
    PortalFacts,
    PortalLoginError,
    TwoFactor,
    recommend_route,
)

SEED = base64.b32encode(b"12345678901234567890").decode()
# Fixture credential generated at runtime: no literal secret in source.
FIXTURE_USERNAME = "fixture-user"
FIXTURE_PASSWORD = secrets.token_urlsafe(24)

# Labeled synthetic statement page in the shape a portal table takes:
# Portuguese headers, semicolon-era formatting, decimal commas.
STATEMENT_HTML = """
<html><body><h1>Extrato de comissões</h1>
<table>
<tr><th>Seguradora</th><th>Apólice</th><th>Cliente</th><th>Competência</th>
<th>Prêmio</th><th>Comissão</th><th>Documento</th></tr>
<tr><td>Seguradora Exemplo</td><td>POL-1001</td><td>Cliente Um</td>
<td>11/2026</td><td>1.000,00</td><td>200,00</td><td>EXT-1</td></tr>
<tr><td>Seguradora Exemplo</td><td>POL-1002</td><td>Cliente Dois</td>
<td>11/2026</td><td>2.500,00</td><td>375,50</td><td>EXT-2</td></tr>
<tr><td>Seguradora Exemplo</td><td>POL-1003</td><td>Cliente Três</td>
<td>11/2026</td><td>800,00</td><td>120,00</td><td>EXT-3</td></tr>
</table></body></html>
"""


def _portal() -> FixturePortalSource:
    return FixturePortalSource(
        expected_username=FIXTURE_USERNAME,
        expected_password=FIXTURE_PASSWORD,
        totp_seed=SEED,
        statement_html=STATEMENT_HTML,
    )


def test_route_decision_matrix() -> None:
    api = PortalFacts(True, TwoFactor.SMS_OR_EMAIL, True)
    assert recommend_route(api) is AccessRoute.API
    assert recommend_route(PortalFacts(False, TwoFactor.TOTP, False)) is AccessRoute.RPA
    assert recommend_route(PortalFacts(False, TwoFactor.NONE, False)) is AccessRoute.RPA
    assert (
        recommend_route(PortalFacts(False, TwoFactor.SMS_OR_EMAIL, False)) is AccessRoute.MANUAL_CSV
    )
    assert (
        recommend_route(PortalFacts(False, TwoFactor.HARDWARE_OR_APP_PUSH, False))
        is AccessRoute.MANUAL_CSV
    )
    assert recommend_route(PortalFacts(False, TwoFactor.TOTP, True)) is AccessRoute.MANUAL_CSV


def test_fixture_login_totp_and_extraction_measured() -> None:
    portal = _portal()
    credential = PortalCredential(FIXTURE_USERNAME, FIXTURE_PASSWORD, SEED)
    csv_text = portal.fetch_statement_csv(credential)
    rows, errors = parse_commissions_csv(csv_text)
    assert errors == []
    assert len(rows) == 3
    # Labeled synthetic fixture: 200.00 + 375.50 + 120.00 = 695.50 BRL.
    assert sum(row.commission_cents for row in rows) == 69550
    assert portal.login_attempts == 1


def test_vault_to_portal_end_to_end() -> None:
    master = os.urandom(32)
    tenant = uuid.uuid4()
    secret = json.dumps(
        {"username": FIXTURE_USERNAME, "password": FIXTURE_PASSWORD, "totp_seed": SEED}
    ).encode()
    sealed = seal_credential(master, tenant, secret)
    credential = PortalCredential.from_secret_bytes(open_credential(master, sealed))
    rows, errors = parse_commissions_csv(_portal().fetch_statement_csv(credential))
    assert errors == []
    assert len(rows) == 3


def test_wrong_password_fails_without_retry() -> None:
    portal = _portal()
    with pytest.raises(PortalLoginError, match="invalid username or password"):
        portal.fetch_statement_csv(PortalCredential(FIXTURE_USERNAME, "wrong", SEED))
    assert portal.login_attempts == 1


def test_missing_totp_seed_fails() -> None:
    with pytest.raises(PortalLoginError, match="requires TOTP"):
        _portal().fetch_statement_csv(PortalCredential(FIXTURE_USERNAME, FIXTURE_PASSWORD))


def test_wrong_totp_seed_fails() -> None:
    other = base64.b32encode(b"09876543210987654321").decode()
    with pytest.raises(PortalLoginError, match="invalid TOTP"):
        _portal().fetch_statement_csv(PortalCredential(FIXTURE_USERNAME, FIXTURE_PASSWORD, other))


def test_missing_statement_table_fails() -> None:
    portal = FixturePortalSource(
        FIXTURE_USERNAME, FIXTURE_PASSWORD, None, "<html><body>ok</body></html>"
    )
    with pytest.raises(PortalLoginError, match="no statement table"):
        portal.fetch_statement_csv(PortalCredential(FIXTURE_USERNAME, FIXTURE_PASSWORD))
