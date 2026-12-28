"""Insurer portal access spike (ADR-004): route decision + extraction proof.

What this module proves locally, without any real portal or credential:

- The access-route decision is a pure function of three facts per insurer
  (official API offered to brokerages, 2FA type, terms-of-use stance on
  automation), so onboarding an insurer is a checklist, not a debate.
- A portal statement page (HTML table, the shape RPA would scrape) can be
  extracted into the exact CSV shape the existing ADR-003 parser already
  ingests, so an RPA adapter is a new *source*, not a new pipeline.
- A login flow with TOTP 2FA can be driven end to end against a local
  fixture using the credential vault, including failure modes (wrong
  password, wrong TOTP) that unattended RPA must surface, not retry blind.

What it does NOT prove: any real insurer login. No test/sandbox portal
account exists yet; that blocker is recorded in ADR-004.
"""

import csv
import io
import json
import time
from dataclasses import dataclass
from enum import Enum
from html.parser import HTMLParser
from typing import Protocol

from app.services.commissions.credential_vault import totp_code


class AccessRoute(Enum):
    API = "api"
    RPA = "rpa"
    MANUAL_CSV = "manual_csv"


class TwoFactor(Enum):
    NONE = "none"
    TOTP = "totp"
    SMS_OR_EMAIL = "sms_or_email"
    HARDWARE_OR_APP_PUSH = "hardware_or_app_push"


@dataclass(frozen=True)
class PortalFacts:
    """Facts to verify per insurer before choosing an access route."""

    api_offered_to_brokerages: bool
    two_factor: TwoFactor
    terms_forbid_automation: bool


def recommend_route(facts: PortalFacts) -> AccessRoute:
    """API first; RPA only where automatable and allowed; else manual CSV."""
    if facts.api_offered_to_brokerages:
        return AccessRoute.API
    if facts.terms_forbid_automation:
        return AccessRoute.MANUAL_CSV
    if facts.two_factor in (TwoFactor.NONE, TwoFactor.TOTP):
        return AccessRoute.RPA
    # SMS/e-mail codes and push approvals need a human in the loop;
    # unattended RPA would stall or, worse, train lockouts.
    return AccessRoute.MANUAL_CSV


@dataclass(frozen=True)
class PortalCredential:
    username: str
    password: str
    totp_seed: str | None = None

    @classmethod
    def from_secret_bytes(cls, secret: bytes) -> "PortalCredential":
        data = json.loads(secret.decode())
        return cls(
            username=str(data["username"]),
            password=str(data["password"]),
            totp_seed=data.get("totp_seed"),
        )


class PortalLoginError(Exception):
    """Login failed in a way unattended automation must not retry blind."""


class PortalSource(Protocol):
    """A commission statement source behind the ADR-003 interface."""

    def fetch_statement_csv(self, credential: PortalCredential) -> str:
        """Log in and return the statement as CSV text for the parser."""
        ...


class _TableExtractor(HTMLParser):
    """Extract the first HTML table as rows of cell text."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._row is not None and self._cell is not None:
            self._row.append("".join(self._cell).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


def statement_html_to_csv(html: str) -> str:
    """Convert a portal statement table page into parser-ready CSV text."""
    extractor = _TableExtractor()
    extractor.feed(html)
    if not extractor.rows:
        raise PortalLoginError("no statement table found on page")
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";")
    writer.writerows(extractor.rows)
    return buffer.getvalue()


@dataclass
class FixturePortalSource:
    """Local stand-in for an RPA adapter: login + TOTP + statement page.

    Mirrors the failure surface of a real portal (bad password, bad TOTP,
    missing table) so the spike measures behavior, not just the happy path.
    """

    expected_username: str
    expected_password: str
    totp_seed: str | None
    statement_html: str
    login_attempts: int = 0

    def fetch_statement_csv(self, credential: PortalCredential) -> str:
        self.login_attempts += 1
        if (
            credential.username != self.expected_username
            or credential.password != self.expected_password
        ):
            raise PortalLoginError("invalid username or password")
        if self.totp_seed is not None:
            if credential.totp_seed is None:
                raise PortalLoginError("portal requires TOTP but credential has no seed")
            # Accept the current and previous 30s window, like real portals;
            # a code generated at a window boundary must not flake the run.
            now = time.time()
            accepted = {totp_code(self.totp_seed, at=now), totp_code(self.totp_seed, at=now - 30)}
            if totp_code(credential.totp_seed, at=now) not in accepted:
                raise PortalLoginError("invalid TOTP code")
        return statement_html_to_csv(self.statement_html)
