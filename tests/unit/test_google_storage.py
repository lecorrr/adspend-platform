import gzip
import json
import threading
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest
from google.api_core import exceptions as google_errors
from google.cloud import bigquery

from adspend.core.dates import trailing_window
from adspend.core.errors import ConfigError, StorageError
from adspend.core.models import Budget, Client, FxRate, LandedTotal, RawPage, Run
from adspend.storage.bigquery_landing import BigQueryLanding
from adspend.storage.gcs_archive import GcsRawArchive
from adspend.storage.raw_archive import LocalRawArchive
from tests.google_fakes import FakeBigQuery, FakeBucket
from tests.support import AS_OF, NOW, make_account, make_day

RUN = Run(id="20261202T093000Z-00ab12cd", started_at=NOW)
WEEK = trailing_window(AS_OF, 7)
PAGE = RawPage("GET", "/v26.0/act_1/insights", {"after": "x"}, 200, NOW, {"spend": Decimal("0.10")})


def _landing(fake: FakeBigQuery, dataset: str = "adspend_landing") -> BigQueryLanding:
    return BigQueryLanding(cast(bigquery.Client, fake), dataset, "US", now=lambda: NOW)


def test_a_new_dataset_is_created_and_migrated_once() -> None:
    fake = FakeBigQuery()

    _landing(fake)

    assert fake.datasets == [("adspend-demo.adspend_landing", "US")]
    ddl = [s.sql for s in fake.statements if "CREATE TABLE" in s.sql]
    assert any("landing_campaign_day" in sql and "PARTITION BY day" in sql for sql in ddl)
    assert any("landing_fx_rate" in sql for sql in ddl)
    assert any("landing_budget" in sql for sql in ddl)
    assert any("landing_client" in sql for sql in ddl)
    assert [s.params for s in fake.statements if "INSERT INTO" in s.sql] == [
        {"version": "0001_landing_tables"},
        {"version": "0002_budgets"},
        {"version": "0003_clients"},
    ]

    again = FakeBigQuery(applied={"0001_landing_tables", "0002_budgets", "0003_clients"})
    _landing(again)
    assert not any("adspend_landing.landing_" in s.sql for s in again.statements)


def test_a_warehouse_from_the_last_release_gets_only_the_new_migration() -> None:
    fake = FakeBigQuery(applied={"0001_landing_tables", "0002_budgets"})

    _landing(fake)

    ddl = [s.sql for s in fake.statements if "CREATE TABLE IF NOT EXISTS" in s.sql]
    created = [sql.split("`")[1] for sql in ddl]
    assert created == [
        "adspend-demo.adspend_landing.schema_migrations",
        "adspend-demo.adspend_landing.landing_client",
    ]


def test_the_clients_names_are_staged_and_replaced_as_a_whole() -> None:
    fake = FakeBigQuery()
    clients = [Client("kvitka", "Квітка", ()), Client("nordic-gear", "Nordic Gear", ())]

    assert _landing(fake).replace_clients(RUN, clients) == 2

    ((staging, loaded),) = fake.loads
    assert staging == "adspend-demo.adspend_landing._stage_20261202T093000Z_00ab12cd_clients"
    assert loaded[0] == {
        "client_id": "kvitka",
        "client_name": "Квітка",
        "run_id": RUN.id,
        "loaded_at": NOW.isoformat(),
    }
    (merge,) = fake.merges()
    sql = " ".join(merge.sql.split())
    assert "MERGE `adspend-demo.adspend_landing.landing_client` AS target" in sql
    assert "WHEN NOT MATCHED BY SOURCE THEN DELETE" in sql
    assert fake.deleted == [staging]


def test_a_refused_clients_merge_is_a_storage_error() -> None:
    fake = FakeBigQuery(failures={"landing_client` AS target": google_errors.BadRequest("no")})

    with pytest.raises(StorageError, match="BigQuery: replacing the clients failed"):
        _landing(fake).replace_clients(RUN, [Client("kvitka", "Kvitka", ())])


def test_budgets_are_staged_and_replaced_as_a_whole_by_one_merge() -> None:
    fake = FakeBigQuery()
    budgets = [Budget("acme", date(2026, 12, 1), 1_500_000), Budget("beta", date(2026, 11, 1), 0)]

    assert _landing(fake).replace_budgets(RUN, budgets) == 2

    ((staging, loaded),) = fake.loads
    assert staging == "adspend-demo.adspend_landing._stage_20261202T093000Z_00ab12cd_budgets"
    assert loaded[0] == {
        "client_id": "acme",
        "month": "2026-12-01",
        "budget_micros": 1_500_000,
        "run_id": RUN.id,
        "loaded_at": NOW.isoformat(),
    }
    (merge,) = fake.merges()
    sql = " ".join(merge.sql.split())
    assert "MERGE `adspend-demo.adspend_landing.landing_budget` AS target" in sql
    assert f"USING `{staging}` AS source ON FALSE" in sql
    # No condition on the delete: every budget is replaced.
    assert "WHEN NOT MATCHED BY SOURCE THEN DELETE" in sql
    assert fake.deleted == [staging]


