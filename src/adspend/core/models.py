import math
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal

from adspend.core.platforms import Platform

# JSON as the connectors decode it: numbers with a fraction arrive as Decimal, not float.
type JsonValue = bool | int | Decimal | str | list[JsonValue] | dict[str, JsonValue] | None

_CURRENCY = re.compile(r"[A-Z]{3}")


def check_currency(code: str) -> str:
    if not _CURRENCY.fullmatch(code):
        raise ValueError(f"not an ISO 4217 currency code: {code!r}")
    return code


@dataclass(frozen=True, slots=True)
class ConversionSpec:
    """Which platform events count as conversions and as conversion value for an account.

    Google Ads counts the account's primary conversion actions itself. For Meta these are action
    types summed from `actions` and `action_values`; for TikTok, report metrics that are summed.
    """

    count: tuple[str, ...]
    value: tuple[str, ...]


DEFAULT_CONVERSIONS: Mapping[Platform, ConversionSpec] = {
    Platform.GOOGLE_ADS: ConversionSpec(count=("conversions",), value=("conversions_value",)),
    Platform.META: ConversionSpec(count=("omni_purchase",), value=("omni_purchase",)),
    # total_complete_payment_rate is the purchase value, despite its name.
    Platform.TIKTOK: ConversionSpec(
        count=("complete_payment",), value=("total_complete_payment_rate",)
    ),
}

# How many recent days each run fetches again, because platforms keep revising them: Google Ads
# conversions arrive days after the click, Meta attributes up to 7 days after a click, and TikTok
# reports with a delay of about half a day.
DEFAULT_LOOKBACK_DAYS: Mapping[Platform, int] = {
    Platform.GOOGLE_ADS: 30,
    Platform.META: 7,
    Platform.TIKTOK: 7,
}


@dataclass(frozen=True, slots=True)
class AdAccount:
    client_id: str
    platform: Platform
    account_id: str
    name: str
    currency: str
    timezone: str
    conversions: ConversionSpec
    lookback_days: int

    def __str__(self) -> str:
        return f"{self.platform}:{self.account_id}"


@dataclass(frozen=True, slots=True)
class Client:
    id: str
    name: str
    accounts: tuple[AdAccount, ...]


@dataclass(frozen=True, slots=True)
class AccountInfo:
    """What the platform reports about an account, checked against the configuration."""

    currency: str
    timezone: str | None
    name: str | None


@dataclass(frozen=True, slots=True)
class CampaignDay:
    """One campaign's results on one day, in the account's currency and time zone.

    This is the landing contract: every connector produces these rows and the warehouse loads them.
    `extra` keeps platform details the contract does not have a column for.
    """

    platform: Platform
    account_id: str
    campaign_id: str
    campaign_name: str
    day: date
    currency: str
    impressions: int
    clicks: int
    spend_micros: int
    conversions: float
    conversion_value_micros: int
    extra: Mapping[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.account_id or not self.campaign_id:
            raise ValueError("account_id and campaign_id must not be empty")
        check_currency(self.currency)
        counts = {
            "impressions": self.impressions,
            "clicks": self.clicks,
            "spend_micros": self.spend_micros,
            "conversion_value_micros": self.conversion_value_micros,
        }
        for name, value in counts.items():
            if value < 0:
                raise ValueError(f"{name} must not be negative, got {value}")
        if not math.isfinite(self.conversions) or self.conversions < 0:
            raise ValueError(f"conversions must be a non-negative number, got {self.conversions}")


@dataclass(frozen=True, slots=True)
class RawPage:
    """One response as received, for the raw archive. Never holds credentials."""

    method: str
    path: str
    params: Mapping[str, str]
    status: int
    received_at: datetime
    body: JsonValue


@dataclass(frozen=True, slots=True)
class Fetch:
    rows: tuple[CampaignDay, ...]
    pages: tuple[RawPage, ...]


@dataclass(frozen=True, slots=True)
class FxRate:
    """The official rate: how many hryvnias one unit of the currency costs on that day."""

    day: date
    currency: str
    uah_per_unit: Decimal

    def __post_init__(self) -> None:
        check_currency(self.currency)
        if not self.uah_per_unit.is_finite() or self.uah_per_unit <= 0:
            raise ValueError(f"a rate must be positive, got {self.uah_per_unit}")


@dataclass(frozen=True, slots=True)
class Budget:
    """A client's budget for one calendar month, in hryvnias as integer micros."""

    client_id: str
    month: date
    budget_micros: int

    def __post_init__(self) -> None:
        if self.month.day != 1:
            raise ValueError(f"a budget's month is given by its first day, not {self.month}")
        if self.budget_micros < 0:
            raise ValueError(f"a budget must not be negative, got {self.budget_micros}")


@dataclass(frozen=True, slots=True)
class LandedTotal:
    """What the landing tables hold for one account, for summaries and checks."""

    platform: str
    account_id: str
    currency: str
    rows: int
    first_day: date
    last_day: date
    spend_micros: int


@dataclass(frozen=True, slots=True)
class Run:
    id: str
    started_at: datetime

    @classmethod
    def start(cls, now: datetime | None = None) -> "Run":
        started_at = now or datetime.now(tz=UTC)
        if started_at.tzinfo is None:
            raise ValueError("a run starts at a timezone-aware time")
        stamp = started_at.astimezone(UTC)
        # Sorts by time and stays unique across concurrent runs.
        return cls(id=f"{stamp:%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}", started_at=started_at)
