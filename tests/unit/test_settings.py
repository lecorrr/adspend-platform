from collections.abc import Callable
from pathlib import Path

import pytest

from adspend.core.errors import ConfigError
from adspend.settings import Settings, load_settings


def _live(monkeypatch: pytest.MonkeyPatch, **values: str) -> Settings:
    monkeypatch.setenv("ADSPEND_MODE", "live")
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return Settings()


def test_synthetic_mode_points_every_platform_at_the_fake_server() -> None:
    settings = Settings(fake_ads_url="http://127.0.0.1:9999")

    google = settings.google_ads_config()
    assert (google.base_url, google.token_url) == (
        "http://127.0.0.1:9999",
        "http://127.0.0.1:9999/token",
    )
    assert settings.meta_config().base_url == "http://127.0.0.1:9999"
    assert settings.tiktok_config().base_url == "http://127.0.0.1:9999"
    assert settings.nbu_config().base_url == "http://127.0.0.1:9999"


@pytest.mark.parametrize(
    ("build", "missing"),
    [
        (
            Settings.google_ads_config,
            "ADSPEND_GOOGLE_ADS__CLIENT_ID, ADSPEND_GOOGLE_ADS__CLIENT_SECRET",
        ),
        (Settings.meta_config, "ADSPEND_META__ACCESS_TOKEN"),
        (Settings.tiktok_config, "ADSPEND_TIKTOK__ACCESS_TOKEN"),
    ],
)
def test_live_mode_names_each_missing_credential(
    monkeypatch: pytest.MonkeyPatch, build: Callable[[Settings], object], missing: str
) -> None:
    settings = _live(monkeypatch)

    with pytest.raises(ConfigError, match=f"live mode needs {missing}.*docs/setup/accounts.md"):
        build(settings)


def test_live_mode_needs_credentials_only_for_the_platforms_in_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _live(monkeypatch, ADSPEND_META__ACCESS_TOKEN="meta-token")

    assert settings.meta_config().access_token == "meta-token"
    assert settings.nbu_config().base_url == "https://bank.gov.ua"
    with pytest.raises(ConfigError):
        settings.tiktok_config()


def test_live_google_settings_come_from_nested_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _live(
        monkeypatch,
        ADSPEND_GOOGLE_ADS__CLIENT_ID="client.apps.googleusercontent.com",
        ADSPEND_GOOGLE_ADS__CLIENT_SECRET="client-secret",
        ADSPEND_GOOGLE_ADS__REFRESH_TOKEN="refresh-token",
        ADSPEND_GOOGLE_ADS__LOGIN_CUSTOMER_ID="123-456-7890",
    )

    config = settings.google_ads_config()

    assert config.base_url == "https://googleads.googleapis.com"
    assert config.login_customer_id == "1234567890"
    assert config.developer_token is None
    assert "client-secret" not in repr(config)
    assert "refresh-token" not in repr(config)
    assert "refresh-token" not in repr(settings)


def test_settings_are_read_from_the_env_file(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "ADSPEND_MODE=live\nADSPEND_TIKTOK__ACCESS_TOKEN=from-file\nADSPEND_CONCURRENCY=2\n",
        encoding="utf-8",
    )

    settings = Settings()

    assert settings.tiktok_config().access_token == "from-file"
    assert settings.concurrency == 2


def test_a_named_settings_file_is_read_instead_of_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text("ADSPEND_RETRY_ATTEMPTS=9\n", encoding="utf-8")
    mounted = tmp_path / "secrets" / "adspend.env"
    mounted.parent.mkdir()
    mounted.write_text(
        "ADSPEND_MODE=live\nADSPEND_META__ACCESS_TOKEN=from-secret\nADSPEND_CONCURRENCY=3\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ADSPEND_ENV_FILE", str(mounted))
    monkeypatch.setenv("ADSPEND_CONCURRENCY", "7")

    settings = load_settings()

    assert settings.meta_config().access_token == "from-secret"
    assert settings.retry_attempts == 5
    assert settings.concurrency == 7


