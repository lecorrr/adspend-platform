from dataclasses import replace

import httpx
import pytest

from adspend.connectors.google_ads import GoogleAdsConfig, GoogleAdsSource
from adspend.connectors.http import Http
from adspend.core.dates import trailing_window
from adspend.core.errors import AuthError, ConnectorError, ResponseShapeError
from adspend.core.models import AccountInfo, Client
from adspend.core.platforms import Platform
from adspend.fakeads import Failures
from adspend.synthetic import SyntheticAds
from tests.support import (
    AS_OF,
    FAKE_URL,
    Clock,
    Sleeps,
    find_account,
    json_response,
    make_account,
    mock_http,
)

CONFIG = GoogleAdsConfig(
    base_url=FAKE_URL,
    api_version="v26",
    token_url=f"{FAKE_URL}/token",
    client_id="client",
    client_secret="secret",
    refresh_token="refresh",
    login_customer_id="9998887777",
)
WINDOW = trailing_window(AS_OF, 30)
ACCOUNT = make_account(Platform.GOOGLE_ADS, account_id="1112223333")
ROW = {
    "customer": {"currencyCode": "USD"},
    "campaign": {"id": "1", "name": "Search"},
    "segments": {"date": "2026-12-01"},
    "metrics": {"costMicros": "1500000", "impressions": "100"},
}


def _token(request: httpx.Request, access_token: str = "token") -> httpx.Response:
    assert request.url.path == "/token"
    return json_response(200, {"access_token": access_token, "expires_in": 3599})


async def test_account_info_reads_the_customer(http: Http, clients: tuple[Client, ...]) -> None:
    account = find_account(clients, "nordic-gear", Platform.GOOGLE_ADS)

    info = await GoogleAdsSource(CONFIG, http).account_info(account)

    assert info == AccountInfo("EUR", "Europe/Warsaw", "Nordic Gear | Google Ads")


async def test_campaign_days_carry_the_platforms_numbers_exactly(
    http: Http, ads: SyntheticAds, clients: tuple[Client, ...]
) -> None:
    account = find_account(clients, "kvitka", Platform.GOOGLE_ADS)

    fetch = await GoogleAdsSource(CONFIG, http).campaign_days(account, WINDOW)

    expected = ads.results(account, WINDOW, AS_OF)
    rows = {(row.campaign_id, row.day): row for row in fetch.rows}
    assert len(fetch.rows) == len(rows) == len(expected)
    for d in expected:
        row = rows[(d.campaign.campaign_id, d.day)]
        assert (row.impressions, row.clicks, row.spend_micros) == (
            d.impressions,
            d.clicks,
            d.spend_micros,
        )
        assert row.conversions == float(d.conversions)
        assert row.conversion_value_micros == d.conversion_value_micros
        assert (row.campaign_name, row.currency) == (d.campaign.name, "UAH")
        assert row.extra == {"channel": d.campaign.channel}
    (page,) = fetch.pages
    assert "segments.date BETWEEN '2026-11-03' AND '2026-12-02'" in page.params["query"]


async def test_requests_go_through_the_manager_account_with_a_bearer_token(
    http: Http, clients: tuple[Client, ...], seen: list[httpx.Request]
) -> None:
    account = find_account(clients, "kvitka", Platform.GOOGLE_ADS)

    await GoogleAdsSource(CONFIG, http).account_info(account)

    token, search = seen
    assert token.url.path == "/token"
    assert search.url.path == "/v26/customers/5551230001/googleAds:searchStream"
    assert search.headers["login-customer-id"] == "9998887777"
    assert search.headers["authorization"].startswith("Bearer fake-google-access-")
    assert "developer-token" not in search.headers


async def test_the_access_token_is_reused_until_shortly_before_it_expires(
    http: Http, clients: tuple[Client, ...], seen: list[httpx.Request], clock: Clock
) -> None:
    source = GoogleAdsSource(CONFIG, http)
    account = find_account(clients, "kvitka", Platform.GOOGLE_ADS)

    def token_requests() -> int:
        return sum(request.url.path == "/token" for request in seen)

    await source.account_info(account)
    await source.account_info(account)
    clock.advance(seconds=3599 - 60 - 1)
    await source.account_info(account)
    assert token_requests() == 1
    clock.advance(seconds=2)
    await source.account_info(account)
    assert token_requests() == 2


async def test_a_revoked_refresh_token_says_how_to_get_a_new_one(
    http: Http, clients: tuple[Client, ...]
) -> None:
    source = GoogleAdsSource(replace(CONFIG, refresh_token="revoked"), http)

    with pytest.raises(AuthError, match="run `adspend auth google-ads` again"):
        await source.account_info(find_account(clients, "kvitka", Platform.GOOGLE_ADS))


async def test_an_account_the_user_cannot_reach_fails_without_retrying(
    http: Http, sleeps: Sleeps
) -> None:
    with pytest.raises(AuthError, match="HTTP 403 authorizationError=USER_PERMISSION_DENIED"):
        await GoogleAdsSource(CONFIG, http).campaign_days(ACCOUNT, WINDOW)
    assert sleeps.waits == []


