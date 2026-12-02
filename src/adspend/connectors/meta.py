"""Meta Marketing API: campaign insights per day, following cursor pages.

Unified `clicks` are link clicks (inline_link_clicks), which compare with clicks on Google Ads and
TikTok; Meta's all-clicks count, which includes likes and comments, is kept in `extra`.
"""

import json
import logging
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

import httpx
from pydantic import ValidationError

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

log = logging.getLogger(__name__)

SOURCE = "meta"

_FIELDS = (
    "campaign_id",
    "campaign_name",
    "account_currency",
    "date_start",
    "date_stop",
    "impressions",
    "clicks",
    "inline_link_clicks",
    "spend",
    "actions",
    "action_values",
)
_PAGE_SIZE = 500
# Throttling: application (4), user (17), page (32), custom (613), business use case (80000-80014).
_THROTTLED = frozenset({4, 17, 32, 613, *range(80000, 80015)})
_AUTH = frozenset({10, 102, 190, *range(200, 300)})
_TEMPORARY = frozenset({1, 2})
# Halving a window this many times turns 90 days into single days.
_MAX_SPLITS = 7


@dataclass(frozen=True, slots=True)
class MetaConfig:
    base_url: str
    api_version: str
    access_token: str = field(repr=False)


class _Action(Model):
    action_type: str
    value: Decimal


class _Insight(Model):
    campaign_id: str
    campaign_name: str
    account_currency: str
    date_start: date
    date_stop: date
    impressions: int = 0
    clicks: int = 0
    inline_link_clicks: int = 0
    spend: Decimal = Decimal(0)
    actions: tuple[_Action, ...] = ()
    action_values: tuple[_Action, ...] = ()


class _Paging(Model):
    next: str | None = None


class _Page(Model):
    data: tuple[_Insight, ...]
    paging: _Paging | None = None


class _Account(Model):
    currency: str
    timezone_name: str | None = None
    name: str | None = None


class _TooMuchData(ConnectorError):
    """Meta refused the window as too large; a smaller one may pass."""


class MetaSource:
    platform = Platform.META

    def __init__(self, config: MetaConfig, http: Http) -> None:
        self._config = config
        self._http = http
        self._base = httpx.URL(config.base_url)

    async def account_info(self, account: AdAccount) -> AccountInfo:
        url = f"{self._config.base_url}/{self._config.api_version}/act_{account.account_id}"
        body, _ = await self._get(url, {"fields": "currency,timezone_name,name"})
        try:
            parsed = _Account.model_validate(body)
        except ValidationError as e:
            raise ResponseShapeError(SOURCE, f"{account}: unexpected account: {e}") from e
        return AccountInfo(
            currency=parsed.currency, timezone=parsed.timezone_name, name=parsed.name
        )

    async def campaign_days(self, account: AdAccount, window: DateWindow) -> Fetch:
        rows: list[CampaignDay] = []
        pages: list[RawPage] = []
        await self._fetch(account, window, rows, pages, splits=0)
        return Fetch(rows=tuple(rows), pages=tuple(pages))

    async def _fetch(
        self,
        account: AdAccount,
        window: DateWindow,
        rows: list[CampaignDay],
        pages: list[RawPage],
        splits: int,
    ) -> None:
        try:
            got_rows, got_pages = await self._insights(account, window)
        except _TooMuchData as e:
            if window.days < 2 or splits >= _MAX_SPLITS:
                raise ConnectorError(
                    SOURCE, f"{account}: still too much data for {window}: {e}", transient=False
                ) from e
            log.info("%s: Meta asked for less data, splitting %s", account, window)
            for half in window.halves():
                await self._fetch(account, half, rows, pages, splits + 1)
            return
        rows.extend(got_rows)
        pages.extend(got_pages)

    async def _insights(
        self, account: AdAccount, window: DateWindow
    ) -> tuple[list[CampaignDay], list[RawPage]]:
        url: str | None = (
            f"{self._config.base_url}/{self._config.api_version}/act_{account.account_id}/insights"
        )
        params: dict[str, str] | None = {
            "level": "campaign",
            "time_increment": "1",
            "time_range": json.dumps(
                {"since": window.start.isoformat(), "until": window.end.isoformat()},
                separators=(",", ":"),
            ),
            "fields": ",".join(_FIELDS),
            "limit": str(_PAGE_SIZE),
            "use_unified_attribution_setting": "true",
        }
        rows: list[CampaignDay] = []
        pages: list[RawPage] = []
        while url is not None:
            body, page = await self._get(url, params)
            try:
                parsed = _Page.model_validate(body)
            except ValidationError as e:
                raise ResponseShapeError(SOURCE, f"{account}: unexpected insights: {e}") from e
            rows.extend(_campaign_day(account, item) for item in parsed.data)
            pages.append(page)
            # The next URL repeats every parameter, so none are added to it.
            url = self._next_url(parsed.paging)
            params = None
        return rows, pages

    def _next_url(self, paging: _Paging | None) -> str | None:
        if paging is None or not paging.next:
            return None
        url = httpx.URL(paging.next)
        # The token goes only to the host it was issued for.
        if (url.scheme, url.host, url.port) != (
            self._base.scheme,
            self._base.host,
            self._base.port,
        ):
            raise ResponseShapeError(SOURCE, f"paging.next points to another host: {url.host}")
        return str(url)

    async def _get(self, url: str, params: dict[str, str] | None) -> tuple[JsonValue, RawPage]:
        async def send() -> tuple[httpx.Request, httpx.Response, JsonValue]:
            request = self._http.client.build_request(
                "GET",
                url,
                params=params,
                headers={"Authorization": f"Bearer {self._config.access_token}"},
            )
            response = await send_request(SOURCE, self._http.client, request)
            return request, response, _checked_body(response)

        request, response, body = await self._http.call(SOURCE, send)
        return body, raw_page(request, response, body, self._http.now())


