"""Monthly billing: each client's contract terms, and the statement they give for a month.

The agency bills each client once per calendar month. When the contract says the agency buys the
media, the statement charges the month's ad spend on, one line per platform; in every case it
charges the agency's fee, a share of the month's spend but at least the monthly minimum. Amounts
are hryvnias rounded to kopecks half up, as on an invoice.

A month is billed once its numbers have settled: platforms revise recent days, so the warehouse
has to run some days past the month's end first. No I/O here: the terms come from the accounts
file or the app, the spend from the warehouse, and the statements go on to ERPNext.
"""

import calendar
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from adspend.core.accounts import BillingIn, check_client_id, read_accounts_toml
from adspend.core.errors import AdspendError, ConfigError, DataError
from adspend.core.platforms import Platform
from adspend.core.validation import describe

KOPECK = Decimal("0.01")
# Fixed English names: strftime's would follow the machine's locale.
_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


class NotSettled(AdspendError):
    """The month's numbers can still change, so billing it now could invoice the wrong amount."""


@dataclass(frozen=True, slots=True)
class BillingTerms:
    """A client's contract as the billing run applies it."""

    client_id: str
    client_name: str
    fee_percent: Decimal
    minimum_fee_uah: Decimal
    invoices_spend: bool
    payment_days: int


class BilledClientIn(BaseModel):
    """A client with contract terms, as the app's API gives it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str = Field(min_length=1)
    billing: BillingIn

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        return check_client_id(value)


class BillingTermsDocument(BaseModel):
    """Every client with contract terms, active or not: an inactive client still owes for the
    months it had spend."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    clients: tuple[BilledClientIn, ...]

    @model_validator(mode="after")
    def _unique(self) -> "BillingTermsDocument":
        ids = [client.id for client in self.clients]
        repeated = sorted({cid for cid in ids if ids.count(cid) > 1})
        if repeated:
            raise ValueError(f"client ids appear more than once: {repeated}")
        return self


def parse_billing_terms_toml(text: str, source: str) -> tuple[BillingTerms, ...]:
    """The terms of the clients that have a billing table in the accounts file."""
    return tuple(
        _terms(client.id, client.name, client.billing)
        for client in read_accounts_toml(text, source).clients
        if client.billing is not None
    )


def parse_billing_terms_document(data: object, source: str) -> tuple[BillingTerms, ...]:
    """The terms from the app's JSON: {"clients": [{"id", "name", "billing": {...}}, ...]}."""
    try:
        document = BillingTermsDocument.model_validate(data)
    except ValidationError as e:
        raise ConfigError(f"{source}: {describe(e, 'document')}") from e
    return tuple(_terms(client.id, client.name, client.billing) for client in document.clients)


def _terms(client_id: str, name: str, billing: BillingIn) -> BillingTerms:
    return BillingTerms(
        client_id=client_id,
        client_name=name,
        fee_percent=billing.fee_percent,
        minimum_fee_uah=billing.minimum_fee_uah,
        invoices_spend=billing.invoices_spend,
        payment_days=billing.payment_days,
    )


@dataclass(frozen=True, slots=True)
class PlatformSpend:
    """One client's spend on one platform in a month, in hryvnias at each day's NBU rate."""

    client_id: str
    platform: Platform
    spend_uah: Decimal

    def __post_init__(self) -> None:
        amount = self.spend_uah
        if not amount.is_finite() or amount < 0 or amount != amount.quantize(KOPECK):
            raise ValueError(f"spend is hryvnias and kopecks, not negative; got {amount}")


@dataclass(frozen=True, slots=True)
class MonthSpend:
    """A month's spend as the warehouse holds it, and the last complete day its data covers:
    None when the warehouse holds no spend at all."""

    month: date
    through_day: date | None
    rows: tuple[PlatformSpend, ...]

    def __post_init__(self) -> None:
        if self.month.day != 1:
            raise ValueError(f"a month is given by its first day, not {self.month}")
        keys = [(row.client_id, row.platform) for row in self.rows]
        if len(keys) != len(set(keys)):
            raise ValueError(f"{month_name(self.month)} has a client and platform twice")


def month_spend_from_warehouse(
    month: date, through_day: object, records: Iterable[Mapping[str, object]], source: str
) -> MonthSpend:
    """`client_billing_months` for one month as a warehouse returns it: rows of client_id,
    platform and spend_uah, and the latest through_day in the model."""
    if through_day is not None and not isinstance(through_day, date):
        raise DataError(f"{source}: through_day is not a date: {through_day!r}")
    rows = []
    for record in records:
        client_id, platform, spend = (record.get(k) for k in ("client_id", "platform", "spend_uah"))
        try:
            rows.append(
                PlatformSpend(
                    check_client_id(str(client_id)), Platform(str(platform)), _kopecks(spend)
                )
            )
        except ValueError as e:
            raise DataError(f"{source}: the row for {client_id!r} on {platform!r}: {e}") from e
    try:
        return MonthSpend(month, through_day, tuple(rows))
    except ValueError as e:
        raise DataError(f"{source}: {e}") from e


