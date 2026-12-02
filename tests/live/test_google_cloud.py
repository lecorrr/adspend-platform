"""Checks against your BigQuery project and Cloud Storage bucket: run them with `make live`.

They need ADSPEND_WAREHOUSE=bigquery and ADSPEND_ARCHIVE=gcs with the names in .env, and Google
credentials (`gcloud auth application-default login`). Each run works in a throwaway dataset and
object prefix and removes them afterwards; it processes a few hundred MB of the free terabyte.
"""

import gzip
import json
import secrets
from datetime import UTC, datetime
from decimal import Decimal

import google.cloud.storage as gcs
import pytest
from google.cloud import bigquery

from adspend.core.dates import local_today, trailing_window
from adspend.core.errors import StorageError
from adspend.core.models import (
    DEFAULT_CONVERSIONS,
    AdAccount,
    CampaignDay,
    FxRate,
    LandedTotal,
    RawPage,
    Run,
)
from adspend.core.platforms import Platform
from adspend.settings import Settings, load_settings
from adspend.storage.bigquery_landing import BigQueryLanding
from adspend.storage.gcs_archive import GcsRawArchive

pytestmark = pytest.mark.live

RUN = Run.start()
WINDOW = trailing_window(local_today(datetime.now(tz=UTC), "UTC"), 3)
ACCOUNT = AdAccount(
    client_id="live-check",
    platform=Platform.META,
    account_id="1",
    name="Live check",
    currency="USD",
    timezone="UTC",
    conversions=DEFAULT_CONVERSIONS[Platform.META],
    lookback_days=7,
)


def _settings(switch: str, value: str) -> Settings:
    settings = load_settings()
    if getattr(settings, switch) != value:
        pytest.skip(f"set ADSPEND_{switch.upper()}={value} in .env to check it")
    return settings


def _row(day_offset: int, campaign_id: str = "c1") -> CampaignDay:
    days = list(WINDOW.each_day())
    return CampaignDay(
        platform=Platform.META,
        account_id="1",
        campaign_id=campaign_id,
        campaign_name="Live check",
        day=days[day_offset],
        currency="USD",
        impressions=1000,
        clicks=12,
        spend_micros=12_345_678,
        conversions=1.5,
        conversion_value_micros=99_000_000,
        extra={"clicks_all": 20, "actions": {"omni_purchase": "1.5"}},
    )


def test_bigquery_replaces_windows_exactly() -> None:
    settings = _settings("warehouse", "bigquery")
    project, location = settings.bigquery_project(), settings.bigquery.location
    client = bigquery.Client(project=project, location=location)
    dataset = f"adspend_live_{secrets.token_hex(4)}"
    try:
        landing = BigQueryLanding(client, dataset, location)
        assert landing.replace_window(RUN, ACCOUNT, WINDOW, [_row(0), _row(1), _row(2)]) == 3
        assert landing.replace_window(RUN, ACCOUNT, WINDOW, [_row(1), _row(2, "c2")]) == 2
        # The second replace dropped the first day and the c1 row on the last day.
        assert landing.totals() == [
            LandedTotal("meta", "1", "USD", 2, _row(1).day, _row(2).day, 2 * 12_345_678)
        ]
        assert (
            landing.replace_fx(RUN, WINDOW, [FxRate(WINDOW.end, "USD", Decimal("41.345678"))]) == 1
        )
        table = f"{project}.{dataset}"
        (rate,) = client.query(f"SELECT uah_per_unit FROM `{table}.landing_fx_rate`").result()
        assert rate["uah_per_unit"] == Decimal("41.345678")
        extras = client.query(
            f"SELECT JSON_VALUE(extra, '$.clicks_all') AS clicks_all "
            f"FROM `{table}.landing_campaign_day`"
        ).result()
        assert [row["clicks_all"] for row in extras] == ["20", "20"]
        tables = {t.table_id for t in client.list_tables(table)}
        assert not any(name.startswith("_stage_") for name in tables)
    finally:
        client.delete_dataset(f"{project}.{dataset}", delete_contents=True, not_found_ok=True)
        client.close()


def test_the_bucket_keeps_archives_and_never_overwrites_them() -> None:
    settings = _settings("archive", "gcs")
    bucket = gcs.Client(project=settings.bigquery.project or None).bucket(settings.gcs_bucket())
    prefix = f"live-check/{secrets.token_hex(4)}"
    page = RawPage("GET", "/v26.0/act_1/insights", {}, 200, RUN.started_at, {"data": []})
    archive = GcsRawArchive(bucket, prefix=prefix)
    try:
        location = archive.write(RUN, "meta/1", WINDOW, [page])
        name = location.removeprefix(f"gs://{bucket.name}/")
        record = json.loads(gzip.decompress(bucket.blob(name).download_as_bytes()))
        assert record["body"] == {"data": []}
        with pytest.raises(StorageError, match="already exists"):
            archive.write(RUN, "meta/1", WINDOW, [page])
    finally:
        for blob in bucket.list_blobs(prefix=prefix):
            blob.delete()
