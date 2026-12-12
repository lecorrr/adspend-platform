"""The models dbt builds in the local DuckDB file, read back for the app and for billing."""

from datetime import date
from pathlib import Path

import duckdb

from adspend.core.billing import MonthSpend, month_spend_from_warehouse
from adspend.core.errors import StorageError
from adspend.core.pacing import PacingRow, pacing_row_from_warehouse

PACING_COLUMNS = (
    "client_id",
    "month",
    "through_day",
    "days_elapsed",
    "days_in_month",
    "budget_uah",
    "spend_to_date_uah",
    "expected_to_date_uah",
    "pacing",
    "projected_spend_uah",
    "status",
)
# dbt's models, in the main schema of the file it names analytics.duckdb. Constant names only:
# nothing from outside goes into this statement.
_PACING = (
    f"SELECT {', '.join(PACING_COLUMNS)} "  # noqa: S608
    "FROM analytics.main.client_pacing ORDER BY client_id"
)
_BILLING = "analytics.main.client_billing_months"
_THROUGH = f"SELECT max(through_day) FROM {_BILLING}"  # noqa: S608
_MONTH = (
    f"SELECT client_id, platform, spend_uah FROM {_BILLING} "  # noqa: S608
    "WHERE month = ? ORDER BY client_id, platform"
)


class DuckDBReports:
    def __init__(self, path: Path) -> None:
        if not path.is_file():
            raise StorageError(f"DuckDB: {path} does not exist; build the models first")
        self._path = path
        self._db = duckdb.connect(str(path), read_only=True)

    def pacing(self) -> tuple[PacingRow, ...]:
        try:
            records = self._db.execute(_PACING).fetchall()
        except duckdb.Error as e:
            raise StorageError(
                f"DuckDB: reading client_pacing from {self._path} failed: {e}"
            ) from e
        source = f"client_pacing in {self._path}"
        return tuple(
            pacing_row_from_warehouse(dict(zip(PACING_COLUMNS, record, strict=True)), source)
            for record in records
        )

    def billing_month(self, month: date) -> MonthSpend:
        try:
            (through_day,) = self._db.execute(_THROUGH).fetchone() or (None,)
            records = self._db.execute(_MONTH, [month]).fetchall()
        except duckdb.Error as e:
            raise StorageError(
                f"DuckDB: reading client_billing_months from {self._path} failed: {e}"
            ) from e
        return month_spend_from_warehouse(
            month,
            through_day,
            (dict(zip(("client_id", "platform", "spend_uah"), r, strict=True)) for r in records),
            f"client_billing_months in {self._path}",
        )

    def close(self) -> None:
        self._db.close()
