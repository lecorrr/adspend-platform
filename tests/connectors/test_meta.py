import json
import math

import httpx
import pytest

from adspend.connectors import meta
from adspend.connectors.http import Http
from adspend.connectors.meta import MetaConfig, MetaSource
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

CONFIG = MetaConfig(FAKE_URL, "v26.0", "meta-token")
WINDOW = trailing_window(AS_OF, 30)
ACCOUNT = make_account(Platform.META, account_id="123")
INSIGHT = {
    "campaign_id": "1",
    "campaign_name": "Prospecting",
    "account_currency": "USD",
    "date_start": "2026-12-01",
    "date_stop": "2026-12-01",
    "spend": "10.50",
}


def _insight_requests(seen: list[httpx.Request]) -> list[httpx.Request]:
    return [request for request in seen if request.url.path.endswith("/insights")]


async def test_account_info_reads_the_ad_account(http: Http, clients: tuple[Client, ...]) -> None:
    account = find_account(clients, "kvitka", Platform.META)

    info = await MetaSource(CONFIG, http).account_info(account)

    assert info == AccountInfo("UAH", "Europe/Kyiv", "Kvitka | Meta")


async def test_insights_map_to_the_landing_contract(
    http: Http, ads: SyntheticAds, clients: tuple[Client, ...]
) -> None:
    account = find_account(clients, "nordic-gear", Platform.META)

    fetch = await MetaSource(CONFIG, http).campaign_days(account, WINDOW)

    expected = ads.results(account, WINDOW, AS_OF)
    rows = {(row.campaign_id, row.day): row for row in fetch.rows}
    assert len(fetch.rows) == len(rows) == len(expected)
    for d in expected:
        row = rows[(d.campaign.campaign_id, d.day)]
        # Link clicks are the unified clicks; all clicks stay in extra.
        assert row.clicks == d.clicks
        assert row.extra["clicks_all"] == int(d.clicks * 1.35)
        assert row.spend_micros == to_cents(d.spend_micros)
        assert row.conversions == float(d.conversions)
        expected_value = to_cents(d.conversion_value_micros) if d.conversions else 0
        assert row.conversion_value_micros == expected_value


