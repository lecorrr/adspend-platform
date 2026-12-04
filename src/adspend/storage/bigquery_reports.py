"""The models dbt builds in BigQuery, read back for the app and for billing."""

import re
from datetime import date

from google.api_core import exceptions as google_errors
from google.cloud import bigquery

from adspend.core.billing import MonthSpend, month_spend_from_warehouse
from adspend.core.errors import ConfigError, StorageError
from adspend.core.pacing import PacingRow, pacing_row_from_warehouse

# Names are written into SQL, so they are checked against what BigQuery allows; no backticks.
_PROJECT = re.compile(r"[a-z][a-z0-9.:-]{4,62}[a-z0-9]")
_DATASET = re.compile(r"[A-Za-z0-9_]{1,1024}")
_PACING = """
SELECT
    client_id, month, through_day, days_elapsed, days_in_month, budget_uah, spend_to_date_uah,
    expected_to_date_uah, pacing, projected_spend_uah, status
FROM `{table}`
ORDER BY client_id
"""
_THROUGH = "SELECT max(through_day) AS through_day FROM `{table}`"
_MONTH = """
SELECT client_id, platform, spend_uah
FROM `{table}`
WHERE month = @month
ORDER BY client_id, platform
"""


class BigQueryReports:
    def __init__(self, client: bigquery.Client, dataset: str, location: str) -> None:
        if not _PROJECT.fullmatch(client.project) or not _DATASET.fullmatch(dataset):
            raise ConfigError(f"not a BigQuery project and dataset: {client.project}.{dataset}")
        self._client = client
        self._table = f"{client.project}.{dataset}.client_pacing"
        self._billing = f"{client.project}.{dataset}.client_billing_months"
        self._location = location

    def pacing(self) -> tuple[PacingRow, ...]:
        try:
            rows = self._client.query(
                _PACING.format(table=self._table), location=self._location
            ).result()
        except google_errors.GoogleAPIError as e:
            raise StorageError(f"BigQuery: reading {self._table} failed: {e}") from e
        return tuple(pacing_row_from_warehouse(dict(row.items()), self._table) for row in rows)

    def billing_month(self, month: date) -> MonthSpend:
        month_parameter = bigquery.QueryJobConfig(
            query_parameters=[bigquery.ScalarQueryParameter("month", "DATE", month)]
        )
        try:
            (latest,) = self._client.query(
                _THROUGH.format(table=self._billing), location=self._location
            ).result()
            rows = self._client.query(
                _MONTH.format(table=self._billing),
                job_config=month_parameter,
                location=self._location,
            ).result()
        except google_errors.GoogleAPIError as e:
            raise StorageError(f"BigQuery: reading {self._billing} failed: {e}") from e
        return month_spend_from_warehouse(
            month, latest["through_day"], (dict(row.items()) for row in rows), self._billing
        )

    def close(self) -> None:
        self._client.close()
