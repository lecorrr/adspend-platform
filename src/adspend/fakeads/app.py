"""The fake platforms' HTTP API.

It accepts any non-empty credential except the ones named "revoked" or "invalid", which it
rejects the way each platform does, so the connectors' error paths can be exercised too.
"""

import base64
import itertools
import json
import math
import random
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from starlette.datastructures import QueryParams

from adspend.core.dates import DateWindow
from adspend.core.models import AdAccount
from adspend.core.platforms import Platform
from adspend.fakeads import formats
from adspend.synthetic import SyntheticAds

GOOGLE_ACCESS_PREFIX = "fake-google-access-"
# Above this many days Meta refuses an insights request, so the connector has to split it.
META_MAX_DAYS = 92
_TIKTOK_MAX_DAYS = 30
_TIKTOK_MAX_PAGE_SIZE = 1000
_REJECTED = frozenset({"", "revoked", "invalid"})
_FROM = re.compile(r"\bFROM\s+(\w+)")
_BETWEEN = re.compile(r"segments\.date BETWEEN '(\d{4}-\d{2}-\d{2})' AND '(\d{4}-\d{2}-\d{2})'")
_KINDS = frozenset({"ok", "throttle", "server"})


@dataclass
class Failures:
    """Injected failures: a script for the next data requests first, then a random rate."""

    rate: float = 0.0
    seed: int = 0
    script: list[str] = field(default_factory=list)
    _rng: random.Random = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if not 0.0 <= self.rate <= 1.0:
            raise ValueError(f"the failure rate is a probability, got {self.rate}")
        unknown = set(self.script) - _KINDS
        if unknown:
            raise ValueError(f"unknown failure kinds {sorted(unknown)}; use {sorted(_KINDS)}")
        self._rng = random.Random(self.seed)

    def next(self) -> str | None:
        if self.script:
            kind = self.script.pop(0)
            return None if kind == "ok" else kind
        return "throttle" if self._rng.random() < self.rate else None


@dataclass
class _Fake:
    ads: SyntheticAds
    today: Callable[[], date]
    failures: Failures
    issued: Iterator[int] = field(default_factory=lambda: itertools.count(1))


@dataclass(frozen=True)
class _TikTokQuery:
    metrics: list[str]
    window: DateWindow
    page: int
    page_size: int


def create_app(
    ads: SyntheticAds,
    *,
    as_of: Callable[[], date] | None = None,
    failures: Failures | None = None,
) -> FastAPI:
    app = FastAPI(title="Fake ad platforms", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.fake = _Fake(
        ads=ads,
        today=as_of or (lambda: datetime.now(tz=UTC).date()),
        failures=failures or Failures(),
    )
    routes: tuple[tuple[str, str, Callable[..., Any]], ...] = (
        ("GET", "/health", _health),
        ("POST", "/token", _google_token),
        ("POST", "/{version}/customers/{customer_id}/googleAds:searchStream", _google_search),
        ("GET", "/{version}/act_{account_id}/insights", _meta_insights),
        ("GET", "/{version}/act_{account_id}", _meta_account),
        ("GET", "/open_api/v1.3/report/integrated/get/", _tiktok_report),
        ("GET", "/open_api/v1.3/advertiser/info/", _tiktok_advertisers),
        ("GET", "/NBUStatService/v1/statdirectory/exchange", _nbu),
    )
    for method, path, endpoint in routes:
        app.add_api_route(path, endpoint, methods=[method])
    return app


def _fake(request: Request) -> _Fake:
    fake: _Fake = request.app.state.fake
    return fake


async def _health() -> dict[str, str]:
    return {"status": "ok"}


async def _google_token(request: Request) -> JSONResponse:
    form = parse_qs((await request.body()).decode())
    if form.get("grant_type") != ["refresh_token"]:
        return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)
    if form.get("refresh_token", [""])[0] in _REJECTED:
        return JSONResponse(
            {"error": "invalid_grant", "error_description": "Token has been expired or revoked."},
            status_code=400,
        )
    return JSONResponse(
        {
            "access_token": f"{GOOGLE_ACCESS_PREFIX}{next(_fake(request).issued)}",
            "expires_in": 3599,
            "scope": "https://www.googleapis.com/auth/adwords",
            "token_type": "Bearer",
        }
    )


async def _google_search(customer_id: str, request: Request) -> Response:
    fake = _fake(request)
    if not request.headers.get("authorization", "").startswith(f"Bearer {GOOGLE_ACCESS_PREFIX}"):
        return _google_error(401, "UNAUTHENTICATED", "authenticationError", "OAUTH_TOKEN_INVALID")
    if (kind := fake.failures.next()) is not None:
        return _google_failure(kind)
    account = fake.ads.account(Platform.GOOGLE_ADS, customer_id)
    if account is None:
        return _google_error(
            403, "PERMISSION_DENIED", "authorizationError", "USER_PERMISSION_DENIED"
        )
    query = str((await request.json()).get("query", ""))
    resource = _FROM.search(query)
    if resource and resource[1] == "customer":
        return JSONResponse(formats.google_customer(account))
    between = _BETWEEN.search(query)
    if not (resource and resource[1] == "campaign" and between):
        return _google_error(400, "INVALID_ARGUMENT", "queryError", "UNEXPECTED_INPUT")
    window = DateWindow(date.fromisoformat(between[1]), date.fromisoformat(between[2]))
    days = fake.ads.results(account, window, fake.today())
    return JSONResponse(formats.google_batches(account, days))


