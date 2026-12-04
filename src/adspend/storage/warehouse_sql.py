"""The assistant's reads, written once for DuckDB and BigQuery.

The statements differ between the engines only in how a table is named and how a value is
bound, which a dialect supplies. Only constants go into the text of a statement: table names,
column lists, and the ORDER BY and LIMIT that come from a closed set and a checked number. Every
value from a caller is bound.

Days and campaigns are summed here over any span of days, by the same definitions as dbt's
report_metrics macro: money summed unrounded and rounded at the end, ratios of sums. A test holds
the two to the same numbers over a whole month.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Literal

from adspend.core.platforms import Platform
from adspend.core.warehouse import MAX_CAMPAIGNS, CampaignOrder

type ParamKind = Literal["STRING", "DATE", "INT64"]


@dataclass(frozen=True, slots=True)
class Param:
    name: str
    kind: ParamKind
    value: str | date | int


@dataclass(frozen=True, slots=True)
class Statement:
    sql: str
    params: tuple[Param, ...] = ()


@dataclass(frozen=True, slots=True)
class Dialect:
    """How an engine names a model's table and refers to a bound value by its name."""

    table: Callable[[str], str]
    param: Callable[[str], str]


_METRICS = (
    "spend_uah, impressions, clicks, conversions, conversion_value_uah, ctr, cpc_uah, "
    "cost_per_conversion_uah, roas"
)
# report_metrics, over the rows a query groups.
_SUMMED = """
    round(sum(spend_uah), 2) AS spend_uah,
    sum(impressions) AS impressions,
    sum(clicks) AS clicks,
    sum(conversions) AS conversions,
    round(sum(conversion_value_uah), 2) AS conversion_value_uah,
    sum(clicks) / nullif(sum(impressions), 0) AS ctr,
    round(sum(spend_uah) / nullif(sum(clicks), 0), 2) AS cpc_uah,
    round(sum(spend_uah) / nullif(sum(conversions), 0), 2) AS cost_per_conversion_uah,
    round(sum(conversion_value_uah) / nullif(sum(spend_uah), 0), 2) AS roas
"""
_ORDER = {
    CampaignOrder.SPEND: "spend_uah",
    CampaignOrder.CONVERSIONS: "conversions",
    CampaignOrder.CONVERSION_VALUE: "conversion_value_uah",
    CampaignOrder.CLICKS: "clicks",
    CampaignOrder.ROAS: "roas",
}


def through_day(d: Dialect) -> Statement:
    return Statement(f"SELECT through_day FROM {d.table('warehouse_as_of')}")  # noqa: S608


def clients(d: Dialect) -> Statement:
    return Statement(
        "SELECT client_id AS id, client_name AS name, is_listed AS listed, first_day, "  # noqa: S608
        "last_day "
        f"FROM {d.table('dim_clients')} ORDER BY client_name, client_id"
    )


def months(
    d: Dialect, client_id: str | None, first: date, last: date, by_platform: bool
) -> Statement:
    table = d.table("client_platform_months" if by_platform else "client_months")
    platform = "platform, " if by_platform else ""
    where, params = _months(d, client_id, first, last)
    return Statement(
        f"SELECT client_id, {platform}month, {_METRICS} FROM {table} "  # noqa: S608
        f"WHERE {where} ORDER BY month, client_id{', platform' if by_platform else ''}",
        params,
    )


def budgets(d: Dialect, client_id: str | None, first: date, last: date) -> Statement:
    where, params = _months(d, client_id, first, last)
    return Statement(
        "SELECT client_id, month, budget_uah "  # noqa: S608
        f"FROM {d.table('client_budgets')} WHERE {where} ORDER BY month, client_id",
        params,
    )


def days(
    d: Dialect, client_id: str, first: date, last: date, platform: Platform | None
) -> Statement:
    where, params = _days(d, client_id, first, last)
    if platform is not None:
        where += f" AND platform = {d.param('platform')}"
        params += (Param("platform", "STRING", platform.value),)
    return Statement(
        "SELECT client_id, day, round(sum(spend_uah), 2) AS spend_uah, "  # noqa: S608
        "sum(impressions) AS impressions, sum(clicks) AS clicks, "
        "sum(conversions) AS conversions, "
        "round(sum(conversion_value_uah), 2) AS conversion_value_uah "
        f"FROM {d.table('fct_campaign_days')} WHERE {where} "
        "GROUP BY client_id, day ORDER BY day",
        params,
    )


def campaigns(
    d: Dialect, client_id: str, first: date, last: date, order: CampaignOrder, limit: int
) -> Statement:
    if not 1 <= limit <= MAX_CAMPAIGNS:
        raise ValueError(f"limit is from 1 to {MAX_CAMPAIGNS}, not {limit}")
    where, params = _days(d, client_id, first, last)
    # The limit is a checked integer, so it is a constant here; any name of a campaign will do
    # when one has had several.
    return Statement(
        "SELECT client_id, platform, campaign_id, max(campaign_name) AS campaign_name, "  # noqa: S608
        f"{_SUMMED} FROM {d.table('fct_campaign_days')} WHERE {where} "
        "GROUP BY client_id, platform, campaign_id "
        f"ORDER BY {_ORDER[order]} DESC NULLS LAST, spend_uah DESC, campaign_id "
        f"LIMIT {int(limit)}",
        params,
    )


def pacing(d: Dialect) -> Statement:
    return Statement(
        "SELECT client_id, month, through_day, days_elapsed, days_in_month, budget_uah, "  # noqa: S608
        "spend_to_date_uah, expected_to_date_uah, pacing, projected_spend_uah, status "
        f"FROM {d.table('client_pacing')} ORDER BY client_id"
    )


def _months(
    d: Dialect, client_id: str | None, first: date, last: date
) -> tuple[str, tuple[Param, ...]]:
    where = f"month BETWEEN {d.param('first')} AND {d.param('last')}"
    params: tuple[Param, ...] = (Param("first", "DATE", first), Param("last", "DATE", last))
    if client_id is not None:
        where += f" AND client_id = {d.param('client_id')}"
        params += (Param("client_id", "STRING", client_id),)
    return where, params


def _days(d: Dialect, client_id: str, first: date, last: date) -> tuple[str, tuple[Param, ...]]:
    # The as-of day is still under way: its spend is not yet the day's.
    complete = f"(SELECT through_day FROM {d.table('warehouse_as_of')})"  # noqa: S608
    where = (
        f"client_id = {d.param('client_id')} AND day BETWEEN {d.param('first')} AND "
        f"{d.param('last')} AND day <= {complete}"
    )
    params: tuple[Param, ...] = (
        Param("client_id", "STRING", client_id),
        Param("first", "DATE", first),
        Param("last", "DATE", last),
    )
    return where, params
