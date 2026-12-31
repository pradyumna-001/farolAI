"""Environment-based settings. Fail visible: invalid env stops startup.

URLs are typed DSNs and ``app_env`` is a closed set, so a malformed
``DATABASE_URL``/``REDIS_URL``/``APP_ENV`` raises at ``Settings()``
construction instead of surfacing later as a connection failure.
``extra="forbid"`` makes a typo'd key in ``.env`` fail startup too;
unrelated OS environment variables are not read and do not trigger it.

Two database roles (ADR-001): the application connects as ``farolai_app``
(no ``BYPASSRLS``, owns no tenant tables) via ``DATABASE_URL``; migrations
run as the table owner via ``MIGRATION_DATABASE_URL``. The API process
never needs the migration DSN.
"""

from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, PostgresDsn, RedisDsn, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LOCAL_JWT_SECRET = "local-dev-only-jwt-secret-change-me-0123456789"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="forbid")

    app_env: Literal["local", "test", "staging", "production"] = "local"
    app_version: str = "0.1.0"
    # Application role: farolai_app, subject to row-level security.
    database_url: PostgresDsn = PostgresDsn(
        "postgresql+asyncpg://farolai_app@localhost:5432/farolai"
    )
    # Owner role, used only by Alembic migrations. Falls back to
    # database_url when unset (single-role local setups); real
    # deployments must set it so the app role never owns tenant tables.
    migration_database_url: PostgresDsn | None = None
    redis_url: RedisDsn = RedisDsn("redis://localhost:6379/0")
    jwt_secret: str = LOCAL_JWT_SECRET
    jwt_expires_minutes: int = 60
    # WhatsApp channel (Evolution API adapter, ADR-002). The API key and
    # webhook secret come from the environment only; empty means the
    # channel is not configured and sends fail visibly.
    evolution_base_url: str = "http://localhost:8080"
    evolution_api_key: str = ""
    whatsapp_webhook_secret: str = ""
    # LLM (OpenAI-compatible endpoint). Empty API key = not configured;
    # the orchestrator then uses deterministic routing only.
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = ""
    llm_input_cost_per_1k_cents: str = "0"
    llm_output_cost_per_1k_cents: str = "0"
    # NFS-e provider (Focus NFe). Sandbox by default; empty token means
    # invoice issuance fails visibly instead of pretending to issue.
    focus_nfe_base_url: str = "https://homologacao.focusnfe.com.br"
    focus_nfe_token: str = ""
    invoice_taker_document: str = ""
    # Approvals queue (issue #30). A pending approval expires after this
    # many hours and never executes; the broker is WhatsApp-notified once
    # it has waited beyond the notify threshold. Empty notify number means
    # notifications/reports fail visibly instead of pretending to send.
    approval_expiry_hours: int = 72
    approval_notify_after_hours: int = 4
    approval_notify_whatsapp_number: str = ""
    # Audit trail retention policy, in years, surfaced on the settings
    # and audit endpoints. This is a declared policy only: no deletion
    # or legal-hold job enforces it yet (issue #40).
    audit_retention_years: int = Field(default=5, ge=1, le=100)

    @model_validator(mode="after")
    def _reject_local_secret_outside_local(self) -> Self:
        if self.app_env in ("staging", "production") and (
            self.jwt_secret == LOCAL_JWT_SECRET or len(self.jwt_secret) < 32
        ):
            raise ValueError(
                "JWT_SECRET must be set to a random value of at least "
                "32 characters in staging/production"
            )
        if self.app_env in ("staging", "production") and (len(self.whatsapp_webhook_secret) < 32):
            raise ValueError(
                "WHATSAPP_WEBHOOK_SECRET must be set to a random value of "
                "at least 32 characters in staging/production"
            )
        return self

    @property
    def effective_migration_url(self) -> str:
        url = self.migration_database_url or self.database_url
        return str(url)


@lru_cache
def get_settings() -> Settings:
    return Settings()
