import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_settings_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.app_env == "local"
    # No driver installed yet: plain scheme until the tenancy slice.
    assert str(settings.database_url).startswith("postgresql://")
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
