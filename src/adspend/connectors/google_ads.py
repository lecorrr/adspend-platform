"""Google Ads API over REST: campaign results per day from one GAQL search stream.

Since 2026 API access belongs to the Google Cloud project that owns the OAuth client, and the
developer token is optional. A login-customer-id is needed when the account is reached through
a manager account, such as a test manager.
"""

import dataclasses
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import anyio
import httpx
from pydantic import ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

from adspend.connectors.http import (
    Http,
    Model,
    decode_json,
    is_transient_status,
    raw_page,
    retry_after_s,
    send_request,
)
from adspend.core.dates import DateWindow
from adspend.core.errors import AuthError, ConnectorError, ResponseShapeError
from adspend.core.models import AccountInfo, AdAccount, CampaignDay, Fetch, JsonValue, RawPage
from adspend.core.money import to_micros
from adspend.core.platforms import Platform

log = logging.getLogger(__name__)

SOURCE = "google_ads"

_CAMPAIGN_QUERY = (
    "SELECT customer.currency_code, campaign.id, campaign.name, "
    "campaign.advertising_channel_type, segments.date, metrics.impressions, metrics.clicks, "
    "metrics.cost_micros, metrics.conversions, metrics.conversions_value "
    "FROM campaign WHERE segments.date BETWEEN '{start}' AND '{end}'"
)
_CUSTOMER_QUERY = (
    "SELECT customer.currency_code, customer.time_zone, customer.descriptive_name FROM customer"
)
# A token is refreshed this long before Google says it expires.
_TOKEN_MARGIN = timedelta(seconds=60)
_DURATION = re.compile(r"(\d+(?:\.\d+)?)s")


@dataclass(frozen=True, slots=True)
class GoogleAdsConfig:
    base_url: str
    api_version: str
    token_url: str
    client_id: str
    client_secret: str = field(repr=False)
    refresh_token: str = field(repr=False)
    login_customer_id: str | None = None
    developer_token: str | None = field(default=None, repr=False)


class _CamelModel(Model):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class _Customer(_CamelModel):
    currency_code: str
    time_zone: str | None = None
    descriptive_name: str | None = None


class _Campaign(_CamelModel):
    id: str
    name: str
    advertising_channel_type: str | None = None


class _Segments(_CamelModel):
    day: date = Field(alias="date")


class _Metrics(_CamelModel):
    # The REST API leaves out every field whose value is zero.
    impressions: int = 0
    clicks: int = 0
    cost_micros: int = 0
    conversions: Decimal = Decimal(0)
    conversions_value: Decimal = Decimal(0)


class _Row(_CamelModel):
    customer: _Customer
    campaign: _Campaign | None = None
    segments: _Segments | None = None
    metrics: _Metrics = Field(default_factory=_Metrics)


class _Batch(_CamelModel):
    results: tuple[_Row, ...] = ()


class _Token(Model):
    access_token: str
    expires_in: int


class GoogleAdsSource:
    platform = Platform.GOOGLE_ADS

    def __init__(self, config: GoogleAdsConfig, http: Http) -> None:
        self._config = config
        self._http = http
        self._token: str | None = None
        self._token_valid_until = datetime.min.replace(tzinfo=UTC)
        self._token_lock = anyio.Lock()

    async def account_info(self, account: AdAccount) -> AccountInfo:
        batches, _ = await self._search(account, _CUSTOMER_QUERY)
        rows = [row for batch in batches for row in batch.results]
        if not rows:
            raise ResponseShapeError(SOURCE, f"{account}: the customer query returned no row")
        customer = rows[0].customer
        return AccountInfo(
            currency=customer.currency_code,
            timezone=customer.time_zone,
            name=customer.descriptive_name,
        )

    async def campaign_days(self, account: AdAccount, window: DateWindow) -> Fetch:
        query = _CAMPAIGN_QUERY.format(start=window.start.isoformat(), end=window.end.isoformat())
        batches, page = await self._search(account, query)
        rows = tuple(_campaign_day(account, row) for batch in batches for row in batch.results)
        return Fetch(rows=rows, pages=(page,))

    async def _search(self, account: AdAccount, query: str) -> tuple[list[_Batch], RawPage]:
        url = (
            f"{self._config.base_url}/{self._config.api_version}"
            f"/customers/{account.account_id}/googleAds:searchStream"
        )

        async def send() -> tuple[httpx.Request, httpx.Response, list[JsonValue]]:
            token, fresh = await self._access_token()
            request = self._http.client.build_request(
                "POST", url, json={"query": query}, headers=self._headers(token)
            )
            response = await send_request(SOURCE, self._http.client, request)
            if response.status_code == 401:
                self._forget(token)
                if not fresh:
                    # A cached token can be revoked before it expires: refresh it and try again.
                    raise ConnectorError(
                        SOURCE,
                        "the cached access token was refused",
                        transient=True,
                        retry_after_s=0.0,
                    )
            return request, response, self._checked_body(response)

        request, response, body = await self._http.call(SOURCE, send)
        try:
            batches = [_Batch.model_validate(item) for item in body]
        except ValidationError as e:
            raise ResponseShapeError(SOURCE, f"{account}: unexpected search stream: {e}") from e
        page = raw_page(request, response, body, self._http.now())
        # The query travels in the request body, not the URL; keep it with the page.
        return batches, dataclasses.replace(page, params={"query": query})

    def _headers(self, token: str) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {token}"}
        if self._config.login_customer_id:
            headers["login-customer-id"] = self._config.login_customer_id
        if self._config.developer_token:
            headers["developer-token"] = self._config.developer_token
        return headers

    def _checked_body(self, response: httpx.Response) -> list[JsonValue]:
        if response.status_code == 200:
            body = decode_json(SOURCE, response)
            if not isinstance(body, list):
                raise ResponseShapeError(SOURCE, "a search stream answers with a JSON array")
            # A stream that fails part-way ends with an error object instead of a batch.
            for item in body:
                if isinstance(item, dict) and "error" in item:
                    raise _api_error(item, 500, None)
            return body
        try:
            error_body = decode_json(SOURCE, response)
        except ResponseShapeError:
            error_body = None
        raise _api_error(error_body, response.status_code, retry_after_s(response))

    def _forget(self, token: str) -> None:
        # Only this token: another request may already have refreshed it.
        if self._token == token:
            self._token = None

    async def _access_token(self) -> tuple[str, bool]:
        """A valid access token, and whether it was just issued."""
        async with self._token_lock:
            now = self._http.now()
            if self._token and now < self._token_valid_until:
                return self._token, False
            request = self._http.client.build_request(
                "POST",
                self._config.token_url,
                data={
                    "grant_type": "refresh_token",
                    "client_id": self._config.client_id,
                    "client_secret": self._config.client_secret,
                    "refresh_token": self._config.refresh_token,
                },
            )
            response = await send_request(SOURCE, self._http.client, request)
            if response.status_code == 200:
                try:
                    token = _Token.model_validate(decode_json(SOURCE, response))
                except ValidationError as e:
                    raise ResponseShapeError(SOURCE, f"unexpected token response: {e}") from e
                self._token = token.access_token
                self._token_valid_until = now + timedelta(seconds=token.expires_in) - _TOKEN_MARGIN
                return token.access_token, True
            if is_transient_status(response.status_code):
                raise ConnectorError(
                    SOURCE, f"token refresh got HTTP {response.status_code}", transient=True
                )
            raise AuthError(SOURCE, _token_failure(response))


