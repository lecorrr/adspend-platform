"""The landing tables in BigQuery, in the same shape as the local DuckDB ones.

Rows go in through load jobs, which are free, never through streaming inserts, which the free
tier does not cover. Each window is replaced by one MERGE statement from a staging table, so the
replacement is atomic. The MERGE statements of one process run one at a time: BigQuery cancels a
statement that changes a table another statement is changing, even in other partitions.
"""

import json
import logging
import re
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from google.api_core import exceptions as google_errors
from google.cloud import bigquery
from google.cloud.bigquery.table import RowIterator

from adspend.core.dates import DateWindow
from adspend.core.errors import ConfigError, StorageError
from adspend.core.models import AdAccount, Budget, CampaignDay, Client, FxRate, LandedTotal, Run

log = logging.getLogger(__name__)

# Names are written into SQL, so they are checked against what BigQuery allows; no backticks.
_PROJECT = re.compile(r"[a-z][a-z0-9.:-]{4,62}[a-z0-9]")
_DATASET = re.compile(r"[A-Za-z0-9_]{1,1024}")
# A staging table removes itself after this long if deleting it fails.
_STAGING_LIFETIME = timedelta(hours=6)

_MIGRATIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "0001_landing_tables",
        (
            """
            CREATE TABLE IF NOT EXISTS `{dataset}.landing_campaign_day` (
                platform STRING NOT NULL,
                account_id STRING NOT NULL,
                client_id STRING NOT NULL,
                campaign_id STRING NOT NULL,
                campaign_name STRING NOT NULL,
                day DATE NOT NULL,
                currency STRING NOT NULL,
                impressions INT64 NOT NULL,
                clicks INT64 NOT NULL,
                spend_micros INT64 NOT NULL,
                conversions FLOAT64 NOT NULL,
                conversion_value_micros INT64 NOT NULL,
                extra JSON,
                run_id STRING NOT NULL,
                loaded_at TIMESTAMP NOT NULL,
                PRIMARY KEY (platform, account_id, campaign_id, day) NOT ENFORCED
            )
            PARTITION BY day
            CLUSTER BY platform, account_id
            """,
            """
            CREATE TABLE IF NOT EXISTS `{dataset}.landing_fx_rate` (
                day DATE NOT NULL,
                currency STRING NOT NULL,
                uah_per_unit NUMERIC NOT NULL,
                run_id STRING NOT NULL,
                loaded_at TIMESTAMP NOT NULL,
                PRIMARY KEY (day, currency) NOT ENFORCED
            )
            CLUSTER BY currency
            """,
        ),
    ),
    (
        "0002_budgets",
        (
            """
            CREATE TABLE IF NOT EXISTS `{dataset}.landing_budget` (
                client_id STRING NOT NULL,
                month DATE NOT NULL,
                budget_micros INT64 NOT NULL,
                run_id STRING NOT NULL,
                loaded_at TIMESTAMP NOT NULL,
                PRIMARY KEY (client_id, month) NOT ENFORCED
            )
            """,
        ),
    ),
    (
        "0003_clients",
        (
            """
            CREATE TABLE IF NOT EXISTS `{dataset}.landing_client` (
                client_id STRING NOT NULL,
                client_name STRING NOT NULL,
                run_id STRING NOT NULL,
                loaded_at TIMESTAMP NOT NULL,
                PRIMARY KEY (client_id) NOT ENFORCED
            )
            """,
        ),
    ),
)

# ON FALSE matches nothing: every staged row is inserted and every target row in the account's
# window is deleted, in one statement.
_REPLACE_DAYS = """
MERGE `{target}` AS target
USING `{staging}` AS source
ON FALSE
WHEN NOT MATCHED BY SOURCE
    AND target.platform = @platform
    AND target.account_id = @account_id
    AND target.day BETWEEN @first_day AND @last_day
    THEN DELETE
WHEN NOT MATCHED BY TARGET THEN
    INSERT (
        platform, account_id, client_id, campaign_id, campaign_name, day, currency,
        impressions, clicks, spend_micros, conversions, conversion_value_micros, extra,
        run_id, loaded_at
    )
    VALUES (
        source.platform, source.account_id, source.client_id, source.campaign_id,
        source.campaign_name, source.day, source.currency, source.impressions, source.clicks,
        source.spend_micros, source.conversions, source.conversion_value_micros,
        PARSE_JSON(source.extra), source.run_id, source.loaded_at
    )
"""

