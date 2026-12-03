"""The adapters the settings ask for: the accounts and budgets, the connectors, the landing tables,
the raw archive and the HTTP clients. This module is the one place that knows every adapter; the use
cases get theirs passed in."""

from collections.abc import Callable

import httpx

from adspend import __version__
from adspend.connectors.google_ads import GoogleAdsSource
from adspend.connectors.http import Http, RetryPolicy
from adspend.connectors.meta import MetaSource
from adspend.connectors.tiktok import TikTokSource
from adspend.core.accounts import parse_accounts
from adspend.core.budgets import parse_budgets_csv
from adspend.core.errors import ConfigError
from adspend.core.models import Budget, Client
from adspend.core.platforms import Platform
from adspend.core.ports import CampaignSource, LandingSink, RawArchive
from adspend.settings import Settings
from adspend.storage.duckdb_landing import DuckDBLanding
from adspend.storage.raw_archive import LocalRawArchive

type HttpClientFor = Callable[[Settings], httpx.AsyncClient]


def clients(settings: Settings) -> tuple[Client, ...]:
    path = settings.accounts_file
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"cannot read the accounts file {path}: {e.strerror}") from e
    return parse_accounts(text, source=str(path))


def budgets(settings: Settings) -> tuple[Budget, ...]:
    path = settings.budgets_file
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"cannot read the budgets file {path}: {e.strerror}") from e
    return parse_budgets_csv(text, source=str(path))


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