async def _meta_insights(account_id: str, request: Request) -> Response:
    fake = _fake(request)
    found = _find_meta_account(fake, account_id, request)
    if isinstance(found, JSONResponse):
        return found
    if (kind := fake.failures.next()) is not None:
        return _meta_failure(kind)
    parsed = _meta_query(request.query_params)
    if isinstance(parsed, JSONResponse):
        return parsed
    window, limit, offset = parsed
    rows = [
        formats.meta_insight(found, d)
        for d in formats.ordered(fake.ads.results(found, window, fake.today()))
    ]
    page = rows[offset : offset + limit]
    paging: dict[str, object] = {
        "cursors": {"before": _cursor(offset), "after": _cursor(offset + len(page))}
    }
    if offset + limit < len(rows):
        paging["next"] = str(request.url.include_query_params(after=_cursor(offset + limit)))
    usage = {
        account_id: [
            {"type": "ads_insights", "call_count": 1, "estimated_time_to_regain_access": 0}
        ]
    }
    return JSONResponse(
        {"data": page, "paging": paging}, headers={"x-business-use-case-usage": json.dumps(usage)}
    )


def _meta_query(params: QueryParams) -> tuple[DateWindow, int, int] | JSONResponse:
    if params.get("level") != "campaign" or params.get("time_increment") != "1":
        return _meta_error(100, "This fake serves campaign insights by day only")
    try:
        time_range = json.loads(params["time_range"])
        window = DateWindow(
            date.fromisoformat(time_range["since"]), date.fromisoformat(time_range["until"])
        )
        limit = min(int(params.get("limit", "25")), 500)
        offset = _offset(params.get("after"))
    except (KeyError, TypeError, ValueError) as e:
        return _meta_error(100, f"Invalid parameter: {e}")
    if window.days > META_MAX_DAYS:
        return _meta_error(
            1, "Please reduce the amount of data you're asking for, then retry your request"
        )
    return window, limit, offset


async def _meta_account(account_id: str, request: Request) -> Response:
    found = _find_meta_account(_fake(request), account_id, request)
    if isinstance(found, JSONResponse):
        return found
    return JSONResponse(formats.meta_account(found))


def _find_meta_account(fake: _Fake, account_id: str, request: Request) -> AdAccount | JSONResponse:
    token = request.headers.get("authorization", "").removeprefix("Bearer ")
    if token in _REJECTED:
        return _meta_error(190, "Invalid OAuth access token - Cannot parse access token")
    account = fake.ads.account(Platform.META, account_id)
    if account is None:
        return _meta_error(100, f"Object with ID 'act_{account_id}' does not exist")
    return account


async def _tiktok_report(request: Request) -> Response:
    fake = _fake(request)
    if request.headers.get("access-token", "") in _REJECTED:
        return _tiktok(40105, "Access token is incorrect or has been revoked.")
    if (kind := fake.failures.next()) is not None:
        return _tiktok_failure(kind)
    params = request.query_params
    account = fake.ads.account(Platform.TIKTOK, params.get("advertiser_id", ""))
    if account is None:
        return _tiktok(40001, f"No permission to operate advertiser {params.get('advertiser_id')}")
    query = _tiktok_query(params)
    if isinstance(query, str):
        return _tiktok(40002, query)
    items = [
        formats.tiktok_item(d, query.metrics, account.conversions)
        for d in formats.ordered(fake.ads.results(account, query.window, fake.today()))
    ]
    page_info = {
        "page": query.page,
        "page_size": query.page_size,
        "total_number": len(items),
        "total_page": math.ceil(len(items) / query.page_size),
    }
    chunk = items[(query.page - 1) * query.page_size : query.page * query.page_size]
    return _tiktok(0, "OK", {"list": chunk, "page_info": page_info})