_REPLACE_FX = """
MERGE `{target}` AS target
USING `{staging}` AS source
ON FALSE
WHEN NOT MATCHED BY SOURCE AND target.day BETWEEN @first_day AND @last_day THEN DELETE
WHEN NOT MATCHED BY TARGET THEN
    INSERT (day, currency, uah_per_unit, run_id, loaded_at)
    VALUES (
        source.day, source.currency, CAST(source.uah_per_unit AS NUMERIC), source.run_id,
        source.loaded_at
    )
"""

# The budgets are small and always replaced as a whole: every target row goes.
_REPLACE_BUDGETS = """
MERGE `{target}` AS target
USING `{staging}` AS source
ON FALSE
WHEN NOT MATCHED BY SOURCE THEN DELETE
WHEN NOT MATCHED BY TARGET THEN
    INSERT (client_id, month, budget_micros, run_id, loaded_at)
    VALUES (source.client_id, source.month, source.budget_micros, source.run_id, source.loaded_at)
"""

# So are the clients' names.
_REPLACE_CLIENTS = """
MERGE `{target}` AS target
USING `{staging}` AS source
ON FALSE
WHEN NOT MATCHED BY SOURCE THEN DELETE
WHEN NOT MATCHED BY TARGET THEN
    INSERT (client_id, client_name, run_id, loaded_at)
    VALUES (source.client_id, source.client_name, source.run_id, source.loaded_at)
"""

_CREATE_MIGRATIONS = """
CREATE TABLE IF NOT EXISTS `{table}` (version STRING NOT NULL, applied_at TIMESTAMP NOT NULL)
"""
_APPLIED_MIGRATIONS = "SELECT version FROM `{table}`"
_RECORD_MIGRATION = """
INSERT INTO `{table}` (version, applied_at) VALUES (@version, CURRENT_TIMESTAMP())
"""

_TOTALS = """
SELECT
    platform, account_id, currency, COUNT(*) AS row_count, MIN(day) AS first_day,
    MAX(day) AS last_day, SUM(spend_micros) AS spend_micros
FROM `{table}`
GROUP BY platform, account_id, currency
ORDER BY platform, account_id, currency
"""