def test_no_budgets_stage_nothing_and_still_empty_the_table() -> None:
    fake = FakeBigQuery()

    assert _landing(fake).replace_budgets(RUN, []) == 0

    assert fake.loads == []
    assert len(fake.merges()) == 1


def test_a_refused_budget_merge_is_a_storage_error_and_drops_the_staging_table() -> None:
    fake = FakeBigQuery(failures={"landing_budget` AS target": google_errors.BadRequest("no")})

    with pytest.raises(StorageError, match="BigQuery: replacing the budgets failed"):
        _landing(fake).replace_budgets(RUN, [Budget("acme", date(2026, 12, 1), 1)])
    assert fake.deleted == ["adspend-demo.adspend_landing._stage_20261202T093000Z_00ab12cd_budgets"]


@pytest.mark.parametrize("location", ["US", "us"])
def test_an_existing_dataset_is_used_without_asking_to_create_it(location: str) -> None:
    fake = FakeBigQuery(existing={"adspend-demo.adspend_landing": location})

    _landing(fake)

    assert fake.datasets == []
    assert any("landing_campaign_day" in s.sql for s in fake.statements)


def test_a_dataset_in_another_location_is_a_configuration_error() -> None:
    fake = FakeBigQuery(existing={"adspend-demo.adspend_landing": "EU"})

    with pytest.raises(ConfigError, match="is in EU, but ADSPEND_BIGQUERY__LOCATION is US"):
        _landing(fake)
    assert fake.statements == []


def test_a_dataset_that_cannot_be_read_is_a_storage_error() -> None:
    fake = FakeBigQuery(failures={"get_dataset": google_errors.Forbidden("Access Denied")})

    with pytest.raises(StorageError, match=r"reading the dataset adspend-demo\.adspend_landing"):
        _landing(fake)
    assert fake.datasets == []


@pytest.mark.parametrize(("project", "dataset"), [("adspend-demo", "landing`; DROP"), ("x", "ok")])
def test_names_that_are_not_bigquery_names_are_refused(project: str, dataset: str) -> None:
    with pytest.raises(ConfigError, match="not a BigQuery project and dataset"):
        _landing(FakeBigQuery(project=project), dataset)


def test_a_window_is_loaded_into_staging_and_replaced_by_one_merge() -> None:
    fake = FakeBigQuery()
    account = make_account(currency="UAH")
    rows = [make_day(account, day=day, extra={"clicks_all": 30}) for day in WEEK.each_day()]

    assert _landing(fake).replace_window(RUN, account, WEEK, rows) == 7

    ((staging, loaded),) = fake.loads
    assert (
        staging == "adspend-demo.adspend_landing._stage_20261202T093000Z_00ab12cd_meta_1234567890"
    )
    assert fake.created[staging] == NOW + timedelta(hours=6)
    assert loaded[0] | {"extra": json.loads(str(loaded[0]["extra"]))} == {
        "platform": "meta",
        "account_id": "1234567890",
        "client_id": "acme",
        "campaign_id": "111",
        "campaign_name": "Campaign",
        "day": "2026-11-26",
        "currency": "UAH",
        "impressions": 1000,
        "clicks": 20,
        "spend_micros": 12_340_000,
        "conversions": 2.0,
        "conversion_value_micros": 99_000_000,
        "extra": {"clicks_all": 30},
        "run_id": RUN.id,
        "loaded_at": NOW.isoformat(),
    }
    (merge,) = fake.merges()
    sql = " ".join(merge.sql.split())
    assert f"USING `{staging}` AS source ON FALSE" in sql
    # Every target row of this account in the window goes, and every staged row comes in.
    assert (
        "WHEN NOT MATCHED BY SOURCE AND target.platform = @platform"
        " AND target.account_id = @account_id"
        " AND target.day BETWEEN @first_day AND @last_day THEN DELETE"
    ) in sql
    assert "WHEN NOT MATCHED BY TARGET THEN INSERT" in sql
    assert "PARSE_JSON(source.extra)" in sql
    assert merge.params == {
        "platform": "meta",
        "account_id": "1234567890",
        "first_day": WEEK.start,
        "last_day": WEEK.end,
    }
    assert fake.deleted == [staging]


