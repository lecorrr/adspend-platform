import json
from datetime import date
from decimal import Decimal
from typing import Any, cast

import httpx
import pytest

from adspend import wiring
from adspend.connectors.app import AppApi, google_identity_tokens, static_token
from adspend.connectors.http import Http
from adspend.core.errors import AuthError, ConfigError, ConnectorError, ResponseShapeError
from adspend.core.models import Budget
from adspend.core.pacing import PacingRow, PacingStatus, pacing_document
from adspend.core.platforms import Platform
from adspend.settings import Settings
from tests.support import FakeApp, Sleeps, json_response, mock_http

APP = "https://adspend-web.example.run.app"
CLIENTS = {
    "clients": [
        {
            "id": "kvitka",
            "name": "Kvitka Flowers",
            "accounts": [
                {
                    "platform": "google_ads",
                    "account_id": "555-123-0001",
                    "name": "Kvitka | Google Ads",
                    "currency": "UAH",
                    "timezone": "Europe/Kyiv",
                    "lookback_days": None,
                    "conversions": None,
                },
                {
                    "platform": "meta",
                    "account_id": "1023456789012341",
                    "name": "Kvitka | Meta",
                    "currency": "UAH",
                    "timezone": "Europe/Kyiv",
                    "lookback_days": 14,
                    "conversions": {"count": ["lead"], "value": []},
                },
            ],
        }
    ]
}
ROW = PacingRow(
    client_id="kvitka",
    month=date(2026, 12, 1),
    through_day=date(2026, 12, 2),
    days_elapsed=2,
    days_in_month=31,
    budget_uah=Decimal("650000.00"),
    spend_to_date_uah=Decimal("48043.05"),
    expected_to_date_uah=Decimal("41935.48"),
    pacing=Decimal("1.146"),
    projected_spend_uah=Decimal("744667.28"),
    status=PacingStatus.OVER,
)
RECEIPT = {"clients": 1, "unknown_clients": [], "alerts": {"opened": 1, "resolved": 0, "open": 1}}


async def test_clients_come_with_their_accounts_parsed_by_the_files_rules() -> None:
    app = FakeApp({"/api/v1/clients": [json_response(200, CLIENTS)]})

    async with mock_http(app) as http:
        (kvitka,) = await AppApi(APP, static_token("t0ken"), http).clients()

    google, meta = kvitka.accounts
    assert (google.platform, google.account_id, google.lookback_days) == (
        Platform.GOOGLE_ADS,
        "5551230001",
        30,
    )
    assert (meta.account_id, meta.lookback_days, meta.conversions.count) == (
        "1023456789012341",
        14,
        ("lead",),
    )
    (request,) = app.requests
    assert (request.method, str(request.url)) == ("GET", f"{APP}/api/v1/clients")
    assert request.headers["Authorization"] == "Bearer t0ken"


async def test_budgets_come_in_micros() -> None:
    body = {"budgets": [{"client_id": "kvitka", "month": "2026-12-01", "budget_uah": "650000.50"}]}
    app = FakeApp({"/api/v1/budgets": [json_response(200, body)]})

    async with mock_http(app) as http:
        budgets = await AppApi(APP + "/", static_token("t"), http).budgets()

    assert budgets == (Budget("kvitka", date(2026, 12, 1), 650_000_500_000),)
    assert str(app.requests[0].url) == f"{APP}/api/v1/budgets"


async def test_pacing_is_put_for_its_day_and_the_receipt_read() -> None:
    app = FakeApp({"/api/v1/pacing/2026-12-02": [json_response(200, RECEIPT)]})

    async with mock_http(app) as http:
        receipt = await AppApi(APP, static_token("t"), http).publish_pacing(
            date(2026, 12, 2), (ROW,)
        )

    (request,) = app.requests
    assert request.method == "PUT"
    assert json.loads(request.content) == pacing_document((ROW,))
    assert (receipt.clients, receipt.alerts_opened, receipt.alerts_open) == (1, 1, 1)


@pytest.mark.parametrize("status", [401, 403])
async def test_a_refused_caller_is_an_auth_error_with_the_apps_reason(status: int) -> None:
    app = FakeApp({"/api/v1/clients": [json_response(status, {"error": "unknown caller x@y"})]})

    async with mock_http(app) as http:
        with pytest.raises(
            AuthError, match=f"HTTP {status} on GET /api/v1/clients: unknown caller"
        ):
            await AppApi(APP, static_token("t"), http).clients()
    assert len(app.requests) == 1


async def test_a_wrong_address_says_so() -> None:
    async with mock_http(FakeApp({})) as http:
        with pytest.raises(ConnectorError, match="is ADSPEND_APP__URL the app's address"):
            await AppApi(APP, static_token("t"), http).budgets()