# Staged as text where BigQuery would otherwise read JSON numbers or objects loosely: the MERGE
# parses the JSON and casts the rate to NUMERIC exactly.
_DAY_STAGING = (
    bigquery.SchemaField("platform", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("account_id", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("client_id", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("campaign_id", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("campaign_name", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("day", "DATE", mode="REQUIRED"),
    bigquery.SchemaField("currency", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("impressions", "INT64", mode="REQUIRED"),
    bigquery.SchemaField("clicks", "INT64", mode="REQUIRED"),
    bigquery.SchemaField("spend_micros", "INT64", mode="REQUIRED"),
    bigquery.SchemaField("conversions", "FLOAT64", mode="REQUIRED"),
    bigquery.SchemaField("conversion_value_micros", "INT64", mode="REQUIRED"),
    bigquery.SchemaField("extra", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("run_id", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("loaded_at", "TIMESTAMP", mode="REQUIRED"),
)
_FX_STAGING = (
    bigquery.SchemaField("day", "DATE", mode="REQUIRED"),
    bigquery.SchemaField("currency", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("uah_per_unit", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("run_id", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("loaded_at", "TIMESTAMP", mode="REQUIRED"),
)

_BUDGET_STAGING = (
    bigquery.SchemaField("client_id", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("month", "DATE", mode="REQUIRED"),
    bigquery.SchemaField("budget_micros", "INT64", mode="REQUIRED"),
    bigquery.SchemaField("run_id", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("loaded_at", "TIMESTAMP", mode="REQUIRED"),
)
_CLIENT_STAGING = (
    bigquery.SchemaField("client_id", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("client_name", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("run_id", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("loaded_at", "TIMESTAMP", mode="REQUIRED"),
)

type Record = dict[str, object]


def _utc_now() -> datetime:
    return datetime.now(tz=UTC)


class BigQueryLanding:
    def __init__(
        self,
        client: bigquery.Client,
        dataset: str,
        location: str,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        if not _PROJECT.fullmatch(client.project) or not _DATASET.fullmatch(dataset):
            raise ConfigError(f"not a BigQuery project and dataset: {client.project}.{dataset}")
        self._client = client
        self._dataset = f"{client.project}.{dataset}"
        self._location = location
        self._now = now
        self._merge_lock = threading.Lock()
        self._ensure_dataset()
        self._migrate()

    def replace_window(
        self, run: Run, account: AdAccount, window: DateWindow, rows: Sequence[CampaignDay]
    ) -> int:
        loaded_at = self._now().isoformat()
        records = [_day_record(run, account, row, loaded_at) for row in rows]
        params = [
            bigquery.ScalarQueryParameter("platform", "STRING", account.platform.value),
            bigquery.ScalarQueryParameter("account_id", "STRING", account.account_id),
            *_window_parameters(window),
        ]
        suffix = f"{account.platform.value}_{account.account_id}"
        with self._staging(_staging_name(run, suffix), _DAY_STAGING, records) as staging:
            sql = _REPLACE_DAYS.format(
                target=f"{self._dataset}.landing_campaign_day", staging=staging
            )
            with self._merge_lock:
                self._query(f"replacing {account} {window}", sql, params)
        return len(records)

    def replace_fx(self, run: Run, window: DateWindow, rates: Sequence[FxRate]) -> int:
        loaded_at = self._now().isoformat()
        records: list[Record] = [
            {
                "day": rate.day.isoformat(),
                "currency": rate.currency,
                "uah_per_unit": str(rate.uah_per_unit),
                "run_id": run.id,
                "loaded_at": loaded_at,
            }
            for rate in rates
        ]
        with self._staging(_staging_name(run, "fx"), _FX_STAGING, records) as staging:
            sql = _REPLACE_FX.format(target=f"{self._dataset}.landing_fx_rate", staging=staging)
            with self._merge_lock:
                self._query(
                    f"replacing the exchange rates {window}", sql, _window_parameters(window)
                )
        return len(records)

    def replace_budgets(self, run: Run, budgets: Sequence[Budget]) -> int:
        loaded_at = self._now().isoformat()
        records: list[Record] = [
            {
                "client_id": budget.client_id,
                "month": budget.month.isoformat(),
                "budget_micros": budget.budget_micros,
                "run_id": run.id,
                "loaded_at": loaded_at,
            }
            for budget in budgets
        ]
        with self._staging(_staging_name(run, "budgets"), _BUDGET_STAGING, records) as staging:
            sql = _REPLACE_BUDGETS.format(target=f"{self._dataset}.landing_budget", staging=staging)
            with self._merge_lock:
                self._query("replacing the budgets", sql)
        return len(records)

    def replace_clients(self, run: Run, clients: Sequence[Client]) -> int:
        loaded_at = self._now().isoformat()
        records: list[Record] = [
            {
                "client_id": client.id,
                "client_name": client.name,
                "run_id": run.id,
                "loaded_at": loaded_at,
            }
            for client in clients
        ]
        with self._staging(_staging_name(run, "clients"), _CLIENT_STAGING, records) as staging:
            sql = _REPLACE_CLIENTS.format(target=f"{self._dataset}.landing_client", staging=staging)
            with self._merge_lock:
                self._query("replacing the clients", sql)
        return len(records)

    def totals(self) -> list[LandedTotal]:
        rows = self._query(
            "reading the totals", _TOTALS.format(table=f"{self._dataset}.landing_campaign_day")
        )
        return [
            LandedTotal(
                platform=str(row["platform"]),
                account_id=str(row["account_id"]),
                currency=str(row["currency"]),
                rows=int(row["row_count"]),
                first_day=row["first_day"],
                last_day=row["last_day"],
                spend_micros=int(row["spend_micros"]),
            )
            for row in rows
        ]

    def close(self) -> None:
        self._client.close()

    def _ensure_dataset(self) -> None:
        """Use the dataset when it exists and create it only when it does not.

        The Cloud Run job may write to the datasets Terraform made, but not create datasets in
        the project, so it must not ask to create one that is already there.
        """
        try:
            # The location is all that is needed; reading the access list needs another right.
            existing = self._client.get_dataset(
                self._dataset, dataset_view=bigquery.enums.DatasetView.METADATA
            )
        except google_errors.NotFound:
            created = bigquery.Dataset(self._dataset)
            created.location = self._location
            self._call(
                "creating the dataset", lambda: self._client.create_dataset(created, exists_ok=True)
            )
            return
        except google_errors.GoogleAPIError as e:
            raise StorageError(f"BigQuery: reading the dataset {self._dataset} failed: {e}") from e
        if (existing.location or "").casefold() != self._location.casefold():
            raise ConfigError(
                f"the dataset {self._dataset} is in {existing.location}, "
                f"but ADSPEND_BIGQUERY__LOCATION is {self._location}"
            )

    def _migrate(self) -> None:
        table = f"{self._dataset}.schema_migrations"
        self._query("creating schema_migrations", _CREATE_MIGRATIONS.format(table=table))
        rows = self._query("reading schema_migrations", _APPLIED_MIGRATIONS.format(table=table))
        applied = {str(row["version"]) for row in rows}
        for version, statements in _MIGRATIONS:
            if version in applied:
                continue
            for statement in statements:
                self._query(f"migration {version}", statement.format(dataset=self._dataset))
            self._query(
                f"recording migration {version}",
                _RECORD_MIGRATION.format(table=table),
                [bigquery.ScalarQueryParameter("version", "STRING", version)],
            )
            log.info("BigQuery: applied migration %s to %s", version, self._dataset)

    @contextmanager
    def _staging(
        self, name: str, schema: Sequence[bigquery.SchemaField], records: list[Record]
    ) -> Iterator[str]:
        table_id = f"{self._dataset}.{name}"
        table = bigquery.Table(table_id, schema=list(schema))
        table.expires = self._now() + _STAGING_LIFETIME
        self._call("creating a staging table", lambda: self._client.create_table(table))
        try:
            if records:
                config = bigquery.LoadJobConfig(
                    schema=list(schema),
                    source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
                    write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
                )
                self._call(
                    f"loading {len(records)} rows into {name}",
                    lambda: self._client.load_table_from_json(
                        records, table_id, job_config=config, location=self._location
                    ).result(),
                )
            yield table_id
        finally:
            try:
                self._client.delete_table(table_id, not_found_ok=True)
            except google_errors.GoogleAPIError as e:
                log.warning("BigQuery: %s stays until it expires: %s", table_id, e)

    def _query(
        self, what: str, sql: str, params: Sequence[bigquery.ScalarQueryParameter] = ()
    ) -> RowIterator:
        config = bigquery.QueryJobConfig(query_parameters=list(params))
        return self._call(
            what,
            lambda: self._client.query(sql, job_config=config, location=self._location).result(),
        )

    def _call[T](self, what: str, call: Callable[[], T]) -> T:
        try:
            return call()
        except google_errors.GoogleAPIError as e:
            raise StorageError(f"BigQuery: {what} failed: {e}") from e


def _window_parameters(window: DateWindow) -> list[bigquery.ScalarQueryParameter]:
    return [
        bigquery.ScalarQueryParameter("first_day", "DATE", window.start),
        bigquery.ScalarQueryParameter("last_day", "DATE", window.end),
    ]


def _staging_name(run: Run, suffix: str) -> str:
    return f"_stage_{run.id}_{suffix}".replace("-", "_")


def _day_record(run: Run, account: AdAccount, row: CampaignDay, loaded_at: str) -> Record:
    return {
        "platform": row.platform.value,
        "account_id": row.account_id,
        "client_id": account.client_id,
        "campaign_id": row.campaign_id,
        "campaign_name": row.campaign_name,
        "day": row.day.isoformat(),
        "currency": row.currency,
        "impressions": row.impressions,
        "clicks": row.clicks,
        "spend_micros": row.spend_micros,
        "conversions": row.conversions,
        "conversion_value_micros": row.conversion_value_micros,
        "extra": json.dumps(row.extra, default=str, ensure_ascii=False),
        "run_id": run.id,
        "loaded_at": loaded_at,
    }
