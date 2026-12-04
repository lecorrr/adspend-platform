"""The assistant's reads from the models dbt builds in BigQuery.

Only the analytics dataset is read: the models are tables, so a reader needs no access to the
landing dataset the staging views stand on. Each read bills at most MAX_BYTES_BILLED, so a
question cannot run up the bill whatever the model asks for.
"""

import re
from datetime import date
from typing import TypeVar

from google.api_core import exceptions as google_errors
from google.cloud import bigquery

from adspend.core.errors import ConfigError, StorageError
from adspend.core.pacing import PacingRow, pacing_row_from_warehouse
from adspend.core.platforms import Platform
from adspend.core.warehouse import (
    BudgetRow,
    CampaignOrder,
    CampaignRow,
    ClientInfo,
    DayRow,
    MonthRow,
    WarehouseRow,
)
from adspend.storage import warehouse_sql as sql
from adspend.storage.warehouse_sql import Dialect, Statement

# The models are small; BigQuery bills at least 10 MB for each table a query reads.
MAX_BYTES_BILLED = 100 * 1024 * 1024
# Names are written into SQL, so they are checked against what BigQuery allows; no backticks.
_PROJECT = re.compile(r"[a-z][a-z0-9.:-]{4,62}[a-z0-9]")
_DATASET = re.compile(r"[A-Za-z0-9_]{1,1024}")
R = TypeVar("R", bound=WarehouseRow)

type Record = dict[str, object]


class BigQueryWarehouse:
    def __init__(self, client: bigquery.Client, dataset: str, location: str) -> None:
        if not _PROJECT.fullmatch(client.project) or not _DATASET.fullmatch(dataset):
            raise ConfigError(f"not a BigQuery project and dataset: {client.project}.{dataset}")
        self._client = client
        self._dataset = f"{client.project}.{dataset}"
        self._location = location
        self._dialect = Dialect(
            table=lambda name: f"`{self._dataset}.{name}`", param=lambda name: f"@{name}"
        )

    def through_day(self) -> date | None:
        records = self._read(sql.through_day(self._dialect), "warehouse_as_of")
        value = records[0]["through_day"] if records else None
        return value if isinstance(value, date) else None

    def clients(self) -> tuple[ClientInfo, ...]:
        return self._rows(ClientInfo, sql.clients(self._dialect), "dim_clients")

    def months(
        self, client_id: str | None, first: date, last: date, by_platform: bool
    ) -> tuple[MonthRow, ...]:
        model = "client_platform_months" if by_platform else "client_months"
        statement = sql.months(self._dialect, client_id, first, last, by_platform)
        return self._rows(MonthRow, statement, model)

    def budgets(self, client_id: str | None, first: date, last: date) -> tuple[BudgetRow, ...]:
        statement = sql.budgets(self._dialect, client_id, first, last)
        return self._rows(BudgetRow, statement, "client_budgets")

    def days(
        self, client_id: str, first: date, last: date, platform: Platform | None
    ) -> tuple[DayRow, ...]:
        statement = sql.days(self._dialect, client_id, first, last, platform)
        return self._rows(DayRow, statement, "fct_campaign_days")

    def campaigns(
        self, client_id: str, first: date, last: date, order: CampaignOrder, limit: int
    ) -> tuple[CampaignRow, ...]:
        statement = sql.campaigns(self._dialect, client_id, first, last, order, limit)
        return self._rows(CampaignRow, statement, "fct_campaign_days")

    def pacing(self) -> tuple[PacingRow, ...]:
        records = self._read(sql.pacing(self._dialect), "client_pacing")
        source = f"{self._dataset}.client_pacing"
        return tuple(pacing_row_from_warehouse(record, source) for record in records)

    def close(self) -> None:
        self._client.close()

    def _rows(self, row: type[R], statement: Statement, model: str) -> tuple[R, ...]:
        source = f"{self._dataset}.{model}"
        return tuple(row.from_warehouse(r, source) for r in self._read(statement, model))

    def _read(self, statement: Statement, model: str) -> list[Record]:
        config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(param.name, param.kind, param.value)
                for param in statement.params
            ],
            maximum_bytes_billed=MAX_BYTES_BILLED,
        )
        try:
            rows = self._client.query(
                statement.sql, job_config=config, location=self._location
            ).result()
        except google_errors.GoogleAPIError as e:
            raise StorageError(f"BigQuery: reading {self._dataset}.{model} failed: {e}") from e
        return [dict(row.items()) for row in rows]
