"""The app's configuration from the environment and .env, validated before Django starts.

Every variable starts with ADSPEND_WEB_. The two secrets, the Django key and the database URL,
come from Secret Manager on Cloud Run; nothing here has a default that would work in production
by accident.
"""

from typing import Annotated, Any
from urllib.parse import parse_qsl, unquote, urlsplit

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from adspend.core.errors import ConfigError

type CommaSeparated = Annotated[tuple[str, ...], NoDecode]
_DATABASE_SCHEMES = ("postgres", "postgresql")


class WebSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ADSPEND_WEB_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # Django signs sessions and tokens with it; long and random, never in git.
    secret_key: SecretStr
    # postgresql://user:password@host:port/name?sslmode=require
    database_url: SecretStr
    # The host names the app answers to.
    allowed_hosts: CommaSeparated = ("localhost", "127.0.0.1")
    # HTTPS only: secure cookies, HSTS and a redirect from HTTP. Off only for a local server.
    https: bool = True
    debug: bool = False
    # How many proxies in front add to X-Forwarded-For: 1 on Cloud Run, 0 for a local server.
    proxies: int = Field(default=0, ge=0, le=3)
    # The app's own address, as the audience of the identity tokens the job sends.
    api_audience: str = ""
    # The service accounts whose identity tokens the API accepts.
    api_callers: CommaSeparated = ()
    # A token the API accepts from a local job; never set on Google Cloud.
    api_token: SecretStr = SecretStr("")
    # Where collectstatic puts the files WhiteNoise serves; the image sets it.
    static_root: str = "staticfiles"
    # The manifest maps each file to a hashed name for long caching; it needs collectstatic.
    # Off for a local server and the tests, which serve the files from the app's folders.
    static_manifest: bool = True

    @field_validator("allowed_hosts", "api_callers", mode="before")
    @classmethod
    def _split(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(part.strip() for part in value.split(",") if part.strip())
        return value

    @field_validator("secret_key")
    @classmethod
    def _key(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 50:
            raise ValueError("the secret key has at least 50 random characters")
        return value

    @field_validator("api_token")
    @classmethod
    def _token(cls, value: SecretStr) -> SecretStr:
        if value.get_secret_value() and len(value.get_secret_value()) < 32:
            raise ValueError("an API token has at least 32 characters")
        return value


def load_web_settings() -> WebSettings:
    try:
        return WebSettings()
    except ValidationError as e:
        problems = "; ".join(
            f"ADSPEND_WEB_{'__'.join(str(part) for part in item['loc']).upper()}: {item['msg']}"
            for item in e.errors()
        )
        raise ConfigError(f"invalid app settings: {problems}") from e


def database_from_url(url: str) -> dict[str, Any]:
    """Django's DATABASES entry for a postgresql:// URL; the query string becomes libpq options."""
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError as e:
        raise ConfigError("ADSPEND_WEB_DATABASE_URL: the port is not a number") from e
    if parts.scheme not in _DATABASE_SCHEMES or not parts.hostname:
        raise ConfigError(
            "ADSPEND_WEB_DATABASE_URL: not a postgresql://user:password@host/name URL"
        )
    name = unquote(parts.path.lstrip("/"))
    if not name:
        raise ConfigError("ADSPEND_WEB_DATABASE_URL: the URL names no database")
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": name,
        "USER": unquote(parts.username or ""),
        "PASSWORD": unquote(parts.password or ""),
        "HOST": parts.hostname,
        "PORT": str(port or ""),
        "OPTIONS": dict(parse_qsl(parts.query, keep_blank_values=False)),
        # Keep a connection for a minute per thread, and check it before use: Neon closes idle
        # connections when its compute sleeps.
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
        # Safe behind a transaction pooler as well as on a direct connection.
        "DISABLE_SERVER_SIDE_CURSORS": True,
    }
