"""Unit tests must not depend on the developer's environment.

Integration tests set DATABASE_URL/JWT_SECRET for the real-PostgreSQL
fixture; clearing app settings here keeps default-value assertions
true regardless of test order or shell environment.
"""

import pytest

_APP_ENV_VARS = (
    "APP_ENV",
    "APP_VERSION",
    "DATABASE_URL",
    "MIGRATION_DATABASE_URL",
    "REDIS_URL",
    "JWT_SECRET",
    "JWT_EXPIRES_MINUTES",
    "EVOLUTION_BASE_URL",
    "EVOLUTION_API_KEY",
    "WHATSAPP_WEBHOOK_SECRET",
    "LLM_BASE_URL",
    "LLM_API_KEY",
    "LLM_MODEL",
    "LLM_INPUT_COST_PER_1K_CENTS",
    "LLM_OUTPUT_COST_PER_1K_CENTS",
    "FOCUS_NFE_BASE_URL",
    "FOCUS_NFE_TOKEN",
    "INVOICE_TAKER_DOCUMENT",
    "AUDIT_RETENTION_YEARS",
)


@pytest.fixture(autouse=True)
def _clean_app_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _APP_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