async def test_every_cursor_page_is_followed(
    http: Http,
    ads: SyntheticAds,
    clients: tuple[Client, ...],
    seen: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(meta, "_PAGE_SIZE", 50)
    account = find_account(clients, "nordic-gear", Platform.META)
    window = trailing_window(AS_OF, 60)

    fetch = await MetaSource(CONFIG, http).campaign_days(account, window)

    expected = len(ads.results(account, window, AS_OF))
    assert len({(row.campaign_id, row.day) for row in fetch.rows}) == len(fetch.rows) == expected
    assert len(fetch.pages) == len(_insight_requests(seen)) == math.ceil(expected / 50)
    assert all("after" in page.params for page in fetch.pages[1:])


async def test_a_window_meta_finds_too_large_is_split_in_halves(
    http: Http, ads: SyntheticAds, clients: tuple[Client, ...], seen: list[httpx.Request]
) -> None:
    account = find_account(clients, "kvitka", Platform.META)
    window = trailing_window(AS_OF, 120)

    fetch = await MetaSource(CONFIG, http).campaign_days(account, window)

    assert len(fetch.rows) == len(ads.results(account, window, AS_OF))
    asked = [json.loads(r.url.params["time_range"]) for r in _insight_requests(seen)]
    first, second = window.halves()
    assert asked == [
        {"since": str(part.start), "until": str(part.end)} for part in (window, first, second)
    ]


async def test_a_short_throttle_is_waited_out(
    http: Http, clients: tuple[Client, ...], failures: Failures, sleeps: Sleeps
) -> None:
    failures.script.extend(["throttle", "server"])
    account = find_account(clients, "kvitka", Platform.META)

    fetch = await MetaSource(CONFIG, http).campaign_days(account, WINDOW)

    assert fetch.rows
    assert sleeps.waits == [1.0, 2.0]


@pytest.mark.parametrize(
    ("token", "account_id", "error", "message"),
    [
        ("revoked", "1023456789012341", AuthError, "code 190: Invalid OAuth access token"),
        ("meta-token", "999", ConnectorError, "code 100: Object with ID 'act_999' does not exist"),
    ],
)
async def test_errors_that_waiting_cannot_fix_fail_at_once(
    http: Http,
    sleeps: Sleeps,
    token: str,
    account_id: str,
    error: type[ConnectorError],
    message: str,
) -> None:
    source = MetaSource(MetaConfig(FAKE_URL, "v26.0", token), http)

    with pytest.raises(error, match=message) as raised:
        await source.campaign_days(make_account(Platform.META, account_id=account_id), WINDOW)
    assert not raised.value.transient
    assert sleeps.waits == []


async def test_a_long_business_use_case_throttle_fails_with_metas_message() -> None:
    usage = {"123": [{"type": "ads_insights", "estimated_time_to_regain_access": 5}]}
    sleeps = Sleeps()

    def handler(request: httpx.Request) -> httpx.Response:
        body = {"error": {"code": 80000, "message": "There have been too many calls"}}
        return json_response(400, body, headers={"x-business-use-case-usage": json.dumps(usage)})

    async with mock_http(handler, sleeps=sleeps) as http:
        with pytest.raises(
            ConnectorError, match="code 80000: There have been too many calls"
        ) as raised:
            await MetaSource(CONFIG, http).campaign_days(ACCOUNT, WINDOW)
    assert raised.value.retry_after_s == 300
    assert sleeps.waits == []


async def test_a_single_day_that_is_still_too_much_data_fails() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        message = "Please reduce the amount of data you're asking for, then retry your request"
        return json_response(500, {"error": {"code": 1, "message": message}})

    async with mock_http(handler) as http:
        with pytest.raises(
            ConnectorError, match=r"still too much data for 2026-11-29\.\.2026-11-29"
        ):
            await MetaSource(CONFIG, http).campaign_days(ACCOUNT, trailing_window(AS_OF, 4))


async def test_paging_never_sends_the_token_to_another_host() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "fake.test"
        next_url = "https://evil.example/v26.0/act_123/insights?after=x"
        return json_response(200, {"data": [INSIGHT], "paging": {"next": next_url}})

    async with mock_http(handler) as http:
        with pytest.raises(ResponseShapeError, match=r"another host: evil\.example"):
            await MetaSource(CONFIG, http).campaign_days(ACCOUNT, WINDOW)


@pytest.mark.parametrize(
    ("insight", "message"),
    [
        ({**INSIGHT, "date_stop": "2026-12-02"}, "expected one row per day"),
        ({**INSIGHT, "spend": "ten"}, "unexpected insights"),
        ({k: v for k, v in INSIGHT.items() if k != "campaign_id"}, "unexpected insights"),
    ],
)
async def test_an_unexpected_insight_is_a_shape_error(insight: object, message: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response(200, {"data": [insight]})

    async with mock_http(handler) as http:
        with pytest.raises(ResponseShapeError, match=message):
            await MetaSource(CONFIG, http).campaign_days(ACCOUNT, WINDOW)


async def test_a_gateway_page_without_json_is_retried_then_reported() -> None:
    sleeps = Sleeps()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Service Unavailable")

    async with mock_http(handler, sleeps=sleeps) as http:
        with pytest.raises(ConnectorError, match="HTTP 503 without a JSON body"):
            await MetaSource(CONFIG, http).campaign_days(ACCOUNT, WINDOW)
    assert sleeps.waits == [1.0, 2.0]


async def test_an_account_without_a_currency_is_a_shape_error() -> None:
    async with mock_http(lambda _: json_response(200, {"id": "act_123"})) as http:
        with pytest.raises(ResponseShapeError, match="unexpected account"):
            await MetaSource(CONFIG, http).account_info(ACCOUNT)


async def test_an_unreadable_usage_header_falls_back_to_backoff() -> None:
    sleeps = Sleeps()
    answers = iter(
        [
            json_response(
                400,
                {"error": {"code": 17, "message": "User request limit reached"}},
                headers={"x-business-use-case-usage": "not json"},
            ),
            json_response(200, {"data": [INSIGHT]}),
        ]
    )

    async with mock_http(lambda _: next(answers), sleeps=sleeps) as http:
        fetch = await MetaSource(CONFIG, http).campaign_days(ACCOUNT, WINDOW)

    assert len(fetch.rows) == 1
    assert sleeps.waits == [1.0]
