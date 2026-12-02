"""TikTok API for Business v1.3: the integrated report per campaign and day.

TikTok answers HTTP 200 for most failures and puts the outcome in a `code` field, so the
envelope is checked before the data. The sandbox has its own host, set through the base URL.
"""

import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

import httpx
from pydantic import Field, ValidationError

from adspend.connectors.http import (
    Http,
    Model,
    decode_json,
    is_transient_status,
    raw_page,
    send_request,
)
from adspend.core.dates import DateWindow
from adspend.core.errors import AuthError, ConnectorError, ResponseShapeError
from adspend.core.models import AccountInfo, AdAccount, CampaignDay, Fetch, JsonValue, RawPage
from adspend.core.money import to_micros
from adspend.core.platforms import Platform

SOURCE = "tiktok"

_API = "/open_api/v1.3"
_PAGE_SIZE = 1000
# A report with a daily breakdown covers at most 30 days.
_MAX_DAYS = 30
_RATE_LIMITED = 40100
_AUTH = frozenset({40001, 40104, 40105})
_BASE_METRICS = ("campaign_name", "spend", "impressions", "clicks")
# TikTok shows "-" for a metric that does not apply, such as purchases on a reach campaign.
_NOT_APPLICABLE = frozenset({"-", ""})


@dataclass(frozen=True, slots=True)
class TikTokConfig:
    base_url: str
    access_token: str = field(repr=False)


class _Envelope(Model):
    code: int
    message: str = ""
    data: dict[str, JsonValue] | None = None


class _PageInfo(Model):
    page: int
    total_page: int


class _ReportItem(Model):
    dimensions: dict[str, str]
    metrics: dict[str, str]


class _Report(Model):
    items: tuple[_ReportItem, ...] = Field(default=(), alias="list")
    page_info: _PageInfo


class _Advertiser(Model):
    currency: str
    timezone: str | None = None
    name: str | None = None


class _Advertisers(Model):
    items: tuple[_Advertiser, ...] = Field(default=(), alias="list")


class TikTokSource:
    platform = Platform.TIKTOK

    def __init__(self, config: TikTokConfig, http: Http) -> None:
        self._config = config
        self._http = http

    async def account_info(self, account: AdAccount) -> AccountInfo:
        params = {
            "advertiser_ids": json.dumps([account.account_id]),
            "fields": json.dumps(["currency", "timezone", "name"]),
        }
        data, _ = await self._get("/advertiser/info/", params)
        try:
            advertisers = _Advertisers.model_validate(data)
        except ValidationError as e:
            raise ResponseShapeError(SOURCE, f"{account}: unexpected advertiser info: {e}") from e
        if not advertisers.items:
            raise AuthError(SOURCE, f"{account}: the token has no access to this advertiser")
        found = advertisers.items[0]
        return AccountInfo(currency=found.currency, timezone=found.timezone, name=found.name)

    async def campaign_days(self, account: AdAccount, window: DateWindow) -> Fetch:
        metrics = list(
            dict.fromkeys((*_BASE_METRICS, *account.conversions.count, *account.conversions.value))
        )
        rows: list[CampaignDay] = []
        pages: list[RawPage] = []
        for part in window.split(_MAX_DAYS):
            page_number = 1
            while True:
                params = {
                    "advertiser_id": account.account_id,
                    "report_type": "BASIC",
                    "data_level": "AUCTION_CAMPAIGN",
                    "dimensions": json.dumps(["campaign_id", "stat_time_day"]),
                    "metrics": json.dumps(metrics),
                    "start_date": part.start.isoformat(),
                    "end_date": part.end.isoformat(),
                    "page": str(page_number),
                    "page_size": str(_PAGE_SIZE),
                }
                data, page = await self._get("/report/integrated/get/", params)
                try:
                    report = _Report.model_validate(data)
                except ValidationError as e:
                    raise ResponseShapeError(SOURCE, f"{account}: unexpected report: {e}") from e
                rows.extend(_campaign_day(account, item) for item in report.items)
                pages.append(page)
                if page_number >= report.page_info.total_page:
                    break
                page_number += 1
        return Fetch(rows=tuple(rows), pages=tuple(pages))

    async def _get(self, path: str, params: dict[str, str]) -> tuple[dict[str, JsonValue], RawPage]:
        async def send() -> tuple[httpx.Request, httpx.Response, JsonValue, dict[str, JsonValue]]:
            request = self._http.client.build_request(
                "GET",
                f"{self._config.base_url}{_API}{path}",
                params=params,
                headers={"Access-Token": self._config.access_token},
            )
            response = await send_request(SOURCE, self._http.client, request)
            body, data = _checked(response)
            return request, response, body, data

        request, response, body, data = await self._http.call(SOURCE, send)
        return data, raw_page(request, response, body, self._http.now())


