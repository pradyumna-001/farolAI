"""LLM access with per-call cost recording (CLAUDE.md rule).

One OpenAI-compatible chat endpoint behind a small interface, so the
provider/model is configuration, not code. Every completed call is
recorded in ``llm_calls`` with token usage and cost in cents computed
from the configured per-1k prices (Decimal arithmetic, summable per
conversation/tenant). A call that fails at the provider raises
:class:`LlmError` and records nothing — no invented usage numbers.
"""

import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

import httpx

from app.core.config import get_settings
from app.db.models import LlmCall
from app.db.session import tenant_session


class LlmError(Exception):
    """The LLM call failed or is not configured (fail visible)."""


@dataclass(frozen=True)
class LlmResult:
    text: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    cost_cents: Decimal


class LlmClient(Protocol):
    async def chat(
        self,
        *,
        tenant_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        purpose: str,
        system: str,
        user: str,
    ) -> LlmResult: ...


def compute_cost_cents(
    prompt_tokens: int,
    completion_tokens: int,
    input_per_1k_cents: Decimal,
    output_per_1k_cents: Decimal,
) -> Decimal:
    return (
        Decimal(prompt_tokens) * input_per_1k_cents
        + Decimal(completion_tokens) * output_per_1k_cents
    ) / Decimal(1000)


async def record_llm_call(
    *,
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID | None,
    purpose: str,
    result: LlmResult,
) -> None:
    async with tenant_session(tenant_id) as session:
        session.add(
            LlmCall(
                tenant_id=tenant_id,
                conversation_id=conversation_id,
                purpose=purpose,
                model=result.model,
                prompt_tokens=result.prompt_tokens,
                completion_tokens=result.completion_tokens,
                cost_cents=result.cost_cents,
            )
        )


class OpenAiCompatibleLlm:
    """Chat completions against any OpenAI-compatible endpoint."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    @property
    def configured(self) -> bool:
        settings = get_settings()
        return bool(settings.llm_api_key and settings.llm_model)

    async def chat(
        self,
        *,
        tenant_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        purpose: str,
        system: str,
        user: str,
    ) -> LlmResult:
        settings = get_settings()
        if not self.configured:
            raise LlmError("LLM is not configured (LLM_API_KEY/LLM_MODEL)")
        url = f"{settings.llm_base_url.rstrip('/')}/chat/completions"
        try:
            async with httpx.AsyncClient(timeout=30.0, transport=self._transport) as client:
                response = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {settings.llm_api_key}"},
                    json={
                        "model": settings.llm_model,
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": user},
                        ],
                    },
                )
        except httpx.HTTPError as exc:
            raise LlmError(f"LLM call failed: {exc}") from exc
        if response.status_code >= 300:
            raise LlmError(f"LLM call failed with HTTP {response.status_code}")
        payload: Any = response.json()
        try:
            text = str(payload["choices"][0]["message"]["content"])
            usage = payload.get("usage") or {}
            prompt_tokens = int(usage.get("prompt_tokens", 0))
            completion_tokens = int(usage.get("completion_tokens", 0))
            model = str(payload.get("model") or settings.llm_model)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LlmError("LLM response had an unexpected shape") from exc
        result = LlmResult(
            text=text,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_cents=compute_cost_cents(
                prompt_tokens,
                completion_tokens,
                Decimal(settings.llm_input_cost_per_1k_cents),
                Decimal(settings.llm_output_cost_per_1k_cents),
            ),
        )
        await record_llm_call(
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            purpose=purpose,
            result=result,
        )
        return result


@dataclass
class FakeLlm:
    """Deterministic LLM for tests; records cost rows like the real one.

    Token counts are fixture inputs chosen by the test, asserted as
    recorded sums — they are not a measurement of any real provider.
    """

    reply: str = "Resposta de teste."
    prompt_tokens: int = 100
    completion_tokens: int = 50
    input_per_1k_cents: Decimal = Decimal("10")
    output_per_1k_cents: Decimal = Decimal("30")
    calls: list[str] | None = None

    async def chat(
        self,
        *,
        tenant_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        purpose: str,
        system: str,
        user: str,
    ) -> LlmResult:
        if self.calls is not None:
            self.calls.append(purpose)
        result = LlmResult(
            text=self.reply,
            model="fake-model",
            prompt_tokens=self.prompt_tokens,
            completion_tokens=self.completion_tokens,
            cost_cents=compute_cost_cents(
                self.prompt_tokens,
                self.completion_tokens,
                self.input_per_1k_cents,
                self.output_per_1k_cents,
            ),
        )
        await record_llm_call(
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            purpose=purpose,
            result=result,
        )
        return result