def _campaign_day(account: AdAccount, row: _Row) -> CampaignDay:
    if row.campaign is None or row.segments is None:
        raise ResponseShapeError(SOURCE, f"{account}: a row has no campaign or date")
    metrics = row.metrics
    extra: dict[str, JsonValue] = {}
    if row.campaign.advertising_channel_type:
        extra["channel"] = row.campaign.advertising_channel_type
    return CampaignDay(
        platform=Platform.GOOGLE_ADS,
        account_id=account.account_id,
        campaign_id=row.campaign.id,
        campaign_name=row.campaign.name,
        day=row.segments.day,
        currency=row.customer.currency_code,
        impressions=metrics.impressions,
        clicks=metrics.clicks,
        spend_micros=metrics.cost_micros,
        conversions=float(metrics.conversions),
        conversion_value_micros=to_micros(metrics.conversions_value),
        extra=extra,
    )


def _api_error(body: JsonValue, status: int, retry_after: float | None) -> ConnectorError:
    message, code, retry_delay = _describe_error(body)
    detail = f"HTTP {status}{f' {code}' if code else ''}: {message}"
    if status in (401, 403):
        return AuthError(SOURCE, detail)
    if status == 429 or code.endswith("RESOURCE_EXHAUSTED"):
        return ConnectorError(
            SOURCE, detail, transient=True, retry_after_s=retry_after or retry_delay
        )
    return ConnectorError(SOURCE, detail, transient=is_transient_status(status))


def _describe_error(body: JsonValue) -> tuple[str, str, float | None]:
    """The message, the first GoogleAdsError code such as quotaError=RESOURCE_EXHAUSTED, and the
    retry delay that quota errors carry."""
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return "no error details in the response", "", None
    message = str(error.get("message") or error.get("status") or "unknown error")
    details = error.get("details")
    for detail in details if isinstance(details, list) else []:
        errors = detail.get("errors") if isinstance(detail, dict) else None
        for item in errors if isinstance(errors, list) else []:
            if not isinstance(item, dict):
                continue
            code = item.get("errorCode")
            name = ",".join(f"{k}={v}" for k, v in code.items()) if isinstance(code, dict) else ""
            return str(item.get("message") or message), name, _retry_delay_s(item)
    return message, str(error.get("status") or ""), None


def _retry_delay_s(item: dict[str, JsonValue]) -> float | None:
    details = item.get("details")
    quota = details.get("quotaErrorDetails") if isinstance(details, dict) else None
    delay = quota.get("retryDelay") if isinstance(quota, dict) else None
    match = _DURATION.fullmatch(delay) if isinstance(delay, str) else None
    return float(match.group(1)) if match else None


def _token_failure(response: httpx.Response) -> str:
    try:
        body = decode_json(SOURCE, response)
    except ResponseShapeError:
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    if error == "invalid_grant":
        return "the refresh token was revoked or has expired; run `adspend auth google-ads` again"
    if error == "invalid_client":
        return "the OAuth client id or secret is wrong"
    return f"token refresh got HTTP {response.status_code} ({error or 'no error code'})"
