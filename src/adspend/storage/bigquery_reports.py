"""The models dbt builds in BigQuery, read back for the app."""

import re

from google.api_core import exceptions as google_errors
from google.cloud import bigquery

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


class BigQueryReports:
    def __init__(self, client: bigquery.Client, dataset: str, location: str) -> None:
        if not _PROJECT.fullmatch(client.project) or not _DATASET.fullmatch(dataset):
            raise ConfigError(f"not a BigQuery project and dataset: {client.project}.{dataset}")
        self._client = client
        self._table = f"{client.project}.{dataset}.client_pacing"
        self._location = location

    def pacing(self) -> tuple[PacingRow, ...]:
        try:
            rows = self._client.query(
                _PACING.format(table=self._table), location=self._location
            ).result()
        except google_errors.GoogleAPIError as e:
            raise StorageError(f"BigQuery: reading {self._table} failed: {e}") from e
        return tuple(pacing_row_from_warehouse(dict(row.items()), self._table) for row in rows)

    def close(self) -> None:
        self._client.close()
