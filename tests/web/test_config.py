import importlib
import subprocess
import sys
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from types import ModuleType

import pytest

from adspend.core.errors import ConfigError
from adspend.web.config import (
    TELEGRAM_API,
    N8nAlerts,
    TelegramAlerts,
    WebSettings,
    database_from_url,
    load_web_settings,
)
from adspend.web.pacing.templatetags.display import kopecks, label, percent, share, uah

KEY = "k" * 60


def test_a_neon_url_becomes_djangos_database_with_its_tls_options() -> None:
    url = (
        "postgresql://adspend_app:p%40ss%2Fword@ep-quiet-sky-123456.us-east-2.aws.neon.tech:5432"
        "/adspend?sslmode=require&channel_binding=require"
    )

    database = database_from_url(url)

    assert database["ENGINE"] == "django.db.backends.postgresql"
    assert (database["NAME"], database["USER"], database["PASSWORD"]) == (
        "adspend",
        "adspend_app",
        "p@ss/word",
    )
    assert (database["HOST"], database["PORT"]) == (
        "ep-quiet-sky-123456.us-east-2.aws.neon.tech",
        "5432",
    )
    assert database["OPTIONS"] == {"sslmode": "require", "channel_binding": "require"}
    assert database["CONN_HEALTH_CHECKS"] is True


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("mysql://u:p@host/db", "not a postgresql://"),
        ("postgresql:///db", "not a postgresql://"),
        ("postgresql://u:p@host", "names no database"),
        ("postgresql://u:p@host:port/db", "the port is not a number"),
    ],
)
def test_a_url_that_is_not_a_postgres_database_names_the_setting(url: str, message: str) -> None:
    with pytest.raises(ConfigError, match=f"ADSPEND_WEB_DATABASE_URL: .*{message}"):
        database_from_url(url)


def test_lists_are_comma_separated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADSPEND_WEB_SECRET_KEY", KEY)
    monkeypatch.setenv("ADSPEND_WEB_DATABASE_URL", "postgresql://u@h/d")
    monkeypatch.setenv("ADSPEND_WEB_ALLOWED_HOSTS", " adspend.example , localhost,")
    monkeypatch.setenv("ADSPEND_WEB_API_CALLERS", "job@p.iam.gserviceaccount.com")

    settings = WebSettings(_env_file=None)

    assert settings.allowed_hosts == ("adspend.example", "localhost")
    assert settings.api_callers == ("job@p.iam.gserviceaccount.com",)


@pytest.mark.parametrize(
    ("variable", "value", "message"),
    [
        (
            "ADSPEND_WEB_SECRET_KEY",
            "short",
            "the secret key has at least 50 random characters",
        ),
        ("ADSPEND_WEB_API_TOKEN", "too-short", "an API token has at least 32 characters"),
        (
            "ADSPEND_WEB_ALERTS_SECRET",
            "too-short",
            "ADSPEND_WEB_ALERTS_SECRET: .*the alerts' signing key has at least 32 characters",
        ),
        (
            "ADSPEND_WEB_ALERTS_URL",
            "http://n8n.example.com/webhook/adspend-alerts",
            "ADSPEND_WEB_ALERTS_URL: .*n8n's webhook is https://, or plain HTTP to localhost",
        ),
        (
            "ADSPEND_WEB_ALERTS_TELEGRAM_TOKEN",
            "not-a-token",
            "ADSPEND_WEB_ALERTS_TELEGRAM_TOKEN: .*the bot's token is the one BotFather gave it",
        ),
        (
            "ADSPEND_WEB_ALERTS_TELEGRAM_CHAT",
            "the team",
            "ADSPEND_WEB_ALERTS_TELEGRAM_CHAT: .*the chat is its number",
        ),
        (
            "ADSPEND_WEB_ALERTS_TELEGRAM_URL",
            "http://telegram.example.com",
            "ADSPEND_WEB_ALERTS_TELEGRAM_URL: .*Telegram's API is https://, or plain HTTP",
        ),
        (
            "ADSPEND_WEB_PROXIES",
            "5",
            "ADSPEND_WEB_PROXIES: Input should be less than or equal to 3",
        ),
        ("ADSPEND_WEB_DATA_DUE", "25:00", "ADSPEND_WEB_DATA_DUE: Input should be in a valid time"),
        (
            "ADSPEND_WEB_DATA_DUE",
            "07:30+02:00",
            "ADSPEND_WEB_DATA_DUE: .*give the time in Kyiv, such as 07:30, without a zone",
        ),
    ],
)
def test_a_bad_setting_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, variable: str, value: str, message: str
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ADSPEND_WEB_SECRET_KEY", KEY)
    monkeypatch.setenv("ADSPEND_WEB_DATABASE_URL", "postgresql://u@h/d")
    monkeypatch.setenv(variable, value)

    with pytest.raises(ConfigError, match=message):
        load_web_settings()


