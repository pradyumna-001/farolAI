from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_settings_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.app_env == "local"
    # Tenancy slice: asyncpg driver, application role subject to RLS.
    assert str(settings.database_url).startswith("postgresql+asyncpg://farolai_app@")
    assert str(settings.redis_url).startswith("redis://")


def test_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    assert Settings(_env_file=None).app_env == "test"


def test_settings_rejects_wrong_type() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_version=123)  # type: ignore[arg-type]


def test_invalid_database_url_breaks_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # create_app() calls get_settings() -> Settings(); this must raise there,
    # not later as a connection failure.
    monkeypatch.setenv("DATABASE_URL", "not-a-url")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_invalid_redis_url_breaks_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REDIS_URL", "not-a-url")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_invalid_app_env_breaks_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "prodution")  # typo must not pass silently
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_unknown_setting_key_is_forbidden() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, databse_url="postgresql://x/y")  # type: ignore[call-arg]


def test_typo_key_in_real_env_file_breaks_startup(tmp_path: Path) -> None:
    # A real .env file on disk, not kwargs: extra="forbid" must catch the
    # typo'd key when the file is actually read at startup.
    env_file = tmp_path / ".env"
    env_file.write_text("APP_ENV=test\nDATABSE_URL=postgresql+asyncpg://x/y\n")
    with pytest.raises(ValidationError, match="databse_url"):
        Settings(_env_file=env_file)


def test_compose_only_key_in_app_env_file_breaks_startup(tmp_path: Path) -> None:
    # Documented in .env.example/README: Compose variables (POSTGRES_*)
    # never go in the app's .env. This is the failure that separation
    # prevents; it must stay loud, not silently ignored.
    env_file = tmp_path / ".env"
    env_file.write_text("POSTGRES_PASSWORD=local-dev-only\n")
    with pytest.raises(ValidationError, match="postgres_password"):
        Settings(_env_file=env_file)


def test_valid_real_env_file_loads(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("APP_ENV=test\nAPP_VERSION=9.9.9\n")
    settings = Settings(_env_file=env_file)
    assert settings.app_env == "test"
    assert settings.app_version == "9.9.9"


def test_create_app_with_invalid_env_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # End to end: create_app() itself must refuse to build the app when
    # the environment is invalid, not just Settings() in isolation.
    from app.core.config import get_settings
    from app.main import create_app

    monkeypatch.setenv("DATABASE_URL", "not-a-url")
    get_settings.cache_clear()
    try:
        with pytest.raises(ValidationError):
            create_app()
    finally:
        get_settings.cache_clear()


def test_local_jwt_secret_rejected_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(ValidationError, match="JWT_SECRET"):
        Settings(_env_file=None)


def test_strong_jwt_secret_accepted_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("JWT_SECRET", "x" * 48)
    monkeypatch.setenv("WHATSAPP_WEBHOOK_SECRET", "y" * 48)
    assert Settings(_env_file=None).app_env == "production"


def test_missing_webhook_secret_rejected_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("JWT_SECRET", "x" * 48)
    with pytest.raises(ValidationError, match="WHATSAPP_WEBHOOK_SECRET"):
        Settings(_env_file=None)