async def test_an_app_that_is_starting_is_asked_again_as_it_asks(sleeps: Sleeps) -> None:
    app = FakeApp(
        {
            "/api/v1/budgets": [
                httpx.Response(503, text="<html>Service Unavailable</html>"),
                json_response(429, {"error": "slow down"}, {"Retry-After": "7"}),
                json_response(200, {"budgets": []}),
            ]
        }
    )

    async with mock_http(app, sleeps=sleeps) as http:
        assert await AppApi(APP, static_token("t"), http).budgets() == ()

    assert sleeps.waits == [1.0, 7.0]


async def test_an_error_page_is_not_repeated_in_the_message() -> None:
    app = FakeApp({"/api/v1/clients": [httpx.Response(400, text="<html>Bad</html>")]})

    async with mock_http(app) as http:
        with pytest.raises(ConnectorError, match=r"HTTP 400 on GET /api/v1/clients: Bad Request$"):
            await AppApi(APP, static_token("t"), http).clients()


async def test_a_refused_pacing_names_the_apps_reason_and_is_not_retried() -> None:
    app = FakeApp(
        {"/api/v1/pacing/2026-12-02": [json_response(400, {"error": "rows through 2026-12-01"})]}
    )

    async with mock_http(app) as http:
        with pytest.raises(ConnectorError, match="rows through 2026-12-01") as raised:
            await AppApi(APP, static_token("t"), http).publish_pacing(date(2026, 12, 2), (ROW,))
    assert not raised.value.transient
    assert len(app.requests) == 1


async def test_clients_that_break_the_rules_are_a_configuration_error() -> None:
    broken: dict[str, Any] = json.loads(json.dumps(CLIENTS))
    broken["clients"][0]["accounts"][0]["currency"] = "uah"
    app = FakeApp({"/api/v1/clients": [json_response(200, broken)]})

    async with mock_http(app) as http:
        with pytest.raises(
            ConfigError, match=r"the app \(clients\): clients.0.accounts.0.currency"
        ):
            await AppApi(APP, static_token("t"), http).clients()


async def test_a_receipt_of_another_shape_is_a_response_error() -> None:
    app = FakeApp({"/api/v1/pacing/2026-12-02": [json_response(200, {"ok": True})]})

    async with mock_http(app) as http:
        with pytest.raises(ResponseShapeError, match="unexpected answer to PUT"):
            await AppApi(APP, static_token("t"), http).publish_pacing(date(2026, 12, 2), ())


async def test_on_google_cloud_the_token_is_the_jobs_identity_for_the_app() -> None:
    def metadata_and_app(request: httpx.Request) -> httpx.Response:
        if request.url.host == "metadata.google.internal":
            assert request.headers["Metadata-Flavor"] == "Google"
            assert request.url.params["audience"] == APP
            assert request.url.params["format"] == "full"
            return httpx.Response(200, text="eyJ.identity.token\n")
        assert request.headers["Authorization"] == "Bearer eyJ.identity.token"
        return json_response(200, {"budgets": []})

    async with mock_http(metadata_and_app) as http:
        assert await AppApi(APP, google_identity_tokens(http, APP), http).budgets() == ()


async def test_outside_google_cloud_the_missing_token_says_what_to_set(sleeps: Sleeps) -> None:
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Name or service not known", request=request)

    async with mock_http(unreachable, sleeps=sleeps) as http:
        with pytest.raises(AuthError, match="give the local app's token in ADSPEND_APP__TOKEN"):
            await AppApi(APP, google_identity_tokens(http, APP), http).clients()
    assert sleeps.waits == []


@pytest.mark.parametrize("answer", [httpx.Response(404, text="no"), httpx.Response(200, text="")])
async def test_the_metadata_server_without_a_token_is_an_auth_error(answer: httpx.Response) -> None:
    async with mock_http(lambda _: answer) as http:
        with pytest.raises(AuthError, match=r"the metadata server: HTTP .*: no identity token"):
            await AppApi(APP, google_identity_tokens(http, APP), http).clients()


def test_the_wiring_refuses_an_app_without_an_address() -> None:
    with pytest.raises(ConfigError, match="the app's API needs ADSPEND_APP__URL"):
        wiring.app_api(Settings(), cast(Http, None))


@pytest.mark.parametrize(
    ("audience", "token_for"),
    [("", APP), ("https://adspend.example.com", "https://adspend.example.com")],
)
async def test_the_identity_token_is_for_the_audience_set_or_else_the_apps_address(
    audience: str, token_for: str
) -> None:
    def metadata_and_app(request: httpx.Request) -> httpx.Response:
        if request.url.host == "metadata.google.internal":
            assert request.url.params["audience"] == token_for
            return httpx.Response(200, text="eyJ.identity.token")
        assert request.headers["Authorization"] == "Bearer eyJ.identity.token"
        return json_response(200, {"budgets": []})

    settings = Settings.model_validate({"app": {"url": APP, "audience": audience}})
    async with mock_http(metadata_and_app) as http:
        assert await wiring.app_api(settings, http).budgets() == ()
