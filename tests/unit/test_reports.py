from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import duckdb
import pytest
from google.api_core import exceptions as google_errors
from google.cloud import bigquery

from adspend.core.errors import ConfigError, DataError, StorageError
from adspend.core.pacing import PacingStatus, pacing_row_from_warehouse
from adspend.storage.bigquery_reports import BigQueryReports
from adspend.storage.duckdb_reports import DuckDBReports
from tests.google_fakes import FakeBigQuery

# client_pacing as dbt builds it on DuckDB, where the divisions come out as doubles.
_DUCKDB_PACING = """
CREATE SCHEMA analytics;
CREATE TABLE analytics.analytics.client_pacing AS
SELECT * FROM (VALUES
    ('kvitka', DATE '2026-12-01', DATE '2026-12-02', 2::BIGINT, 31::BIGINT,
     650000.000000::DECIMAL(38, 6), 48043.05::DECIMAL(38, 2), 41935.48::DOUBLE, 1.146::DOUBLE,
     744667.28::DOUBLE, 'over'),
    ('newcomer', DATE '2026-12-01', DATE '2026-12-02', 2::BIGINT, 31::BIGINT,
     NULL, 700.00::DECIMAL(38, 2), NULL, NULL, 10850.00::DOUBLE, 'no_budget')
) AS t(client_id, month, through_day, days_elapsed, days_in_month, budget_uah,
       spend_to_date_uah, expected_to_date_uah, pacing, projected_spend_uah, status)
"""


def _bigquery_row(**changes: Any) -> dict[str, object]:
    row: dict[str, object] = {
        "client_id": "kvitka",
        "month": date(2026, 12, 1),
        "through_day": date(2026, 12, 2),
        "days_elapsed": 2,
        "days_in_month": 31,
        "budget_uah": Decimal("650000"),
        "spend_to_date_uah": Decimal("48043.05"),
        "expected_to_date_uah": Decimal("41935.48"),
        "pacing": Decimal("1.146"),
        "projected_spend_uah": Decimal("744667.28"),
        "status": "over",
    }
    return {**row, **changes}


def test_pacing_is_read_from_the_duckdb_models_with_exact_amounts(tmp_path: Path) -> None:
    path = tmp_path / "analytics.duckdb"
    with duckdb.connect(str(path)) as db:
        db.execute(_DUCKDB_PACING)

    reports = DuckDBReports(path)
    kvitka, newcomer = reports.pacing()
    reports.close()

    assert kvitka.budget_uah == Decimal("650000.00")
    assert str(kvitka.expected_to_date_uah) == "41935.48"
    assert str(kvitka.pacing) == "1.146"
    assert kvitka.status is PacingStatus.OVER
    assert (newcomer.budget_uah, newcomer.pacing, newcomer.status) == (
        None,
        None,
        PacingStatus.NO_BUDGET,
    )


def test_without_the_models_the_duckdb_file_is_missing(tmp_path: Path) -> None:
    with pytest.raises(StorageError, match="does not exist; build the models first"):
        DuckDBReports(tmp_path / "analytics.duckdb")


def test_without_the_pacing_model_the_read_fails_as_storage(tmp_path: Path) -> None:
    path = tmp_path / "analytics.duckdb"
    duckdb.connect(str(path)).close()

    reports = DuckDBReports(path)
    with pytest.raises(StorageError, match=r"reading client_pacing from .* failed"):
        reports.pacing()
    reports.close()


def test_pacing_is_read_from_bigquery() -> None:
    fake = FakeBigQuery(pacing=[_bigquery_row()])

    (row,) = BigQueryReports(cast(bigquery.Client, fake), "adspend_analytics", "US").pacing()

    assert row.spend_to_date_uah == Decimal("48043.05")
    (statement,) = fake.statements
    assert "FROM `adspend-demo.adspend_analytics.client_pacing`" in statement.sql


def test_a_failed_bigquery_read_is_a_storage_error() -> None:
    fake = FakeBigQuery(failures={"client_pacing": google_errors.NotFound("no table")})

    with pytest.raises(StorageError, match=r"reading adspend-demo\.adspend_analytics\.client_pac"):
        BigQueryReports(cast(bigquery.Client, fake), "adspend_analytics", "US").pacing()


def test_a_dataset_name_that_is_not_a_bigquery_name_is_refused() -> None:
    with pytest.raises(ConfigError, match="not a BigQuery project and dataset"):
        BigQueryReports(cast(bigquery.Client, FakeBigQuery()), "x`; DROP", "US")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"days_elapsed": 3}, "the row for 'kvitka': row: Value error, days_elapsed is 3"),
        ({"spend_to_date_uah": Decimal("-1")}, "spend_to_date_uah: Input should be greater"),
        ({"status": "unknown"}, "status: Input should be"),
    ],
)
def test_a_row_that_breaks_the_rules_is_a_data_error(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(DataError, match=message):
        pacing_row_from_warehouse(_bigquery_row(**changes), "client_pacing")


def test_whole_numbers_become_amounts_in_kopecks() -> None:
    row = pacing_row_from_warehouse(_bigquery_row(budget_uah=650000), "client_pacing")

    assert str(row.budget_uah) == "650000.00"
