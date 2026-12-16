"""The app's configuration from the environment and .env, validated before Django starts.

Every variable starts with ADSPEND_WEB_. The secrets, the Django key, the database URL and the
Gemini key, come from Secret Manager on Cloud Run; nothing here has a default that would work in
production by accident. The alerts' signing key is set only where n8n runs, on this machine.
"""

import re
from dataclasses import dataclass, field
from datetime import time
from typing import Annotated, Any
from urllib.parse import parse_qsl, unquote, urlsplit

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from adspend.assistant.config import DEFAULT_MODEL, GeminiConfig, Thinking
from adspend.core.errors import ConfigError

type CommaSeparated = Annotated[tuple[str, ...], NoDecode]
_DATABASE_SCHEMES = ("postgres", "postgresql")
# HTTPS anywhere; plain HTTP to this machine, or to a service on a private network by its name
# alone, as Docker Compose names its services.
_SERVICE_URL = re.compile(
    r"(https://[A-Za-z0-9.-]+|http://(localhost|127\.0\.0\.1|[a-z0-9][a-z0-9-]*))(:\d+)?"
    r"(/[A-Za-z0-9._~/-]*)?"
)
_SERVICE_URL_RULE = "https://, or plain HTTP to localhost, 127.0.0.1 or a private service name"
# The webhook of the n8n that `make n8n-up` runs on this machine.
LOCAL_N8N_WEBHOOK = "http://127.0.0.1:5678/webhook/adspend-alerts"


@dataclass(frozen=True, slots=True)
class AssistantSettings:
    """What the assistant's page needs: the warehouse's MCP server, Gemini, and the limits."""

    mcp_url: str
    # Whom the identity token for the MCP server is for; empty sends none.
    mcp_audience: str
    gemini: GeminiConfig | None
    daily_questions: int
    daily_total: int

    @property
    def ready(self) -> bool:
        return bool(self.mcp_url and self.gemini)


@dataclass(frozen=True, slots=True)
class N8nAlerts:
    """Where the relay sends alert notices on this machine: n8n's webhook, and the key that
    signs them."""

    url: str
    secret: str = field(repr=False)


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
    # The assistant's page. The warehouse's MCP server: on Cloud Run its service's address with
    # /mcp, and the address alone as the audience of the identity token the app sends it.
    assistant_mcp_url: str = ""
    assistant_mcp_audience: str = ""
    # A key from Google AI Studio, never in git.
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = Field(default=DEFAULT_MODEL, pattern=r"^[a-z0-9][a-z0-9.-]*$")
    gemini_thinking: Thinking = "low"
    # Questions a day, from the start of the day in Kyiv: each person's, and everyone's together,
    # which keeps the project inside Gemini's requests a day.
    assistant_daily_questions: int = Field(default=30, ge=0, le=1000)
    assistant_daily_total: int = Field(default=150, ge=0, le=100_000)
    # Alerts as they open and resolve, to n8n's webhook, which posts them to Telegram. The key
    # that signs each notice (a JWT, HS256) turns them on, and n8n's workflow holds the same key;
    # without it the alerts stay on the app's pages, as on Cloud Run.
    alerts_secret: SecretStr = SecretStr("")
    alerts_url: str = LOCAL_N8N_WEBHOOK
    # By when, in Kyiv, the daily run's pacing for yesterday should be in. The run starts at
    # 06:17 (infra's schedule) and takes minutes; /api/v1/health calls the data stale after this.
    data_due: time = time(7, 30)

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

    @field_validator("assistant_mcp_url")
    @classmethod
    def _mcp_url(cls, value: str) -> str:
        if value and not _SERVICE_URL.fullmatch(value):
            raise ValueError(f"the MCP server is {_SERVICE_URL_RULE}")
        return value

    @field_validator("alerts_url")
    @classmethod
    def _alerts_url(cls, value: str) -> str:
        if not _SERVICE_URL.fullmatch(value):
            raise ValueError(f"n8n's webhook is {_SERVICE_URL_RULE}")
        return value

    @field_validator("alerts_secret")
    @classmethod
    def _alerts_secret(cls, value: SecretStr) -> SecretStr:
        if value.get_secret_value() and len(value.get_secret_value()) < 32:
            raise ValueError("the alerts' signing key has at least 32 characters")
        return value

    @field_validator("data_due")
    @classmethod
    def _data_due(cls, value: time) -> time:
        if value.tzinfo is not None:
            raise ValueError("give the time in Kyiv, such as 07:30, without a zone")
        return value

    def assistant(self) -> AssistantSettings:
        key = self.gemini_api_key.get_secret_value()
        gemini = GeminiConfig(key, self.gemini_model, self.gemini_thinking) if key else None
        return AssistantSettings(
            mcp_url=self.assistant_mcp_url,
            mcp_audience=self.assistant_mcp_audience,
            gemini=gemini,
            daily_questions=self.assistant_daily_questions,
            daily_total=self.assistant_daily_total,
        )

    def alerts(self) -> N8nAlerts | None:
        secret = self.alerts_secret.get_secret_value()
        return N8nAlerts(self.alerts_url, secret) if secret else None


def load_web_settings() -> WebSettings:
    try:
        return WebSettings()
    except ValidationError as e:
        problems = "; ".join(_problem(item["loc"], item["msg"]) for item in e.errors())
        raise ConfigError(f"invalid app settings: {problems}") from e


def _problem(location: tuple[int | str, ...], message: str) -> str:
    return f"ADSPEND_WEB_{'__'.join(str(part) for part in location).upper()}: {message}"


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
