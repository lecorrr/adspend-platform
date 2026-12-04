"""Stand-ins for the BigQuery and Cloud Storage clients that record every call.

They model the calls the adapters make, not BigQuery's SQL: the statements are checked for their
clauses here and run for real by the live checks.
"""

import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from google.api_core import exceptions as google_errors
from google.cloud import bigquery


@dataclass
class Statement:
    sql: str
    params: dict[str, object]


@dataclass
class FakeJob:
    rows: list[Mapping[str, object]] = field(default_factory=list)
    error: Exception | None = None

    def result(self) -> list[Mapping[str, object]]:
        if self.error is not None:
            raise self.error
        return self.rows


@dataclass
class FakeBigQuery:
    project: str = "adspend-demo"
    applied: set[str] = field(default_factory=set)
    totals: list[Mapping[str, object]] = field(default_factory=list)
    pacing: list[Mapping[str, object]] = field(default_factory=list)
    # client_billing_months, every month; reads filter it by the month parameter.
    billing_months: list[Mapping[str, object]] = field(default_factory=list)
    # What a read of a model answers, by the model's name, whatever its clauses.
    rows: dict[str, list[Mapping[str, object]]] = field(default_factory=dict)
    # A failure for the first statement or load whose text contains the key.
    failures: dict[str, Exception] = field(default_factory=dict)
    statements: list[Statement] = field(default_factory=list)
    # The settings each query ran with, in order.
    query_configs: list[bigquery.QueryJobConfig | None] = field(default_factory=list)
    loads: list[tuple[str, list[dict[str, Any]]]] = field(default_factory=list)
    created: dict[str, datetime | None] = field(default_factory=dict)
    deleted: list[str] = field(default_factory=list)
    # Datasets that exist, with their locations; `datasets` lists the ones created here.
    existing: dict[str, str] = field(default_factory=dict)
    datasets: list[tuple[str, str | None]] = field(default_factory=list)
    merges_at_once: int = 0
    most_merges_at_once: int = 0
    closed: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def get_dataset(
        self, dataset_ref: str, dataset_view: bigquery.enums.DatasetView | None = None
    ) -> bigquery.Dataset:
        # Reading the access list as well needs a right the daily job does not have.
        if dataset_view is not bigquery.enums.DatasetView.METADATA:
            raise google_errors.Forbidden(f"Access Denied: Dataset {dataset_ref}: getIamPolicy")
        error = self._failure(f"get_dataset {dataset_ref}")
        if error is not None:
            raise error
        if dataset_ref not in self.existing:
            raise google_errors.NotFound(f"Not found: Dataset {dataset_ref}")
        dataset = bigquery.Dataset(dataset_ref)
        dataset.location = self.existing[dataset_ref]
        return dataset

    def create_dataset(self, dataset: bigquery.Dataset, exists_ok: bool = False) -> None:
        dataset_id = f"{dataset.project}.{dataset.dataset_id}"
        self.datasets.append((dataset_id, dataset.location))
        self.existing[dataset_id] = dataset.location or "US"

    def create_table(self, table: bigquery.Table) -> None:
        table_id = f"{table.project}.{table.dataset_id}.{table.table_id}"
        if table_id in self.created:
            raise google_errors.Conflict(f"Already Exists: {table_id}")
        self.created[table_id] = table.expires

    def delete_table(self, table: str, not_found_ok: bool = False) -> None:
        self.deleted.append(table)

    def load_table_from_json(
        self,
        rows: Iterable[dict[str, Any]],
        destination: str,
        job_config: bigquery.LoadJobConfig,
        location: str | None = None,
    ) -> FakeJob:
        self.loads.append((destination, list(rows)))
        return FakeJob(error=self._failure(destination))

    def query(
        self,
        sql: str,
        job_config: bigquery.QueryJobConfig | None = None,
        location: str | None = None,
    ) -> FakeJob:
        params = {p.name: p.value for p in job_config.query_parameters} if job_config else {}
        self.statements.append(Statement(sql, params))
        self.query_configs.append(job_config)
        error = self._failure(sql)
        if "MERGE" in sql:
            self._merge()
        if "SELECT version" in sql:
            return FakeJob([{"version": version} for version in sorted(self.applied)], error)
        for model, rows in self.rows.items():
            if f".{model}`" in sql:
                return FakeJob(list(rows), error)
        if "row_count" in sql:
            return FakeJob(self.totals, error)
        if "client_pacing" in sql:
            return FakeJob(self.pacing, error)
        if "client_billing_months" in sql:
            return FakeJob(self._billing(sql, params), error)
        return FakeJob(error=error)

    def close(self) -> None:
        self.closed = True

    def _billing(self, sql: str, params: dict[str, object]) -> list[Mapping[str, object]]:
        if "max(through_day)" in sql:
            days = [row["through_day"] for row in self.billing_months]
            return [{"through_day": max(days) if days else None}]  # type: ignore[type-var]
        return [
            {key: row[key] for key in ("client_id", "platform", "spend_uah")}
            for row in self.billing_months
            if row["month"] == params["month"]
        ]

    def merges(self) -> list[Statement]:
        return [s for s in self.statements if s.sql.lstrip().startswith("MERGE")]

    def _merge(self) -> None:
        with self._lock:
            self.merges_at_once += 1
            self.most_merges_at_once = max(self.most_merges_at_once, self.merges_at_once)
        time.sleep(0.005)
        with self._lock:
            self.merges_at_once -= 1

    def _failure(self, text: str) -> Exception | None:
        for key, error in list(self.failures.items()):
            if key in text:
                del self.failures[key]
                return error
        return None


@dataclass
class FakeBlob:
    bucket: "FakeBucket"
    name: str

    def upload_from_string(
        self, data: bytes, content_type: str, if_generation_match: int | None = None
    ) -> None:
        if self.bucket.failure is not None:
            raise self.bucket.failure
        if if_generation_match == 0 and self.name in self.bucket.objects:
            raise google_errors.PreconditionFailed(f"{self.name} exists")
        self.bucket.objects[self.name] = (data, content_type)


@dataclass
class FakeBucket:
    name: str = "adspend-raw"
    objects: dict[str, tuple[bytes, str]] = field(default_factory=dict)
    failure: Exception | None = None

    def blob(self, name: str) -> FakeBlob:
        return FakeBlob(self, name)


@dataclass
class FakeStorage:
    buckets: dict[str, FakeBucket] = field(default_factory=dict)

    def bucket(self, name: str) -> FakeBucket:
        return self.buckets.setdefault(name, FakeBucket(name))
