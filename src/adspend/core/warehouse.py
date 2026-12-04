"""What the assistant's tools read from the warehouse's models: the clients, and each client's
months, days and campaigns with the reporting metrics. No I/O here.

The rows are pydantic models, so the MCP server describes its results to its clients by these
same definitions. Money is in hryvnias; ratios are ratios (a CTR of 0.0138 is 1.38%). Reading a
row from either engine goes through `from_warehouse`, which also settles the engines'
differences: DuckDB divides into doubles where BigQuery returns NUMERIC.
"""

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Final, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from adspend.core.errors import DataError
from adspend.core.platforms import Platform
from adspend.core.validation import describe

# The most a single tool call reads: two years of months, a quarter of days, twenty campaigns.
MAX_MONTHS: Final = 24
MAX_DAYS: Final = 92
MAX_CAMPAIGNS: Final = 20

type Amount = Annotated[Decimal, Field(ge=0, decimal_places=2)]


class CampaignOrder(StrEnum):
    """What ranks campaigns: the highest first."""

    SPEND = "spend"
    CONVERSIONS = "conversions"
    CONVERSION_VALUE = "conversion_value"
    CLICKS = "clicks"
    ROAS = "roas"


class WarehouseRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    @classmethod
    def from_warehouse(cls, record: Mapping[str, object], source: str) -> Self:
        values = {name: _plain(value) for name, value in record.items()}
        try:
            return cls.model_validate(values)
        except ValidationError as e:
            raise DataError(f"{source}: {describe(e, 'row')}") from e


class ClientInfo(WarehouseRow):
    id: str
    name: str
    listed: bool = Field(
        description="Whether the app lists the client now; a former client keeps its history."
    )
    first_day: date | None = Field(description="The first day with campaign data.")
    last_day: date | None = Field(description="The last complete day with campaign data.")


class Metrics(WarehouseRow):
    spend_uah: Amount
    impressions: int = Field(ge=0)
    clicks: int = Field(ge=0)
    conversions: float = Field(ge=0)
    conversion_value_uah: Amount
    ctr: float | None = Field(description="Clicks per impression, as a ratio.")
    cpc_uah: float | None = Field(description="Spend per click.")
    cost_per_conversion_uah: float | None
    roas: float | None = Field(description="Conversion value per hryvnia of spend.")


class MonthRow(Metrics):
    client_id: str
    month: date = Field(description="The month's first day.")
    platform: Platform | None = Field(
        default=None, description="Set when the months are reported per platform."
    )


class BudgetRow(WarehouseRow):
    client_id: str
    month: date = Field(description="The month's first day.")
    budget_uah: Amount


class DayRow(WarehouseRow):
    client_id: str
    day: date
    spend_uah: Amount
    impressions: int = Field(ge=0)
    clicks: int = Field(ge=0)
    conversions: float = Field(ge=0)
    conversion_value_uah: Amount


class CampaignRow(Metrics):
    client_id: str
    platform: Platform
    campaign_id: str
    campaign_name: str


def _plain(value: object) -> object:
    """Amounts to kopecks, and doubles without the noise of their sums: 201.7900000000001 is
    201.79, and six places keep a CTR to a thousandth of a per cent."""
    if isinstance(value, Decimal):
        return value.quantize(_KOPECK) if value.as_tuple().exponent != 0 else value
    if isinstance(value, float):
        return round(value, 6)
    return value


_KOPECK = Decimal("0.01")
