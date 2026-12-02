import json

import httpx
import pytest

from adspend.connectors import tiktok
from adspend.connectors.http import Http
from adspend.connectors.tiktok import TikTokConfig, TikTokSource
from adspend.core.dates import trailing_window
from adspend.core.errors import AuthError, ConnectorError, ResponseShapeError
from adspend.core.models import AccountInfo, Client
from adspend.core.platforms import Platform
from adspend.fakeads import Failures
from adspend.synthetic import SyntheticAds
from tests.support import (
    AS_OF,
    FAKE_URL,
    Sleeps,
    find_account,
    json_response,
    make_account,
    mock_http,
    to_cents,
)

CONFIG = TikTokConfig(FAKE_URL, "tiktok-token")
ACCOUNT = make_account(Platform.TIKTOK, account_id="7301")
METRICS = {
    "campaign_name": "Spark Ads",
    "spend": "12.50",
    "impressions": "1000",
    "clicks": "12",
    "complete_payment": "2",
    "total_complete_payment_rate": "80.00",
}


def _report(metrics: dict[str, str], day: str = "2026-12-01 00:00:00") -> dict[str, object]:
    item = {"dimensions": {"campaign_id": "17001", "stat_time_day": day}, "metrics": metrics}
    page_info = {"page": 1, "page_size": 1000, "total_number": 1, "total_page": 1}
    return {"code": 0, "message": "OK", "data": {"list": [item], "page_info": page_info}}


def _report_requests(seen: list[httpx.Request]) -> list[httpx.Request]:
    return [request for request in seen if request.url.path.endswith("/report/integrated/get/")]


async def test_account_info_reads_the_advertiser(http: Http, clients: tuple[Client, ...]) -> None:
    account = find_account(clients, "demo-store", Platform.TIKTOK)

    info = await TikTokSource(CONFIG, http).account_info(account)

    assert info == AccountInfo("USD", "America/New_York", "Demo Store | TikTok")


async def test_an_advertiser_the_token_cannot_see_is_an_auth_error(http: Http) -> None:
    with pytest.raises(AuthError, match="no access to this advertiser"):
        await TikTokSource(CONFIG, http).account_info(ACCOUNT)


async def test_a_long_window_is_fetched_in_30_day_reports(
    http: Http, ads: SyntheticAds, clients: tuple[Client, ...], seen: list[httpx.Request]
) -> None:
    account = find_account(clients, "demo-store", Platform.TIKTOK)
    window = trailing_window(AS_OF, 75)

    fetch = await TikTokSource(CONFIG, http).campaign_days(account, window)

    expected = ads.results(account, window, AS_OF)
    rows = {(row.campaign_id, row.day): row for row in fetch.rows}
    assert len(fetch.rows) == len(rows) == len(expected)
    for d in expected:
        row = rows[(d.campaign.campaign_id, d.day)]
        assert row.spend_micros == to_cents(d.spend_micros)
        assert (row.impressions, row.clicks, row.currency) == (d.impressions, d.clicks, "USD")
        # Reach campaigns report "-" for purchases, which reads as zero.
        assert row.conversions == float(d.conversions)
        assert row.conversion_value_micros == to_cents(d.conversion_value_micros)
    asked = [(r.url.params["start_date"], r.url.params["end_date"]) for r in _report_requests(seen)]
    assert asked == [(str(p.start), str(p.end)) for p in window.split(30)]


async def test_the_accounts_own_conversion_metrics_are_requested_once(
    http: Http, ads: SyntheticAds, clients: tuple[Client, ...], seen: list[httpx.Request]
) -> None:
    account = find_account(clients, "nordic-gear", Platform.TIKTOK)
    window = trailing_window(AS_OF, 7)

    fetch = await TikTokSource(CONFIG, http).campaign_days(account, window)

    (request,) = _report_requests(seen)
    assert json.loads(request.url.params["metrics"]) == [
        "campaign_name",
        "spend",
        "impressions",
        "clicks",
        "conversion",
    ]
    assert request.headers["access-token"] == "tiktok-token"
    expected = {(d.campaign.campaign_id, d.day): d for d in ads.results(account, window, AS_OF)}
    assert {(row.campaign_id, row.day): row.conversions for row in fetch.rows} == {
        key: float(d.conversions) for key, d in expected.items()
    }
    assert all(row.conversion_value_micros == 0 for row in fetch.rows)