def _kopecks(value: object) -> Decimal:
    """An amount the model rounded to kopecks. DuckDB may keep a wider scale, so trailing zeros
    are dropped; anything finer than kopecks means the model did not round, and is refused."""
    if not isinstance(value, Decimal | int) or isinstance(value, bool):
        raise ValueError(f"spend_uah is not an exact amount: {value!r}")
    amount = Decimal(value)
    if not amount.is_finite() or amount != amount.quantize(KOPECK):
        raise ValueError(f"spend_uah is not in kopecks: {value}")
    return amount.quantize(KOPECK)


def month_name(month: date) -> str:
    return f"{_MONTHS[month.month - 1]} {month.year}"


def last_day(month: date) -> date:
    return month.replace(day=calendar.monthrange(month.year, month.month)[1])


def previous_month(day: date) -> date:
    """The first day of the month before the one `day` is in."""
    return (day.replace(day=1) - timedelta(days=1)).replace(day=1)


def settles_on(month: date, settle_days: int) -> date:
    """The day the warehouse has to run through before the month is billed."""
    return last_day(month) + timedelta(days=settle_days)


def check_settled(spend: MonthSpend, settle_days: int) -> None:
    due = settles_on(spend.month, settle_days)
    if spend.through_day is None:
        raise NotSettled("the warehouse holds no spend; build the models first")
    if spend.through_day < due:
        raise NotSettled(
            f"{month_name(spend.month)} has not settled: the warehouse runs through "
            f"{spend.through_day}, and billing waits until it runs through {due}, "
            f"{settle_days} days after the month, because the platforms revise recent days"
        )


class LineKind(StrEnum):
    SPEND = "spend"
    FEE = "fee"


@dataclass(frozen=True, slots=True)
class Line:
    kind: LineKind
    description: str
    amount_uah: Decimal


@dataclass(frozen=True, slots=True)
class Statement:
    """What one client owes for one month."""

    client_id: str
    client_name: str
    month: date
    due_date: date
    lines: tuple[Line, ...]

    @property
    def key(self) -> str:
        """Names the client's month in ERPNext, so the next run finds the invoice this one made."""
        return f"{self.client_id}/{self.month:%Y-%m}"

    @property
    def posting_date(self) -> date:
        """The invoice is dated the month's last day, so its revenue falls in that month."""
        return last_day(self.month)

    @property
    def total_uah(self) -> Decimal:
        return sum((line.amount_uah for line in self.lines), Decimal(0))


@dataclass(frozen=True, slots=True)
class Skipped:
    client_id: str
    reason: str


@dataclass(frozen=True, slots=True)
class MonthStatements:
    month: date
    statements: tuple[Statement, ...]
    skipped: tuple[Skipped, ...]


def statements(
    month: date, terms: Iterable[BillingTerms], spend: Iterable[PlatformSpend]
) -> MonthStatements:
    """A statement for each client with terms and spend in the month. Every other client with
    terms or spend is skipped with the reason, so none goes unaccounted for."""
    contracts: dict[str, BillingTerms] = {}
    for given in terms:
        if given.client_id in contracts:
            raise ValueError(f"{given.client_id} has billing terms twice")
        contracts[given.client_id] = given
    spent: dict[str, list[PlatformSpend]] = defaultdict(list)
    for row in spend:
        spent[row.client_id].append(row)
    made: list[Statement] = []
    skipped: list[Skipped] = []
    for client_id in sorted(contracts.keys() | spent.keys()):
        rows = sorted(spent.get(client_id, ()), key=lambda row: list(Platform).index(row.platform))
        total = sum((row.spend_uah for row in rows), Decimal(0))
        contract = contracts.get(client_id)
        if contract is None:
            skipped.append(Skipped(client_id, f"no billing terms; spent {total:,.2f} UAH"))
        elif total == 0:
            skipped.append(Skipped(client_id, f"no spend in {month_name(month)}"))
        elif lines := _lines(month, contract, rows, total):
            made.append(
                Statement(
                    client_id=client_id,
                    client_name=contract.client_name,
                    month=month,
                    due_date=last_day(month) + timedelta(days=contract.payment_days),
                    lines=lines,
                )
            )
        else:
            skipped.append(
                Skipped(client_id, "nothing to bill: no fee, and the client pays the platforms")
            )
    return MonthStatements(month, tuple(made), tuple(skipped))


def _lines(
    month: date, terms: BillingTerms, rows: list[PlatformSpend], total: Decimal
) -> tuple[Line, ...]:
    name = month_name(month)
    lines = [
        Line(LineKind.SPEND, f"{row.platform.label} advertising, {name}", row.spend_uah)
        for row in rows
        if terms.invoices_spend and row.spend_uah > 0
    ]
    share = (total * terms.fee_percent / 100).quantize(KOPECK, rounding=ROUND_HALF_UP)
    fee = max(share, terms.minimum_fee_uah)
    if fee > 0:
        basis = f"{_percent(terms.fee_percent)}% of {total:,.2f} UAH ad spend"
        description = (
            f"Agency fee, {name}: {basis}"
            if share >= terms.minimum_fee_uah
            else f"Agency fee, {name}: the monthly minimum ({basis} is {share:,.2f} UAH)"
        )
        lines.append(Line(LineKind.FEE, description, fee))
    return tuple(lines)


def _percent(value: Decimal) -> str:
    """12.50 as 12.5 and 10.00 as 10."""
    return f"{value.normalize():f}"