def _tiktok_query(params: QueryParams) -> _TikTokQuery | str:
    """The report request's parameters, or why TikTok would refuse it."""
    try:
        dimensions = json.loads(params["dimensions"])
        metrics = json.loads(params["metrics"])
        query = _TikTokQuery(
            metrics=metrics,
            window=DateWindow(
                date.fromisoformat(params["start_date"]), date.fromisoformat(params["end_date"])
            ),
            page=int(params.get("page", "1")),
            page_size=int(params.get("page_size", "10")),
        )
    except (KeyError, ValueError) as e:
        return f"Invalid parameters: {e}"
    problems = (
        (
            params.get("report_type") != "BASIC" or params.get("data_level") != "AUCTION_CAMPAIGN",
            "This fake serves the BASIC report at AUCTION_CAMPAIGN level only",
        ),
        (
            dimensions != ["campaign_id", "stat_time_day"],
            "This fake breaks the report down by campaign_id and stat_time_day only",
        ),
        (
            not isinstance(metrics, list)
            or not all(isinstance(m, str) and m in formats.TIKTOK_METRICS for m in metrics),
            f"Invalid metrics: {metrics}",
        ),
        (
            query.window.days > _TIKTOK_MAX_DAYS,
            "The time range cannot exceed 30 days for a daily breakdown",
        ),
        (
            query.page < 1 or not 1 <= query.page_size <= _TIKTOK_MAX_PAGE_SIZE,
            "page must be positive and page_size between 1 and 1000",
        ),
    )
    return next((message for failed, message in problems if failed), query)


async def _tiktok_advertisers(request: Request) -> Response:
    fake = _fake(request)
    if request.headers.get("access-token", "") in _REJECTED:
        return _tiktok(40105, "Access token is incorrect or has been revoked.")
    try:
        ids = json.loads(request.query_params["advertiser_ids"])
    except (KeyError, ValueError) as e:
        return _tiktok(40002, f"Invalid parameters: {e}")
    if not isinstance(ids, list):
        return _tiktok(40002, "advertiser_ids must be a list")
    found = [fake.ads.account(Platform.TIKTOK, str(advertiser_id)) for advertiser_id in ids]
    # Like TikTok, advertisers the token cannot see are left out rather than reported.
    listed = [formats.tiktok_advertiser(account) for account in found if account is not None]
    return _tiktok(0, "OK", {"list": listed})


async def _nbu(request: Request) -> Response:
    fake = _fake(request)
    if fake.failures.next() is not None:
        return PlainTextResponse("Service Unavailable", status_code=503)
    if "json" not in request.query_params:
        return PlainTextResponse("This fake answers JSON only; add &json", status_code=400)
    try:
        day = datetime.strptime(request.query_params["date"], "%Y%m%d").replace(tzinfo=UTC).date()
    except (KeyError, ValueError):
        return PlainTextResponse("date must be YYYYMMDD", status_code=400)
    return JSONResponse(formats.nbu_rates(fake.ads, day))


def _cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(str(offset).encode()).decode()


def _offset(cursor: str | None) -> int:
    return int(base64.urlsafe_b64decode(cursor.encode()).decode()) if cursor else 0


def _google_error(status: int, state: str, kind: str, code: str) -> JSONResponse:
    failure = {
        "@type": "type.googleapis.com/google.ads.googleads.v26.errors.GoogleAdsFailure",
        "errors": [{"errorCode": {kind: code}, "message": f"Fake {kind}: {code}"}],
        "requestId": "fake",
    }
    error = {"code": status, "message": f"Fake {state}", "status": state, "details": [failure]}
    return JSONResponse({"error": error}, status_code=status)


def _google_failure(kind: str) -> JSONResponse:
    if kind == "throttle":
        failure = {
            "@type": "type.googleapis.com/google.ads.googleads.v26.errors.GoogleAdsFailure",
            "errors": [
                {
                    "errorCode": {"quotaError": "RESOURCE_EXHAUSTED"},
                    "message": "Too many requests. Retry in 1 seconds.",
                    "details": {"quotaErrorDetails": {"rateScope": "ACCOUNT", "retryDelay": "1s"}},
                }
            ],
        }
        error = {
            "code": 429,
            "message": "Resource has been exhausted",
            "status": "RESOURCE_EXHAUSTED",
            "details": [failure],
        }
        return JSONResponse({"error": error}, status_code=429)
    error = {
        "code": 503,
        "message": "The service is currently unavailable.",
        "status": "UNAVAILABLE",
    }
    return JSONResponse({"error": error}, status_code=503)


def _meta_error(code: int, message: str, status: int = 400) -> JSONResponse:
    error = {"message": message, "type": "OAuthException", "code": code, "fbtrace_id": "fake"}
    return JSONResponse({"error": error}, status_code=status)


def _meta_failure(kind: str) -> JSONResponse:
    if kind == "throttle":
        return _meta_error(17, "User request limit reached")
    return _meta_error(2, "An unexpected error has occurred. Please retry your request later.", 500)


def _tiktok(code: int, message: str, data: dict[str, object] | None = None) -> JSONResponse:
    body: dict[str, object] = {"code": code, "message": message, "request_id": "fake"}
    if data is not None:
        body["data"] = data
    return JSONResponse(body)


def _tiktok_failure(kind: str) -> JSONResponse:
    if kind == "throttle":
        return _tiktok(40100, "Too many requests. Please retry in some time.")
    return _tiktok(50000, "System error")