async def test_every_page_of_a_report_is_read(
    http: Http,
    ads: SyntheticAds,
    clients: tuple[Client, ...],
    seen: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tiktok, "_PAGE_SIZE", 7)
    account = find_account(clients, "demo-store", Platform.TIKTOK)
    window = trailing_window(AS_OF, 10)

    fetch = await TikTokSource(CONFIG, http).campaign_days(account, window)

    expected = len(ads.results(account, window, AS_OF))
    assert len({(row.campaign_id, row.day) for row in fetch.rows}) == expected
    assert [r.url.params["page"] for r in _report_requests(seen)] == [
        str(n) for n in range(1, -(-expected // 7) + 1)
    ]


async def test_rate_limits_and_system_errors_are_retried(
    http: Http, clients: tuple[Client, ...], failures: Failures, sleeps: Sleeps
) -> None:
    failures.script.extend(["throttle", "server"])
    account = find_account(clients, "demo-store", Platform.TIKTOK)

    fetch = await TikTokSource(CONFIG, http).campaign_days(account, trailing_window(AS_OF, 7))

    assert fetch.rows
    assert sleeps.waits == [1.0, 2.0]


async def test_a_revoked_token_fails_without_retrying(
    http: Http, clients: tuple[Client, ...], sleeps: Sleeps
) -> None:
    source = TikTokSource(TikTokConfig(FAKE_URL, "revoked"), http)
    account = find_account(clients, "demo-store", Platform.TIKTOK)

    with pytest.raises(AuthError, match="code 40105"):
        await source.campaign_days(account, trailing_window(AS_OF, 7))
    assert sleeps.waits == []


@pytest.mark.parametrize(
    ("response", "error", "transient"),
    [
        (httpx.Response(500, text="oops"), "HTTP 500 from /open_api", True),
        (httpx.Response(403, text="denied"), "HTTP 403 from /open_api", False),
        (json_response(200, {"code": 40002, "message": "Invalid metrics"}), "code 40002", False),
    ],
)
async def test_http_and_envelope_failures_are_classified(
    response: httpx.Response, error: str, transient: bool
) -> None:
    async with mock_http(lambda _: response) as http:
        with pytest.raises(ConnectorError, match=error) as raised:
            await TikTokSource(CONFIG, http).campaign_days(ACCOUNT, trailing_window(AS_OF, 7))
    assert raised.value.transient is transient


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (_report({k: v for k, v in METRICS.items() if k != "clicks"}), "metric clicks is missing"),
        (_report({**METRICS, "clicks": "2.5"}), "clicks is not a whole number"),
        (_report({**METRICS, "spend": "-"}), "spend is not a number"),
        (_report({**METRICS, "spend": "Infinity"}), "spend is not finite"),
        (
            _report({k: v for k, v in METRICS.items() if k != "complete_payment"}),
            "metric complete_payment is missing",
        ),
        (
            _report({k: v for k, v in METRICS.items() if k != "campaign_name"}),
            "metric campaign_name",
        ),
        (_report(METRICS, day="yesterday"), "unexpected dimensions"),
        ({"code": 0, "message": "OK"}, "a successful response without data"),
        ({"message": "no code"}, "unexpected response envelope"),
    ],
)
async def test_an_unexpected_report_is_a_shape_error(body: object, message: str) -> None:
    async with mock_http(lambda _: json_response(200, body)) as http:
        with pytest.raises(ResponseShapeError, match=message):
            await TikTokSource(CONFIG, http).campaign_days(ACCOUNT, trailing_window(AS_OF, 7))


async def test_a_report_with_every_metric_present_maps_cleanly() -> None:
    async with mock_http(lambda _: json_response(200, _report(METRICS))) as http:
        fetch = await TikTokSource(CONFIG, http).campaign_days(ACCOUNT, trailing_window(AS_OF, 7))

    (row,) = fetch.rows
    assert (row.campaign_id, str(row.day), row.campaign_name) == (
        "17001",
        "2026-12-01",
        "Spark Ads",
    )
    assert (row.spend_micros, row.conversions, row.conversion_value_micros) == (
        12_500_000,
        2.0,
        80_000_000,
    )


async def test_advertiser_info_of_the_wrong_shape_is_a_shape_error() -> None:
    body = {"code": 0, "message": "OK", "data": {"list": [{"name": "no currency"}]}}

    async with mock_http(lambda _: json_response(200, body)) as http:
        with pytest.raises(ResponseShapeError, match="unexpected advertiser info"):
            await TikTokSource(CONFIG, http).account_info(ACCOUNT)


async def test_a_report_of_the_wrong_shape_is_a_shape_error() -> None:
    page_info = {"page": 1, "total_page": 1}
    body = {
        "code": 0,
        "message": "OK",
        "data": {"list": [{"dimensions": {}}], "page_info": page_info},
    }

    async with mock_http(lambda _: json_response(200, body)) as http:
        with pytest.raises(ResponseShapeError, match="unexpected report"):
            await TikTokSource(CONFIG, http).campaign_days(ACCOUNT, trailing_window(AS_OF, 7))
