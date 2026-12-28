"""CSV commission statement import (ADR-003 first source).

Tolerates the layout variance of Brazilian insurer portals: semicolon
or comma delimiters, Portuguese or English headers, decimal commas
with thousand dots, ``DD/MM/YYYY`` or ISO dates. Bad rows are reported
per line instead of failing the whole file. Re-importing the same
statement is idempotent on ``external_id``.
"""

import csv
import hashlib
import io
import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.models import Commission, Policy
from app.db.session import tenant_session

_HEADER_ALIASES = {
    "insurer": ("seguradora", "insurer", "companhia"),
    "policy_number": ("apolice", "numero apolice", "policy", "policy number"),
    "client_name": ("cliente", "segurado", "client", "client name"),
    "competence": ("competencia", "competence", "mes", "periodo"),
    "premium": ("premio", "premium", "premio liquido"),
    "commission": ("comissao", "commission", "valor comissao", "comissao r$"),
    "external_id": ("id", "external id", "lancamento", "documento"),
    "date": ("data", "date", "data pagamento", "vencimento"),
}


@dataclass(frozen=True)
class CommissionRow:
    insurer: str
    policy_number: str | None
    client_name: str | None
    competence: str
    premium_cents: int
    commission_cents: int
    external_id: str


@dataclass(frozen=True)
class RowError:
    line: int
    message: str


@dataclass
class ImportReport:
    imported: int = 0
    duplicates: int = 0
    errors: list[RowError] = field(default_factory=list)


def _normalize_header(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.strip().lower())
    ascii_text = "".join(c for c in decomposed if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9 ]", " ", ascii_text).strip()


def _parse_money_cents(value: str) -> int:
    text = value.strip().replace("R$", "").strip()
    if not text:
        raise ValueError("empty money value")
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    try:
        return int((Decimal(text) * 100).to_integral_value())
    except InvalidOperation as exc:
        raise ValueError(f"invalid money value: {value!r}") from exc


def _parse_competence(row: dict[str, str]) -> str:
    raw = (row.get("competence") or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}", raw):
        return raw
    if re.fullmatch(r"\d{2}/\d{4}", raw):
        month, year = raw.split("/")
        return f"{year}-{month}"
    date_raw = (row.get("date") or "").strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            parsed = datetime.strptime(date_raw, fmt)
            return parsed.strftime("%Y-%m")
        except ValueError:
            continue
    raise ValueError("missing competence (YYYY-MM) or date")


def parse_commissions_csv(
    content: str, default_insurer: str | None = None
) -> tuple[list[CommissionRow], list[RowError]]:
    sample = content[:2048]
    delimiter = ";" if sample.count(";") >= sample.count(",") else ","
    reader = csv.DictReader(io.StringIO(content), delimiter=delimiter)
    if reader.fieldnames is None:
        return [], [RowError(line=1, message="missing header row")]
    header_map: dict[str, str] = {}
    for raw_header in reader.fieldnames:
        normalized = _normalize_header(raw_header or "")
        for field_name, aliases in _HEADER_ALIASES.items():
            if normalized in aliases:
                header_map[raw_header] = field_name
    rows: list[CommissionRow] = []
    errors: list[RowError] = []
    for line_number, raw_row in enumerate(reader, start=2):
        row = {
            header_map[key]: (value or "").strip()
            for key, value in raw_row.items()
            if key in header_map
        }
        if not any(row.values()):
            continue
        try:
            insurer = row.get("insurer") or default_insurer or ""
            if not insurer:
                raise ValueError("missing insurer")
            commission_cents = _parse_money_cents(row.get("commission", ""))
            premium_cents = _parse_money_cents(row["premium"]) if row.get("premium") else 0
            competence = _parse_competence(row)
            external_id = (
                row.get("external_id")
                or hashlib.sha256(
                    "|".join(
                        [
                            insurer,
                            row.get("policy_number", ""),
                            competence,
                            str(commission_cents),
                            row.get("client_name", ""),
                        ]
                    ).encode()
                ).hexdigest()[:32]
            )
            rows.append(
                CommissionRow(
                    insurer=insurer,
                    policy_number=row.get("policy_number") or None,
                    client_name=row.get("client_name") or None,
                    competence=competence,
                    premium_cents=premium_cents,
                    commission_cents=commission_cents,
                    external_id=external_id,
                )
            )
        except ValueError as exc:
            errors.append(RowError(line=line_number, message=str(exc)))
    return rows, errors


async def import_commissions_csv(
    tenant_id: uuid.UUID, content: str, default_insurer: str | None = None
) -> ImportReport:
    rows, errors = parse_commissions_csv(content, default_insurer)
    report = ImportReport(errors=errors)
    async with tenant_session(tenant_id) as session:
        for row in rows:
            policy_id = None
            client_id = None
            if row.policy_number:
                policy = await session.scalar(
                    select(Policy).where(
                        Policy.tenant_id == tenant_id,
                        Policy.policy_number == row.policy_number,
                    )
                )
                if policy is not None:
                    policy_id, client_id = policy.id, policy.client_id
            inserted = (
                await session.execute(
                    pg_insert(Commission)
                    .values(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        policy_id=policy_id,
                        client_id=client_id,
                        insurer=row.insurer,
                        policy_number=row.policy_number,
                        client_name=row.client_name,
                        competence=row.competence,
                        premium_cents=row.premium_cents,
                        commission_cents=row.commission_cents,
                        source="csv",
                        external_id=row.external_id,
                    )
                    .on_conflict_do_nothing(index_elements=["tenant_id", "source", "external_id"])
                    .returning(Commission.id)
                )
            ).scalar_one_or_none()
            if inserted is None:
                report.duplicates += 1
            else:
                report.imported += 1
    return report