def test_an_empty_window_still_deletes_what_was_there() -> None:
    fake = FakeBigQuery()

    assert _landing(fake).replace_window(RUN, make_account(), WEEK, []) == 0

    assert fake.loads == []
    assert len(fake.merges()) == 1
    assert len(fake.deleted) == 1


@pytest.mark.parametrize("failing", ["MERGE", "_stage_"])
def test_a_failed_load_or_merge_names_the_account_and_drops_the_staging_table(
    failing: str,
) -> None:
    fake = FakeBigQuery()
    landing = _landing(fake)
    fake.failures[failing] = google_errors.BadRequest("Query error: something broke")
    account = make_account()

    with pytest.raises(StorageError, match=r"BigQuery: .* failed: 400 Query error"):
        landing.replace_window(RUN, account, WEEK, [make_day(account)])
    assert len(fake.deleted) == 1
    assert len(fake.merges()) == (1 if failing == "MERGE" else 0)


def test_merges_run_one_at_a_time() -> None:
    fake = FakeBigQuery()
    landing = _landing(fake)
    accounts = [make_account(account_id=str(n)) for n in range(6)]

    threads = [
        threading.Thread(target=landing.replace_window, args=(RUN, a, WEEK, [make_day(a)]))
        for a in accounts
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(fake.merges()) == 6
    assert fake.most_merges_at_once == 1


def test_exchange_rates_keep_every_digit() -> None:
    fake = FakeBigQuery()
    rates = [FxRate(AS_OF, "USD", Decimal("41.345678"))]

    assert _landing(fake).replace_fx(RUN, WEEK, rates) == 1

    ((staging, loaded),) = fake.loads
    assert staging.endswith("_stage_20261202T093000Z_00ab12cd_fx")
    assert loaded == [
        {
            "day": "2026-12-02",
            "currency": "USD",
            "uah_per_unit": "41.345678",
            "run_id": RUN.id,
            "loaded_at": NOW.isoformat(),
        }
    ]
    (merge,) = fake.merges()
    sql = " ".join(merge.sql.split())
    assert (
        "WHEN NOT MATCHED BY SOURCE AND target.day BETWEEN @first_day AND @last_day THEN DELETE"
    ) in sql
    assert "CAST(source.uah_per_unit AS NUMERIC)" in sql
    assert merge.params == {"first_day": WEEK.start, "last_day": WEEK.end}


def test_totals_and_close() -> None:
    fake = FakeBigQuery(
        totals=[
            {
                "platform": "meta",
                "account_id": "1",
                "currency": "UAH",
                "row_count": 7,
                "first_day": WEEK.start,
                "last_day": WEEK.end,
                "spend_micros": 70_000_000,
            }
        ]
    )
    landing = _landing(fake)

    assert landing.totals() == [
        LandedTotal("meta", "1", "UAH", 7, WEEK.start, WEEK.end, 70_000_000)
    ]
    landing.close()
    assert fake.closed


def test_the_bucket_archive_matches_the_local_archive(tmp_path: Path) -> None:
    bucket = FakeBucket()

    location = GcsRawArchive(bucket, prefix="raw/").write(RUN, "meta/123", WEEK, [PAGE])

    name = f"raw/meta/123/2026-11-26_2026-12-02/{RUN.id}.jsonl.gz"
    assert location == f"gs://adspend-raw/{name}"
    data, content_type = bucket.objects[name]
    assert content_type == "application/gzip"
    assert json.loads(gzip.decompress(data))["body"] == {"spend": "0.10"}
    local = LocalRawArchive(tmp_path).write(RUN, "meta/123", WEEK, [PAGE])
    assert Path(local).read_bytes() == data


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (None, "already exists"),
        (google_errors.ServiceUnavailable("try later"), "writing gs://.* failed: 503 try later"),
    ],
)
def test_a_failed_upload_is_a_storage_error(failure: Exception | None, message: str) -> None:
    bucket = FakeBucket(failure=failure)
    archive = GcsRawArchive(bucket)
    if failure is None:
        archive.write(RUN, "meta/123", WEEK, [PAGE])

    with pytest.raises(StorageError, match=message):
        archive.write(RUN, "meta/123", WEEK, [PAGE])


def test_a_staging_table_that_cannot_be_dropped_is_left_to_expire(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = FakeBigQuery()
    landing = _landing(fake)

    def refuse(table: str, not_found_ok: bool = False) -> None:
        raise google_errors.Forbidden("no permission to delete")

    fake.delete_table = refuse  # type: ignore[method-assign]
    account = make_account()

    assert landing.replace_window(RUN, account, WEEK, [make_day(account)]) == 1
    assert "stays until it expires" in caplog.text