@pytest.mark.parametrize("name", ["missing.env", "."])
def test_a_named_settings_file_that_is_not_there_stops_at_startup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    monkeypatch.setenv("ADSPEND_ENV_FILE", str(tmp_path / name))

    with pytest.raises(ConfigError, match=r"ADSPEND_ENV_FILE names .+, which is not a file"):
        load_settings()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("ADSPEND_MODE", "production"),
        ("ADSPEND_CONCURRENCY", "0"),
        ("ADSPEND_HTTP_TIMEOUT_S", "-1"),
        ("ADSPEND_WAREHOUSE", "snowflake"),
        ("ADSPEND_ARCHIVE", "s3"),
        ("ADSPEND_BIGQUERY__PROJECT", "My Project"),
        ("ADSPEND_BIGQUERY__LANDING_DATASET", "landing-data"),
        ("ADSPEND_GCS__BUCKET", "Bad_Bucket!"),
    ],
)
def test_invalid_values_stop_at_startup(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError, match=f"invalid settings: {name}: "):
        load_settings()


@pytest.mark.parametrize(
    ("build", "missing"),
    [
        (Settings.bigquery_project, "The BigQuery warehouse needs ADSPEND_BIGQUERY__PROJECT"),
        (Settings.gcs_bucket, "The Cloud Storage archive needs ADSPEND_GCS__BUCKET"),
    ],
)
def test_google_cloud_needs_its_names(build: Callable[[Settings], object], missing: str) -> None:
    with pytest.raises(ConfigError, match=f"{missing}.*docs/setup/google-cloud.md"):
        build(Settings())


def test_google_cloud_defaults_fit_the_free_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADSPEND_BIGQUERY__PROJECT", "adspend-demo")
    monkeypatch.setenv("ADSPEND_GCS__BUCKET", "adspend-demo-raw")

    settings = load_settings()

    assert (settings.warehouse, settings.archive) == ("duckdb", "local")
    assert settings.bigquery_project() == "adspend-demo"
    assert settings.bigquery.location == "US"
    assert (settings.bigquery.landing_dataset, settings.bigquery.analytics_dataset) == (
        "adspend_landing",
        "adspend_analytics",
    )
    assert settings.gcs_bucket() == "adspend-demo-raw"


@pytest.mark.parametrize(
    ("url", "kept"),
    [
        (
            "https://adspend-web-870444657096.us-central1.run.app/",
            "https://adspend-web-870444657096.us-central1.run.app",
        ),
        ("http://127.0.0.1:8000", "http://127.0.0.1:8000"),
        ("http://localhost:8000/", "http://localhost:8000"),
        ("", ""),
    ],
)
def test_the_apps_address_is_kept_without_a_trailing_slash(
    monkeypatch: pytest.MonkeyPatch, url: str, kept: str
) -> None:
    monkeypatch.setenv("ADSPEND_APP__URL", url)

    assert load_settings().app.url == kept


@pytest.mark.parametrize(
    "url",
    [
        "http://adspend.example.com",
        "http://10.0.0.5:8000",
        "https://adspend.example.com/api",
        "https://adspend.example.com?x=1",
        "ftp://adspend.example.com",
    ],
)
def test_tokens_never_go_to_an_address_over_plain_http_or_with_a_path(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("ADSPEND_APP__URL", url)

    with pytest.raises(ConfigError, match="ADSPEND_APP__URL: Value error, the app's address is"):
        load_settings()


def test_erpnext_keys_go_over_https_or_to_this_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADSPEND_ERPNEXT__URL", "http://localhost:8080/")
    assert load_settings().erpnext.url == "http://localhost:8080"

    monkeypatch.setenv("ADSPEND_ERPNEXT__URL", "http://erp.agency.ua")
    with pytest.raises(ConfigError, match="ADSPEND_ERPNEXT__URL: Value error, ERPNext's address"):
        load_settings()


@pytest.mark.parametrize(
    ("name", "value"),
    [("ADSPEND_ERPNEXT__BILLING_USER", "billing"), ("ADSPEND_BILLING__SETTLE_DAYS", "29")],
)
def test_the_billing_user_is_an_address_and_settling_takes_four_weeks_at_most(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError, match=name):
        load_settings()
