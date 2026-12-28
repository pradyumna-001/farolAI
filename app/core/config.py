"""Environment-based settings. Fail visible: invalid env stops startup.

URLs are typed DSNs and ``app_env`` is a closed set, so a malformed
``DATABASE_URL``/``REDIS_URL``/``APP_ENV`` raises at ``Settings()``
construction instead of surfacing later as a connection failure.
``extra="forbid"`` makes a typo'd key in ``.env`` fail startup too;
unrelated OS environment variables are not read and do not trigger it.
"""

from functools import lru_cache
from typing import Literal

from pydantic import PostgresDsn, RedisDsn
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="forbid")

    app_env: Literal["local", "test", "staging", "production"] = "local"
    app_version: str = "0.1.0"
    # Plain postgresql:// until the tenancy slice installs a driver;
    # the driver scheme (e.g. postgresql+asyncpg://) lands with it.
    # No password in the default: credentials come from the environment,
    # never from the repository.
    database_url: PostgresDsn = PostgresDsn(
        "postgresql://farolai@localhost:5432/farolai"
    )
    redis_url: RedisDsn = RedisDsn("redis://localhost:6379/0")


@lru_cache
def get_settings() -> Settings:
    return Settings()
