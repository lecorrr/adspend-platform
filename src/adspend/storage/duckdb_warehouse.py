"""The assistant's reads from the local DuckDB models.

Each read opens the file read-only and closes it again. A server that kept it open would hold
DuckDB's lock and stop the next build from writing the models; opening a file takes a few
milliseconds.
"""

from datetime import date
from pathlib import Path
from typing import TypeVar

import duckdb

from adspend.core.errors import StorageError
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

# dbt's models, in the main schema of the file it names analytics.duckdb.
_DIALECT = Dialect(table=lambda name: f"analytics.main.{name}", param=lambda name: f"${name}")
R = TypeVar("R", bound=WarehouseRow)

type Record = dict[str, object]


class DuckDBWarehouse:
    def __init__(self, path: Path) -> None:
        if not path.is_file():
            raise StorageError(f"DuckDB: {path} does not exist; build the models first")
        self._path = path

    def through_day(self) -> date | None:
        records = self._read(sql.through_day(_DIALECT), "warehouse_as_of")
        value = records[0]["through_day"] if records else None
        return value if isinstance(value, date) else None

    def clients(self) -> tuple[ClientInfo, ...]:
        return self._rows(ClientInfo, sql.clients(_DIALECT), "dim_clients")

    def months(
        self, client_id: str | None, first: date, last: date, by_platform: bool
    ) -> tuple[MonthRow, ...]:
        model = "client_platform_months" if by_platform else "client_months"
        statement = sql.months(_DIALECT, client_id, first, last, by_platform)
        return self._rows(MonthRow, statement, model)

    def budgets(self, client_id: str | None, first: date, last: date) -> tuple[BudgetRow, ...]:
        statement = sql.budgets(_DIALECT, client_id, first, last)
        return self._rows(BudgetRow, statement, "client_budgets")

    def days(
        self, client_id: str, first: date, last: date, platform: Platform | None
    ) -> tuple[DayRow, ...]:
        statement = sql.days(_DIALECT, client_id, first, last, platform)
        return self._rows(DayRow, statement, "fct_campaign_days")

    def campaigns(
        self, client_id: str, first: date, last: date, order: CampaignOrder, limit: int
    ) -> tuple[CampaignRow, ...]:
        statement = sql.campaigns(_DIALECT, client_id, first, last, order, limit)
        return self._rows(CampaignRow, statement, "fct_campaign_days")

    def pacing(self) -> tuple[PacingRow, ...]:
        records = self._read(sql.pacing(_DIALECT), "client_pacing")
        source = f"client_pacing in {self._path}"
        return tuple(pacing_row_from_warehouse(record, source) for record in records)

    def close(self) -> None:
        """Nothing stays open between reads."""

    def _rows(self, row: type[R], statement: Statement, model: str) -> tuple[R, ...]:
        source = f"{model} in {self._path}"
        return tuple(row.from_warehouse(r, source) for r in self._read(statement, model))

    def values(self, query: str) -> tuple[object, ...]:
        """Every value of every row a query returns, with the models' names unqualified: the
        evals' expectations. The file is opened read-only, so a query can only read."""
        try:
            with duckdb.connect(str(self._path), read_only=True) as db:
                db.execute("SET search_path = 'analytics.main'")
                rows = db.execute(query).fetchall()
        except duckdb.Error as e:
            raise StorageError(f"DuckDB: {query!r} on {self._path} failed: {e}") from e
        return tuple(value for row in rows for value in row)

    def _read(self, statement: Statement, model: str) -> list[Record]:
        params = {param.name: param.value for param in statement.params}
        try:
            with duckdb.connect(str(self._path), read_only=True) as db:
                cursor = db.execute(statement.sql, params)
                names = [column[0] for column in cursor.description or ()]
                return [dict(zip(names, values, strict=True)) for values in cursor.fetchall()]
        except duckdb.Error as e:
            raise StorageError(f"DuckDB: reading {model} from {self._path} failed: {e}") from e