async def test_throttling_waits_as_long_as_google_asks_and_server_errors_back_off(
    http: Http, clients: tuple[Client, ...], failures: Failures, sleeps: Sleeps
) -> None:
    failures.script.extend(["server", "throttle"])
    account = find_account(clients, "kvitka", Platform.GOOGLE_ADS)

    fetch = await GoogleAdsSource(CONFIG, http).campaign_days(account, WINDOW)

    assert fetch.rows
    # The 503 backs off 1 s; the second retry would back off 2 s, but the quota error asks for 1 s.
    assert sleeps.waits == [1.0, 1.0]


async def test_a_refused_cached_token_is_refreshed_and_the_call_repeated() -> None:
    tokens = iter(["old", "new"])
    refused = {"Bearer old": False}
    used: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            return _token(request, next(tokens))
        used.append(request.headers["authorization"])
        if refused.get(request.headers["authorization"]):
            return json_response(401, {"error": {"code": 401, "status": "UNAUTHENTICATED"}})
        return json_response(200, [{"results": [{"customer": {"currencyCode": "USD"}}]}])

    async with mock_http(handler) as http:
        source = GoogleAdsSource(CONFIG, http)
        await source.account_info(ACCOUNT)
        refused["Bearer old"] = True
        info = await source.account_info(ACCOUNT)

    assert info.currency == "USD"
    assert used == ["Bearer old", "Bearer old", "Bearer new"]


async def test_a_refused_fresh_token_is_an_auth_error_without_a_loop() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        if request.url.path == "/token":
            return _token(request)
        return json_response(
            401,
            {"error": {"code": 401, "message": "Request had invalid authentication credentials."}},
        )

    async with mock_http(handler) as http:
        with pytest.raises(AuthError, match="HTTP 401: Request had invalid authentication"):
            await GoogleAdsSource(CONFIG, http).account_info(ACCOUNT)
    assert requests.count("/token") == 1


async def test_a_stream_that_fails_part_way_is_fetched_again() -> None:
    streams = iter(
        [
            [
                {"results": [ROW]},
                {"error": {"code": 500, "message": "Internal error encountered."}},
            ],
            [{"results": [ROW]}],
        ]
    )
    sleeps = Sleeps()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            return _token(request)
        return json_response(200, next(streams))

    async with mock_http(handler, sleeps=sleeps) as http:
        fetch = await GoogleAdsSource(CONFIG, http).campaign_days(ACCOUNT, WINDOW)

    assert [row.spend_micros for row in fetch.rows] == [1_500_000]
    assert fetch.rows[0].clicks == 0
    assert sleeps.waits == [1.0]


async def test_an_error_page_without_json_still_reports_the_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            return _token(request)
        return httpx.Response(502, text="<html>Bad Gateway</html>")

    async with mock_http(handler) as http:
        with pytest.raises(ConnectorError, match="HTTP 502: no error details") as raised:
            await GoogleAdsSource(CONFIG, http).campaign_days(ACCOUNT, WINDOW)
    assert raised.value.transient


@pytest.mark.parametrize(
    ("stream", "message"),
    [
        ({"results": [ROW]}, "answers with a JSON array"),
        ([{"results": [{**ROW, "segments": None}]}], "has no campaign or date"),
        ([{"results": [{**ROW, "metrics": {"costMicros": "a lot"}}]}], "unexpected search stream"),
    ],
)
async def test_an_unexpected_stream_is_a_shape_error(stream: object, message: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            return _token(request)
        return json_response(200, stream)

    async with mock_http(handler) as http:
        with pytest.raises(ResponseShapeError, match=message):
            await GoogleAdsSource(CONFIG, http).campaign_days(ACCOUNT, WINDOW)


@pytest.mark.parametrize(
    ("response", "error", "message"),
    [
        (
            json_response(401, {"error": "invalid_client"}),
            AuthError,
            "client id or secret is wrong",
        ),
        (
            json_response(400, {"error": "unauthorized_client"}),
            AuthError,
            r"HTTP 400 \(unauthorized_client\)",
        ),
        (httpx.Response(400, text="nope"), AuthError, r"\(no error code\)"),
        (json_response(200, {"token_type": "Bearer"}), ResponseShapeError, "unexpected token"),
        (httpx.Response(503, text="busy"), ConnectorError, "token refresh got HTTP 503"),
    ],
)
async def test_a_failed_token_refresh_says_why(
    response: httpx.Response, error: type[ConnectorError], message: str
) -> None:
    async with mock_http(lambda _: response) as http:
        with pytest.raises(error, match=message):
            await GoogleAdsSource(CONFIG, http).account_info(ACCOUNT)


async def test_a_customer_query_without_a_row_is_a_shape_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            return _token(request)
        return json_response(200, [{"requestId": "x"}])

    async with mock_http(handler) as http:
        with pytest.raises(ResponseShapeError, match="the customer query returned no row"):
            await GoogleAdsSource(CONFIG, http).account_info(ACCOUNT)


async def test_a_developer_token_is_sent_when_configured() -> None:
    headers: list[httpx.Headers] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            return _token(request)
        headers.append(request.headers)
        return json_response(200, [{"results": [{"customer": {"currencyCode": "USD"}}]}])

    config = replace(CONFIG, developer_token="dev-token", login_customer_id=None)
    async with mock_http(handler) as http:
        await GoogleAdsSource(config, http).account_info(ACCOUNT)

    assert headers[0]["developer-token"] == "dev-token"
    assert "login-customer-id" not in headers[0]