def test_without_its_secrets_the_app_does_not_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ConfigError) as raised:
        load_web_settings()

    assert "ADSPEND_WEB_SECRET_KEY: Field required" in str(raised.value)
    assert "ADSPEND_WEB_DATABASE_URL: Field required" in str(raised.value)


@pytest.mark.parametrize(
    "url",
    [
        "https://adspend-mcp-870444657096.us-central1.run.app/mcp",
        "http://localhost:8090/mcp",
        "http://127.0.0.1:8090/mcp",
        "http://adspend-mcp:8090/mcp",
    ],
)
def test_the_mcp_server_is_https_or_on_this_machine_or_network(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("ADSPEND_WEB_SECRET_KEY", KEY)
    monkeypatch.setenv("ADSPEND_WEB_DATABASE_URL", "postgresql://u@h/d")
    monkeypatch.setenv("ADSPEND_WEB_ASSISTANT_MCP_URL", url)
    monkeypatch.setenv("ADSPEND_WEB_GEMINI_API_KEY", "AIza-not-a-real-key")

    assistant = WebSettings(_env_file=None).assistant()

    assert assistant.ready
    assert assistant.mcp_url == url
    assert assistant.gemini is not None
    assert "AIza" not in repr(assistant)


@pytest.mark.parametrize(
    "url",
    [
        "http://mcp.example.com/mcp",
        "http://10.0.0.5:8090/mcp",
        "ftp://adspend-mcp/mcp",
        "https://adspend-mcp/mcp?token=x",
    ],
)
def test_plain_http_to_another_host_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, url: str
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ADSPEND_WEB_SECRET_KEY", KEY)
    monkeypatch.setenv("ADSPEND_WEB_DATABASE_URL", "postgresql://u@h/d")
    monkeypatch.setenv("ADSPEND_WEB_ASSISTANT_MCP_URL", url)

    with pytest.raises(ConfigError, match=r"ADSPEND_WEB_ASSISTANT_MCP_URL: .*the MCP server is"):
        load_web_settings()


def test_without_a_key_or_a_server_the_assistant_is_not_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ADSPEND_WEB_SECRET_KEY", KEY)
    monkeypatch.setenv("ADSPEND_WEB_DATABASE_URL", "postgresql://u@h/d")
    monkeypatch.setenv("ADSPEND_WEB_ASSISTANT_MCP_URL", "http://adspend-mcp:8090/mcp")

    without_key = WebSettings(_env_file=None).assistant()
    monkeypatch.setenv("ADSPEND_WEB_GEMINI_API_KEY", "AIza-not-a-real-key")
    monkeypatch.setenv("ADSPEND_WEB_ASSISTANT_MCP_URL", "")
    without_server = WebSettings(_env_file=None).assistant()

    assert (without_key.ready, without_key.gemini) == (False, None)
    assert not without_server.ready
    assert (without_server.daily_questions, without_server.daily_total) == (30, 150)


def test_the_signing_key_turns_the_alerts_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADSPEND_WEB_SECRET_KEY", KEY)
    monkeypatch.setenv("ADSPEND_WEB_DATABASE_URL", "postgresql://u@h/d")

    off = WebSettings(_env_file=None).alerts()
    monkeypatch.setenv("ADSPEND_WEB_ALERTS_SECRET", "s" * 32)
    local = WebSettings(_env_file=None).alerts()
    monkeypatch.setenv("ADSPEND_WEB_ALERTS_URL", "http://n8n:5678/webhook/adspend-alerts")
    in_docker = WebSettings(_env_file=None).alerts()

    assert off is None
    assert local == N8nAlerts("http://127.0.0.1:5678/webhook/adspend-alerts", "s" * 32)
    assert isinstance(in_docker, N8nAlerts)
    assert in_docker.url == "http://n8n:5678/webhook/adspend-alerts"
    assert "s" * 32 not in repr(in_docker)


TOKEN = "1234567890:AAtests-only-bot-token-tests-only"


def test_the_bots_token_and_chat_send_the_alerts_to_telegram(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ADSPEND_WEB_SECRET_KEY", KEY)
    monkeypatch.setenv("ADSPEND_WEB_DATABASE_URL", "postgresql://u@h/d")
    monkeypatch.setenv("ADSPEND_WEB_ALERTS_TELEGRAM_TOKEN", TOKEN)
    monkeypatch.setenv("ADSPEND_WEB_ALERTS_TELEGRAM_CHAT", "-1001234567890")

    on_cloud = WebSettings(_env_file=None).alerts()
    monkeypatch.setenv("ADSPEND_WEB_ALERTS_TELEGRAM_URL", "http://fake-telegram:8081/")
    in_a_test = WebSettings(_env_file=None).alerts()

    assert on_cloud == TelegramAlerts("-1001234567890", TOKEN, TELEGRAM_API)
    assert in_a_test == TelegramAlerts("-1001234567890", TOKEN, "http://fake-telegram:8081")
    assert TOKEN not in repr(on_cloud)


@pytest.mark.parametrize(
    ("variables", "message"),
    [
        (
            {
                "ALERTS_SECRET": "s" * 32,
                "ALERTS_TELEGRAM_TOKEN": TOKEN,
                "ALERTS_TELEGRAM_CHAT": "42",
            },
            "alerts go to n8n or to Telegram, not both: set ADSPEND_WEB_ALERTS_SECRET or",
        ),
        (
            {"ALERTS_TELEGRAM_TOKEN": TOKEN},
            "alerts to Telegram need both ADSPEND_WEB_ALERTS_TELEGRAM_TOKEN and",
        ),
        (
            {"ALERTS_TELEGRAM_CHAT": "@adspend_alerts"},
            "alerts to Telegram need both ADSPEND_WEB_ALERTS_TELEGRAM_TOKEN and",
        ),
    ],
)
def test_alerts_go_to_one_place_with_all_it_needs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, variables: dict[str, str], message: str
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ADSPEND_WEB_SECRET_KEY", KEY)
    monkeypatch.setenv("ADSPEND_WEB_DATABASE_URL", "postgresql://u@h/d")
    for name, value in variables.items():
        monkeypatch.setenv(f"ADSPEND_WEB_{name}", value)

    with pytest.raises(ConfigError) as raised:
        load_web_settings()

    assert str(raised.value).startswith(f"invalid app settings: {message}")
    assert TOKEN not in str(raised.value)


@pytest.fixture
def production(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[ModuleType]:
    """The settings module evaluated again as Cloud Run configures it; the running Django keeps
    the settings it started with."""
    monkeypatch.chdir(tmp_path)
    for name, value in {
        "ADSPEND_WEB_SECRET_KEY": KEY,
        "ADSPEND_WEB_DATABASE_URL": "postgresql://u:p@h/d?sslmode=require",
        "ADSPEND_WEB_ALLOWED_HOSTS": "adspend-web-870444657096.us-central1.run.app",
        "ADSPEND_WEB_HTTPS": "true",
        "ADSPEND_WEB_PROXIES": "1",
        "ADSPEND_WEB_STATIC_MANIFEST": "true",
        "ADSPEND_WEB_STATIC_ROOT": "/app/static",
    }.items():
        monkeypatch.setenv(name, value)
    import adspend.web.settings as module

    yield importlib.reload(module)
    monkeypatch.undo()
    importlib.reload(module)


def test_on_cloud_run_everything_is_https_only(production: ModuleType) -> None:
    assert production.DEBUG is False
    assert production.SECURE_SSL_REDIRECT is True
    assert production.SESSION_COOKIE_SECURE is True
    assert production.CSRF_COOKIE_SECURE is True
    assert production.SECURE_HSTS_SECONDS == 365 * 24 * 3600
    assert production.SECURE_PROXY_SSL_HEADER == ("HTTP_X_FORWARDED_PROTO", "https")
    assert production.CSRF_TRUSTED_ORIGINS == [
        "https://adspend-web-870444657096.us-central1.run.app"
    ]
    assert production.STATIC_ROOT == "/app/static"
    assert "Manifest" in production.STORAGES["staticfiles"]["BACKEND"]
    assert production.PASSWORD_HASHERS[0] == "adspend.web.hashers.Argon2idHasher"


def test_the_manage_command_names_a_missing_setting(tmp_path: Path) -> None:
    clean = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}

    done = subprocess.run(
        [sys.executable, "-m", "adspend.web.manage", "check"],
        cwd=tmp_path,
        env=clean,
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 2
    assert "error: invalid app settings: ADSPEND_WEB_SECRET_KEY: Field required" in done.stderr


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        (Decimal("48043.05"), "48\N{THIN SPACE}043"),
        (Decimal("0.5"), "0"),
        (Decimal("1.5"), "2"),
        (None, "-"),
    ],
)
def test_amounts_are_whole_hryvnias_with_spaced_thousands(
    value: Decimal | None, shown: str
) -> None:
    assert uah(value) == shown


def test_kopecks_ratios_and_labels() -> None:
    assert kopecks(Decimal("650000")) == "650\N{THIN SPACE}000.00"
    assert percent(Decimal("1.146")) == "114.6\N{NO-BREAK SPACE}%"
    assert (kopecks(None), percent(None), share(None)) == ("-", "-", "-")
    assert label("no_budget") == "no budget"
