"""The adapters the settings ask for: the accounts and budgets files, the connectors, the app's
API, ERPNext, the landing tables, the models to read back for reports and for the assistant's
tools, the raw archive and the HTTP clients.
This module is the one place that knows every adapter; the use cases get theirs passed in."""

from collections.abc import Callable
from pathlib import Path

import httpx

from adspend import __version__
from adspend.connectors.app import AppApi, google_identity_tokens, static_token
from adspend.connectors.erpnext import ErpNext, ErpNextInvoices
from adspend.connectors.google_ads import GoogleAdsSource
from adspend.connectors.http import Http, RetryPolicy
from adspend.connectors.meta import MetaSource
from adspend.connectors.tiktok import TikTokSource
from adspend.core.accounts import parse_accounts
from adspend.core.budgets import parse_budgets_csv
from adspend.core.errors import ConfigError
from adspend.core.models import Budget, Client
from adspend.core.platforms import Platform
from adspend.core.ports import (
    CampaignSource,
    InvoiceBook,
    LandingSink,
    RawArchive,
    ReportsSource,
    WarehouseReader,
)
from adspend.settings import Settings
from adspend.storage.duckdb_landing import DuckDBLanding
from adspend.storage.duckdb_reports import DuckDBReports
from adspend.storage.duckdb_warehouse import DuckDBWarehouse
from adspend.storage.raw_archive import LocalRawArchive

type HttpClientFor = Callable[[Settings], httpx.AsyncClient]


def clients_from_file(settings: Settings) -> tuple[Client, ...]:
    path = settings.accounts_file
    return parse_accounts(read_text(path, "accounts file"), source=str(path))


def budgets_from_file(settings: Settings) -> tuple[Budget, ...]:
    path = settings.budgets_file
    return parse_budgets_csv(read_text(path, "budgets file"), source=str(path))


def read_text(path: Path, what: str) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"cannot read the {what} {path}: {e.strerror}") from e


def build_sources(
    settings: Settings, http: Http, platforms: set[Platform]
) -> dict[Platform, CampaignSource]:
    """Connectors only for the platforms in use, so credentials are needed only for those."""
    sources: dict[Platform, CampaignSource] = {}
    for platform in platforms:
        if platform is Platform.GOOGLE_ADS:
            sources[platform] = GoogleAdsSource(settings.google_ads_config(), http)
        elif platform is Platform.META:
            sources[platform] = MetaSource(settings.meta_config(), http)
        else:
            sources[platform] = TikTokSource(settings.tiktok_config(), http)
    return sources


def landing(settings: Settings) -> LandingSink:
    if settings.warehouse == "duckdb":
        return DuckDBLanding(settings.data_dir / "landing.duckdb")
    project = settings.bigquery_project()
    try:
        from google.cloud import bigquery

        from adspend.storage.bigquery_landing import BigQueryLanding
    except ImportError as e:
        raise ConfigError("the BigQuery warehouse needs its extra: uv sync --extra gcp") from e
    client = google_client(
        lambda: bigquery.Client(project=project, location=settings.bigquery.location)
    )
    return BigQueryLanding(client, settings.bigquery.landing_dataset, settings.bigquery.location)


def archive(settings: Settings) -> RawArchive:
    if settings.archive == "local":
        return LocalRawArchive(settings.data_dir / "raw")
    bucket = settings.gcs_bucket()
    try:
        import google.cloud.storage as gcs

        from adspend.storage.gcs_archive import GcsRawArchive
    except ImportError as e:
        raise ConfigError("the Cloud Storage archive needs its extra: uv sync --extra gcp") from e
    client = google_client(lambda: gcs.Client(project=settings.bigquery.project or None))
    return GcsRawArchive(client.bucket(bucket), settings.gcs.prefix)


def google_client[T](create: Callable[[], T]) -> T:
    from google.auth.exceptions import DefaultCredentialsError

    try:
        return create()
    except DefaultCredentialsError as e:
        raise ConfigError(
            "no Google Cloud credentials: run `gcloud auth application-default login`; "
            "see docs/setup/google-cloud.md"
        ) from e


def reports(settings: Settings) -> ReportsSource:
    """The models dbt built on the warehouse in the settings, to read back."""
    if settings.warehouse == "duckdb":
        return DuckDBReports(settings.data_dir / "analytics.duckdb")
    project = settings.bigquery_project()
    try:
        from google.cloud import bigquery

        from adspend.storage.bigquery_reports import BigQueryReports
    except ImportError as e:
        raise ConfigError("the BigQuery warehouse needs its extra: uv sync --extra gcp") from e
    client = google_client(
        lambda: bigquery.Client(project=project, location=settings.bigquery.location)
    )
    return BigQueryReports(client, settings.bigquery.analytics_dataset, settings.bigquery.location)


def warehouse_reader(settings: Settings) -> WarehouseReader:
    """The models the assistant's tools read, on the warehouse in the settings."""
    if settings.warehouse == "duckdb":
        return DuckDBWarehouse(settings.data_dir / "analytics.duckdb")
    project = settings.bigquery_project()
    try:
        from google.cloud import bigquery

        from adspend.storage.bigquery_warehouse import BigQueryWarehouse
    except ImportError as e:
        raise ConfigError("the BigQuery warehouse needs its extra: uv sync --extra gcp") from e
    client = google_client(
        lambda: bigquery.Client(project=project, location=settings.bigquery.location)
    )
    return BigQueryWarehouse(
        client, settings.bigquery.analytics_dataset, settings.bigquery.location
    )


def app_api(settings: Settings, http: Http) -> AppApi:
    """The app's API, with the job's identity token on Google Cloud or the local app's token."""
    app = settings.app
    if not app.url:
        raise ConfigError("the app's API needs ADSPEND_APP__URL")
    token = app.token.get_secret_value()
    tokens = static_token(token) if token else google_identity_tokens(http, app.audience or app.url)
    return AppApi(app.url, tokens, http)


def invoice_book(settings: Settings, http: Http) -> InvoiceBook:
    """ERPNext as the billing user."""
    return ErpNextInvoices(ErpNext(settings.erpnext_config(), http))


def erpnext_admin(settings: Settings, http: Http) -> ErpNext:
    """ERPNext as an administrator, for its setup."""
    return ErpNext(settings.erpnext_admin_config(), http)


def landing_name(settings: Settings) -> str:
    if settings.warehouse == "bigquery":
        return f"BigQuery {settings.bigquery.project}.{settings.bigquery.landing_dataset}"
    return str(settings.data_dir / "landing.duckdb")


def http(settings: Settings, client: httpx.AsyncClient) -> Http:
    return Http(client, retry=RetryPolicy(attempts=settings.retry_attempts))


def http_client(settings: Settings) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=settings.http_timeout_s,
        headers={"User-Agent": f"adspend-platform/{__version__}"},
    )
