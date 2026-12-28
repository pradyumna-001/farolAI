"""NFS-e issuance behind a provider interface (ADR-003).

Focus NFe is the first adapter (sandbox base URL by default, token
from the environment). A failed or unconfigured provider raises
:class:`InvoiceError` and the invoice row records ``status='failed'``
— issuance is never faked.
"""

import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

import httpx

from app.core.config import get_settings


class InvoiceError(Exception):
    """Invoice issuance failed or is not configured (fail visible)."""


@dataclass(frozen=True)
class InvoiceResult:
    provider_invoice_id: str | None
    detail: str | None = None


class InvoiceProvider(Protocol):
    async def issue(self, *, insurer: str, competence: str, amount_cents: int) -> InvoiceResult: ...


class FocusNfeProvider:
    """Focus NFe NFS-e API: POST /v2/nfse?ref=<reference>."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def issue(self, *, insurer: str, competence: str, amount_cents: int) -> InvoiceResult:
        settings = get_settings()
        if not settings.focus_nfe_token:
            raise InvoiceError("Focus NFe token is not configured")
        reference = f"farolai-{competence}-{uuid.uuid4().hex[:8]}"
        amount = (Decimal(amount_cents) / Decimal(100)).quantize(Decimal("0.01"))
        payload: dict[str, Any] = {
            "natureza_operacao": "1",
            "optante_simples_nacional": True,
            "servico": {
                "valor_servicos": str(amount),
                "discriminacao": (f"Comissoes de seguros {insurer} competencia {competence}"),
                "item_lista_servico": "10.01",
            },
        }
        if settings.invoice_taker_document:
            payload["tomador"] = {"cnpj": settings.invoice_taker_document}
        url = f"{settings.focus_nfe_base_url.rstrip('/')}/v2/nfse"
        try:
            async with httpx.AsyncClient(timeout=30.0, transport=self._transport) as client:
                response = await client.post(
                    url,
                    params={"ref": reference},
                    auth=(settings.focus_nfe_token, ""),
                    json=payload,
                )
        except httpx.HTTPError as exc:
            raise InvoiceError(f"Focus NFe request failed: {exc}") from exc
        if response.status_code >= 300:
            raise InvoiceError(f"Focus NFe issuance failed with HTTP {response.status_code}")
        body: Any = response.json()
        provider_id = None
        if isinstance(body, dict):
            raw = body.get("numero") or body.get("ref") or reference
            provider_id = str(raw)
        return InvoiceResult(provider_invoice_id=provider_id or reference)


@dataclass
class FakeInvoiceProvider:
    """Records issuances for tests; never wire in a deployed env."""

    issued: list[tuple[str, str, int]] = field(default_factory=list)
    fail_with: Exception | None = None

    async def issue(self, *, insurer: str, competence: str, amount_cents: int) -> InvoiceResult:
        if self.fail_with is not None:
            raise self.fail_with
        self.issued.append((insurer, competence, amount_cents))
        return InvoiceResult(provider_invoice_id=f"fake-nfse-{len(self.issued)}")