def _campaign_day(account: AdAccount, item: _Insight) -> CampaignDay:
    if item.date_start != item.date_stop:
        raise ResponseShapeError(
            SOURCE, f"{account}: expected one row per day, got {item.date_start}..{item.date_stop}"
        )
    spec = account.conversions
    conversions = sum((a.value for a in item.actions if a.action_type in spec.count), Decimal(0))
    value = sum((a.value for a in item.action_values if a.action_type in spec.value), Decimal(0))
    return CampaignDay(
        platform=Platform.META,
        account_id=account.account_id,
        campaign_id=item.campaign_id,
        campaign_name=item.campaign_name,
        day=item.date_start,
        currency=item.account_currency,
        impressions=item.impressions,
        clicks=item.inline_link_clicks,
        spend_micros=to_micros(item.spend),
        conversions=float(conversions),
        conversion_value_micros=to_micros(value),
        extra={
            "clicks_all": item.clicks,
            "actions": {a.action_type: str(a.value) for a in item.actions},
            "action_values": {a.action_type: str(a.value) for a in item.action_values},
        },
    )


def _checked_body(response: httpx.Response) -> JsonValue:
    try:
        body = decode_json(SOURCE, response)
    except ResponseShapeError:
        if is_transient_status(response.status_code):
            raise ConnectorError(
                SOURCE, f"HTTP {response.status_code} without a JSON body", transient=True
            ) from None
        raise
    error = body.get("error") if isinstance(body, dict) else None
    if response.status_code == 200 and error is None:
        return body
    raise _api_error(response, error)


def _api_error(response: httpx.Response, error: JsonValue) -> ConnectorError:
    details = error if isinstance(error, dict) else {}
    raw_code = details.get("code")
    code = raw_code if isinstance(raw_code, int) else None
    message = str(details.get("message") or "no error message")
    detail = f"HTTP {response.status_code}, code {code}: {message}"
    if code in _THROTTLED:
        return ConnectorError(
            SOURCE, detail, transient=True, retry_after_s=_regain_access_s(response)
        )
    if code == 1 and "reduce the amount of data" in message.lower():
        return _TooMuchData(SOURCE, detail, transient=False)
    if code in _AUTH:
        return AuthError(SOURCE, detail)
    transient = code in _TEMPORARY or is_transient_status(response.status_code)
    return ConnectorError(SOURCE, detail, transient=transient)


def _regain_access_s(response: httpx.Response) -> float | None:
    """When a business use case is throttled, Meta says how many minutes until access returns."""
    header = response.headers.get("x-business-use-case-usage")
    if not header:
        return None
    try:
        usage = json.loads(header)
        minutes = max(
            float(item.get("estimated_time_to_regain_access", 0))
            for entries in usage.values()
            for item in entries
        )
    except (ValueError, TypeError, AttributeError):
        return None
    return minutes * 60 if minutes > 0 else None
