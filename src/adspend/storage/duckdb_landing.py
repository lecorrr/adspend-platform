"""The landing tables in a local DuckDB file, for development and tests without Google Cloud.

The schema mirrors the BigQuery landing tables. Each account's window, and the budgets as a
whole, are replaced in one transaction, so a failed load leaves the previous rows in place.
"""

import json
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Self

import duckdb

from adspend.core.dates import DateWindow
from adspend.core.models import AdAccount, Budget, CampaignDay, Client, FxRate, LandedTotal, Run

_MIGRATIONS = (
    (
        "0001_landing_tables",
        """
        CREATE TABLE landing_campaign_day (
            platform VARCHAR NOT NULL,
            account_id VARCHAR NOT NULL,
            client_id VARCHAR NOT NULL,
            campaign_id VARCHAR NOT NULL,
            campaign_name VARCHAR NOT NULL,
            day DATE NOT NULL,
            currency VARCHAR NOT NULL CHECK (length(currency) = 3),
            impressions BIGINT NOT NULL CHECK (impressions >= 0),
            clicks BIGINT NOT NULL CHECK (clicks >= 0),
            spend_micros BIGINT NOT NULL CHECK (spend_micros >= 0),
            conversions DOUBLE NOT NULL CHECK (conversions >= 0),
            conversion_value_micros BIGINT NOT NULL CHECK (conversion_value_micros >= 0),
            extra JSON NOT NULL,
            run_id VARCHAR NOT NULL,
            loaded_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (platform, account_id, campaign_id, day)
        );
        CREATE TABLE landing_fx_rate (
            day DATE NOT NULL,
            currency VARCHAR NOT NULL CHECK (length(currency) = 3),
            uah_per_unit DECIMAL(18, 6) NOT NULL CHECK (uah_per_unit > 0),
            run_id VARCHAR NOT NULL,
            loaded_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (day, currency)
        );
        """,
    ),
    (
        "0002_budgets",
        """
        CREATE TABLE landing_budget (
            client_id VARCHAR NOT NULL,
            month DATE NOT NULL CHECK (day(month) = 1),
            budget_micros BIGINT NOT NULL CHECK (budget_micros >= 0),
            run_id VARCHAR NOT NULL,
            loaded_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (client_id, month)
        );
        """,
    ),
    (
        "0003_clients",
        """
        CREATE TABLE landing_client (
            client_id VARCHAR NOT NULL PRIMARY KEY,
            client_name VARCHAR NOT NULL,
            run_id VARCHAR NOT NULL,
            loaded_at TIMESTAMPTZ NOT NULL
        );
        """,
    ),
)
_INSERT_DAY = """
    INSERT INTO landing_campaign_day (
        platform, account_id, client_id, campaign_id, campaign_name, day, currency,
        impressions, clicks, spend_micros, conversions, conversion_value_micros, extra,
        run_id, loaded_at
    )
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
_INSERT_FX = """
    INSERT INTO landing_fx_rate (day, currency, uah_per_unit, run_id, loaded_at)
    VALUES (?, ?, ?, ?, ?)
"""
_INSERT_BUDGET = """
    INSERT INTO landing_budget (client_id, month, budget_micros, run_id, loaded_at)
    VALUES (?, ?, ?, ?, ?)
"""
_INSERT_CLIENT = """
    INSERT INTO landing_client (client_id, client_name, run_id, loaded_at) VALUES (?, ?, ?, ?)
"""


class DuckDBLanding:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = duckdb.connect(str(path))
        # One connection, used from worker threads: writes take turns.
        self._lock = threading.Lock()
        self._migrate()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._db.close()

    def replace_window(
        self, run: Run, account: AdAccount, window: DateWindow, rows: Sequence[CampaignDay]
    ) -> int:
        loaded_at = datetime.now(tz=UTC)
        values = [
            (
                row.platform.value,
                row.account_id,
                account.client_id,
                row.campaign_id,
                row.campaign_name,
                row.day,
                row.currency,
                row.impressions,
                row.clicks,
                row.spend_micros,
                row.conversions,
                row.conversion_value_micros,
                json.dumps(row.extra, default=str, ensure_ascii=False),
                run.id,
                loaded_at,
            )
            for row in rows
        ]
        with self._lock, self._transaction():
            self._db.execute(
                "DELETE FROM landing_campaign_day "
                "WHERE platform = ? AND account_id = ? AND day BETWEEN ? AND ?",
                [account.platform.value, account.account_id, window.start, window.end],
            )
            if values:
                self._db.executemany(_INSERT_DAY, values)
        return len(values)

    def replace_fx(self, run: Run, window: DateWindow, rates: Sequence[FxRate]) -> int:
        loaded_at = datetime.now(tz=UTC)
        values = [(r.day, r.currency, r.uah_per_unit, run.id, loaded_at) for r in rates]
        with self._lock, self._transaction():
            self._db.execute(
                "DELETE FROM landing_fx_rate WHERE day BETWEEN ? AND ?", [window.start, window.end]
            )
            if values:
                self._db.executemany(_INSERT_FX, values)
        return len(values)

    def replace_budgets(self, run: Run, budgets: Sequence[Budget]) -> int:
        loaded_at = datetime.now(tz=UTC)
        values = [(b.client_id, b.month, b.budget_micros, run.id, loaded_at) for b in budgets]
        with self._lock, self._transaction():
            self._db.execute("DELETE FROM landing_budget")
            if values:
                self._db.executemany(_INSERT_BUDGET, values)
        return len(values)

    def replace_clients(self, run: Run, clients: Sequence[Client]) -> int:
        loaded_at = datetime.now(tz=UTC)
        values = [(client.id, client.name, run.id, loaded_at) for client in clients]
        with self._lock, self._transaction():
            self._db.execute("DELETE FROM landing_client")
            if values:
                self._db.executemany(_INSERT_CLIENT, values)
        return len(values)

    def totals(self) -> list[LandedTotal]:
        """Rows, days and spend per account, for summaries and checks."""
        with self._lock:
            rows = self._db.execute(
                "SELECT platform, account_id, currency, count(*), min(day), max(day), "
                "sum(spend_micros) "
                "FROM landing_campaign_day "
                "GROUP BY platform, account_id, currency "
                "ORDER BY platform, account_id, currency"
            ).fetchall()
        return [
            LandedTotal(str(p), str(a), str(c), int(n), first, last, int(spend))
            for p, a, c, n, first, last, spend in rows
        ]

    def _migrate(self) -> None:
        with self._lock:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version VARCHAR PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL)"
            )
            done = self._db.execute("SELECT version FROM schema_migrations").fetchall()
            applied = {version for (version,) in done}
            for version, sql in _MIGRATIONS:
                if version in applied:
                    continue
                with self._transaction():
                    self._db.execute(sql)
                    self._db.execute(
                        "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                        [version, datetime.now(tz=UTC)],
                    )

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        self._db.execute("BEGIN TRANSACTION")
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")
