"""Monthly budgets per client in hryvnias, from a CSV file or from the app, checked before they
land.

Both sources are parsed by the same row model, so a budget the app accepts is one the CSV would
accept too. Reading the file or calling the app is the caller's job; this module has no I/O.
"""

import csv
import io
from collections import Counter
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from adspend.core.accounts import check_client_id
from adspend.core.errors import ConfigError
from adspend.core.models import Budget
from adspend.core.money import to_micros
from adspend.core.validation import describe

CSV_COLUMNS = ("client_id", "month", "budget_uah")


class BudgetIn(BaseModel):
    """One client's budget for one month, as the CSV file and the app's API give it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    client_id: str
    month: date
    # Hryvnias and kopecks; at most a trillion, which no client's month comes near.
    budget_uah: Decimal = Field(ge=0, max_digits=14, decimal_places=2)

    @field_validator("client_id")
    @classmethod
    def _client_id(cls, value: str) -> str:
        return check_client_id(value)

    @field_validator("month")
    @classmethod
    def _month(cls, value: date) -> date:
        if value.day != 1:
            raise ValueError(f"a month is given by its first day, not {value}")
        return value


class _BudgetsDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    budgets: tuple[BudgetIn, ...]


def parse_budgets_csv(text: str, source: str) -> tuple[Budget, ...]:
    """Budgets from CSV text with the columns client_id, month and budget_uah."""
    reader = csv.DictReader(io.StringIO(text), restkey="extra")
    columns = tuple(reader.fieldnames or ())
    if columns != CSV_COLUMNS:
        raise ConfigError(
            f"{source}: the columns must be {','.join(CSV_COLUMNS)}; found {','.join(columns)}"
        )
    rows = []
    for record in reader:
        line = reader.line_num
        if "extra" in record:
            raise ConfigError(f"{source}, line {line}: more fields than the header names")
        if None in record.values():
            raise ConfigError(f"{source}, line {line}: fewer fields than the header names")
        try:
            rows.append(BudgetIn.model_validate(record))
        except ValidationError as e:
            raise ConfigError(f"{source}, line {line}: {describe(e, 'row')}") from e
    return _budgets(rows, source)


def parse_budgets_document(data: object, source: str) -> tuple[Budget, ...]:
    """Budgets from the app's JSON: {"budgets": [{"client_id", "month", "budget_uah"}, ...]}."""
    try:
        document = _BudgetsDocument.model_validate(data)
    except ValidationError as e:
        raise ConfigError(f"{source}: {describe(e, 'document')}") from e
    return _budgets(document.budgets, source)


def _budgets(rows: tuple[BudgetIn, ...] | list[BudgetIn], source: str) -> tuple[Budget, ...]:
    counts = Counter((row.client_id, row.month) for row in rows)
    repeated = sorted(f"{client} {month:%Y-%m}" for (client, month), n in counts.items() if n > 1)
    if repeated:
        raise ConfigError(f"{source}: more than one budget for {', '.join(repeated)}")
    return tuple(
        Budget(row.client_id, row.month, to_micros(row.budget_uah))
        for row in sorted(rows, key=lambda row: (row.client_id, row.month))
    )