def _checked(response: httpx.Response) -> tuple[JsonValue, dict[str, JsonValue]]:
    status = response.status_code
    if status != 200:
        detail = f"HTTP {status} from {response.request.url.path}"
        if status in (401, 403):
            raise AuthError(SOURCE, detail)
        raise ConnectorError(SOURCE, detail, transient=is_transient_status(status))
    body = decode_json(SOURCE, response)
    try:
        envelope = _Envelope.model_validate(body)
    except ValidationError as e:
        raise ResponseShapeError(SOURCE, f"unexpected response envelope: {e}") from e
    if envelope.code == 0:
        if envelope.data is None:
            raise ResponseShapeError(SOURCE, "a successful response without data")
        return body, envelope.data
    detail = f"code {envelope.code}: {envelope.message}"
    if envelope.code == _RATE_LIMITED:
        raise ConnectorError(SOURCE, detail, transient=True)
    if envelope.code in _AUTH:
        raise AuthError(SOURCE, detail)
    # 5xxxx codes are TikTok's own server errors.
    raise ConnectorError(SOURCE, detail, transient=50000 <= envelope.code < 60000)


def _campaign_day(account: AdAccount, item: _ReportItem) -> CampaignDay:
    where = f"{account}, campaign {item.dimensions.get('campaign_id')}"
    try:
        campaign_id = item.dimensions["campaign_id"]
        # "2026-11-30 00:00:00": the day in the advertiser's time zone.
        day = date.fromisoformat(item.dimensions["stat_time_day"][:10])
    except (KeyError, ValueError) as e:
        raise ResponseShapeError(SOURCE, f"{where}: unexpected dimensions: {e}") from e
    metrics = item.metrics
    spec = account.conversions
    return CampaignDay(
        platform=Platform.TIKTOK,
        account_id=account.account_id,
        campaign_id=campaign_id,
        campaign_name=_text(metrics, "campaign_name", where),
        day=day,
        currency=account.currency,
        impressions=_count(metrics, "impressions", where),
        clicks=_count(metrics, "clicks", where),
        spend_micros=to_micros(_number(metrics, "spend", where)),
        conversions=float(sum((_optional(metrics, m, where) for m in spec.count), Decimal(0))),
        conversion_value_micros=to_micros(
            sum((_optional(metrics, m, where) for m in spec.value), Decimal(0))
        ),
    )


def _number(metrics: dict[str, str], name: str, where: str) -> Decimal:
    if name not in metrics:
        raise ResponseShapeError(SOURCE, f"{where}: metric {name} is missing")
    try:
        value = Decimal(metrics[name])
    except InvalidOperation as e:
        raise ResponseShapeError(
            SOURCE, f"{where}: {name} is not a number: {metrics[name]!r}"
        ) from e
    if not value.is_finite():
        raise ResponseShapeError(SOURCE, f"{where}: {name} is not finite")
    return value


def _count(metrics: dict[str, str], name: str, where: str) -> int:
    value = _number(metrics, name, where)
    if value != value.to_integral_value():
        raise ResponseShapeError(SOURCE, f"{where}: {name} is not a whole number: {value}")
    return int(value)


def _optional(metrics: dict[str, str], name: str, where: str) -> Decimal:
    """A requested metric that may not apply; a missing one is still an error."""
    if metrics.get(name) in _NOT_APPLICABLE:
        return Decimal(0)
    return _number(metrics, name, where)


def _text(metrics: dict[str, str], name: str, where: str) -> str:
    if name not in metrics:
        raise ResponseShapeError(SOURCE, f"{where}: metric {name} is missing")
    return metrics[name]
