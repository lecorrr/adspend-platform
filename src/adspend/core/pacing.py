"""Budget pacing as dbt's `client_pacing` model reports it, and the JSON that carries it from the
daily job to the app.

The job reads the rows from the warehouse and sends them; the app parses them with the same
model before it stores them, so both ends hold the same rules. No I/O here.
"""

import calendar
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from adspend.core.accounts import check_client_id
from adspend.core.errors import ConfigError, DataError
from adspend.core.models import JsonValue
from adspend.core.validation import describe


class PacingStatus(StrEnum):
    UNDER = "under"
    ON_TRACK = "on_track"
    OVER = "over"
    NO_BUDGET = "no_budget"


@dataclass(frozen=True, slots=True)
class PacingRow:
    """One client's month so far: spend through `through_day` against the budget's share."""

    client_id: str
    month: date
    through_day: date
    days_elapsed: int
    days_in_month: int
    budget_uah: Decimal | None
    spend_to_date_uah: Decimal
    expected_to_date_uah: Decimal | None
    pacing: Decimal | None
    projected_spend_uah: Decimal
    status: PacingStatus


# Hryvnias and kopecks, as the model rounds them; pacing is a ratio to three places.
type Amount = Annotated[Decimal, Field(ge=0, max_digits=20, decimal_places=2)]
type Ratio = Annotated[Decimal, Field(ge=0, max_digits=20, decimal_places=3)]


class PacingRowIn(BaseModel):
    """A pacing row as JSON; it must describe a consistent month, not just well-typed fields."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    client_id: str
    month: date
    through_day: date
    days_elapsed: int = Field(ge=1, le=31)
    days_in_month: int = Field(ge=28, le=31)
    budget_uah: Amount | None
    spend_to_date_uah: Amount
    expected_to_date_uah: Amount | None
    pacing: Ratio | None
    projected_spend_uah: Amount
    status: PacingStatus

    @field_validator("client_id")
    @classmethod
    def _client_id(cls, value: str) -> str:
        return check_client_id(value)

    @model_validator(mode="after")
    def _consistent(self) -> "PacingRowIn":
        if self.month.day != 1:
            raise ValueError(f"a month is given by its first day, not {self.month}")
        if (self.through_day.year, self.through_day.month) != (self.month.year, self.month.month):
            raise ValueError(f"through_day {self.through_day} is not in the month {self.month}")
        if self.days_elapsed != self.through_day.day:
            raise ValueError(f"days_elapsed is {self.days_elapsed}, not {self.through_day.day}")
        days = calendar.monthrange(self.month.year, self.month.month)[1]
        if self.days_in_month != days:
            raise ValueError(f"{self.month:%B %Y} has {days} days, not {self.days_in_month}")
        if (self.budget_uah is None) != (self.status is PacingStatus.NO_BUDGET):
            raise ValueError("the status is no_budget exactly when there is no budget")
        return self

    def row(self) -> PacingRow:
        return PacingRow(**self.model_dump())


class _PacingDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rows: tuple[PacingRowIn, ...]


def parse_pacing_document(data: object, through_day: date, source: str) -> tuple[PacingRow, ...]:
    """The rows of one day's pacing, each client once and every row through that day."""
    try:
        document = _PacingDocument.model_validate(data)
    except ValidationError as e:
        raise ConfigError(f"{source}: {describe(e, 'document')}") from e
    others = sorted({str(r.through_day) for r in document.rows if r.through_day != through_day})
    if others:
        raise ConfigError(f"{source}: rows through {', '.join(others)}, not {through_day}")
    counts = Counter(row.client_id for row in document.rows)
    repeated = sorted(client for client, n in counts.items() if n > 1)
    if repeated:
        raise ConfigError(f"{source}: more than one row for {', '.join(repeated)}")
    return tuple(row.row() for row in document.rows)


_CENTS = Decimal("0.01")
_THOUSANDTHS = Decimal("0.001")


def pacing_row_from_warehouse(record: Mapping[str, object], source: str) -> PacingRow:
    """A row of `client_pacing` as a warehouse returns it, checked by the same rules as the app's.

    The model rounds every amount to kopecks and the ratio to three places, but the engines keep
    their own scales: DuckDB divides decimals into doubles, BigQuery returns NUMERIC. A double
    rounded that way prints as the decimal it stands for, so it converts through its repr.
    """
    values = dict(record)
    for name in _AMOUNTS:
        values[name] = _decimal(values.get(name), _CENTS)
    values["pacing"] = _decimal(values.get("pacing"), _THOUSANDTHS)
    try:
        return PacingRowIn.model_validate(values).row()
    except ValidationError as e:
        client = values.get("client_id")
        raise DataError(f"{source}: the row for {client!r}: {describe(e, 'row')}") from e


_AMOUNTS = ("budget_uah", "spend_to_date_uah", "expected_to_date_uah", "projected_spend_uah")


def _decimal(value: object, step: Decimal) -> object:
    if isinstance(value, float):
        value = Decimal(repr(value))
    if isinstance(value, int | Decimal) and not isinstance(value, bool):
        return Decimal(value).quantize(step)
    return value


def pacing_document(rows: tuple[PacingRow, ...]) -> dict[str, JsonValue]:
    """The rows as JSON for the app, with amounts as strings so no float ever touches them."""
    return {"rows": [_row_json(row) for row in rows]}


def _row_json(row: PacingRow) -> dict[str, JsonValue]:
    def amount(value: Decimal | None) -> str | None:
        return None if value is None else str(value)

    return {
        "client_id": row.client_id,
        "month": row.month.isoformat(),
        "through_day": row.through_day.isoformat(),
        "days_elapsed": row.days_elapsed,
        "days_in_month": row.days_in_month,
        "budget_uah": amount(row.budget_uah),
        "spend_to_date_uah": str(row.spend_to_date_uah),
        "expected_to_date_uah": amount(row.expected_to_date_uah),
        "pacing": amount(row.pacing),
        "projected_spend_uah": str(row.projected_spend_uah),
        "status": row.status.value,
    }
