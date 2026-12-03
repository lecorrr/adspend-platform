"""The models dbt builds in the local DuckDB file, read back for the app."""

from pathlib import Path

import duckdb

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
# dbt's schema in the file it names analytics.duckdb. Constant names only: nothing from outside
# goes into this statement.
_PACING = (
    f"SELECT {', '.join(PACING_COLUMNS)} "  # noqa: S608
    "FROM analytics.analytics.client_pacing ORDER BY client_id"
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

    def close(self) -> None:
        self._db.close()
