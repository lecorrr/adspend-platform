import base64
import hashlib
import http.client
import threading
from decimal import Decimal
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
import pytest

from adspend.connectors.google_oauth import (
    CallbackServer,
    authorization_request,
    exchange_code,
)
from adspend.connectors.http import Http
from adspend.connectors.nbu import NbuConfig, NbuRates
from adspend.core.dates import trailing_window
from adspend.core.errors import AuthError, ConfigError, ConnectorError, ResponseShapeError
from adspend.fakeads import Failures
from adspend.synthetic import SyntheticAds
from tests.support import AS_OF, FAKE_URL, Sleeps, json_response, mock_http

WEEK = trailing_window(AS_OF, 7)


async def test_rates_cover_every_day_and_currency_with_the_hryvnia_at_one(
    http: Http, ads: SyntheticAds, seen: list[httpx.Request]
) -> None:
    window = trailing_window(AS_OF, 3)

    rates, pages = await NbuRates(NbuConfig(FAKE_URL), http).rates(
        window, frozenset({"USD", "EUR", "UAH"})
    )

    assert len(rates) == 9
    assert len(pages) == 3
    for rate in rates:
        if rate.currency == "UAH":
            assert rate.uah_per_unit == 1
        else:
            assert rate.uah_per_unit == ads.uah_per_unit(rate.currency, rate.day)
    assert [r.url.query for r in seen] == [
        f"date={day:%Y%m%d}&json".encode() for day in window.each_day()
    ]


async def test_a_currency_the_bank_does_not_publish_is_an_error(http: Http) -> None:
    with pytest.raises(ResponseShapeError, match="no CHF rate for 2026-11-26"):
        await NbuRates(NbuConfig(FAKE_URL), http).rates(WEEK, frozenset({"CHF"}))


async def test_an_unavailable_bank_is_asked_again(
    http: Http, failures: Failures, sleeps: Sleeps
) -> None:
    failures.script.extend(["server", "server"])

    rates, _ = await NbuRates(NbuConfig(FAKE_URL), http).rates(
        trailing_window(AS_OF, 1), frozenset({"USD"})
    )

    assert len(rates) == 1
    assert sleeps.waits == [1.0, 2.0]


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(404, text="Not Found"), ConnectorError),
        (json_response(200, [{"cc": "USD"}]), ResponseShapeError),
        (json_response(200, {"cc": "USD", "rate": 41.5}), ResponseShapeError),
    ],
)
async def test_a_wrong_answer_fails_at_once(
    response: httpx.Response, error: type[ConnectorError]
) -> None:
    sleeps = Sleeps()

    async with mock_http(lambda _: response, sleeps=sleeps) as http:
        with pytest.raises(error):
            await NbuRates(NbuConfig(FAKE_URL), http).rates(WEEK, frozenset({"USD"}))
    assert sleeps.waits == []


async def test_rates_are_exact_decimals() -> None:
    body = [{"r030": 840, "cc": "USD", "rate": 41.3457, "exchangedate": "01.12.2026"}]

    async with mock_http(lambda _: json_response(200, body)) as http:
        rates, _ = await NbuRates(NbuConfig(FAKE_URL), http).rates(
            trailing_window(AS_OF, 1), frozenset({"USD"})
        )

    assert rates[0].uah_per_unit == Decimal("41.3457")


def test_the_authorization_request_uses_pkce_and_asks_for_offline_access() -> None:
    request = authorization_request("client.apps.googleusercontent.com", 8765)

    query = {key: values[0] for key, values in parse_qs(urlparse(request.url).query).items()}
    digest = hashlib.sha256(request.verifier.encode()).digest()
    assert query["code_challenge"] == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    assert query["code_challenge_method"] == "S256"
    assert query["redirect_uri"] == request.redirect_uri == "http://127.0.0.1:8765"
    assert (query["access_type"], query["prompt"]) == ("offline", "consent")
    assert query["scope"] == "https://www.googleapis.com/auth/adwords"
    assert query["state"] == request.state
    assert request.verifier not in request.url


def _redirect(port: int, query: dict[str, str], path: str = "/") -> None:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", f"{path}?{urlencode(query)}" if query else path)
        connection.getresponse().read()
    finally:
        connection.close()


def _sign_in(redirects: list[tuple[str, dict[str, str]]]) -> str:
    server = CallbackServer()
    request = authorization_request("client", server.port)

    def browser() -> None:
        for path, query in redirects:
            _redirect(
                server.port,
                {k: v.replace("{state}", request.state) for k, v in query.items()},
                path,
            )

    thread = threading.Thread(target=browser)
    thread.start()
    try:
        return server.wait_for_code(request, timeout_s=5)
    finally:
        thread.join(timeout=5)


def test_the_callback_server_returns_the_code_and_ignores_the_favicon() -> None:
    code = _sign_in([("/favicon.ico", {}), ("/", {"code": "4/abc", "state": "{state}"})])

    assert code == "4/abc"


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ({"code": "4/abc", "state": "forged"}, "state does not match"),
        ({"error": "access_denied", "state": "{state}"}, "sign-in failed: access_denied"),
    ],
)
def test_a_bad_redirect_is_refused(query: dict[str, str], message: str) -> None:
    with pytest.raises(AuthError, match=message):
        _sign_in([("/", query)])


def test_waiting_for_a_sign_in_ends() -> None:
    server = CallbackServer()

    with pytest.raises(ConfigError, match="no sign-in completed within 0 s"):
        server.wait_for_code(authorization_request("client", server.port), timeout_s=0.2)


async def test_the_code_and_verifier_are_exchanged_for_a_refresh_token() -> None:
    request = authorization_request("client", 8765)
    sent: list[dict[str, list[str]]] = []

    def handler(token_request: httpx.Request) -> httpx.Response:
        sent.append(parse_qs(token_request.content.decode()))
        return json_response(200, {"access_token": "a", "refresh_token": "1//refresh"})

    async with mock_http(handler) as http:
        token = await exchange_code(
            http.client, "https://oauth.test/token", "client", "secret", request, "4/abc"
        )

    assert token == "1//refresh"
    assert sent[0]["code_verifier"] == [request.verifier]
    assert sent[0]["grant_type"] == ["authorization_code"]


@pytest.mark.parametrize(
    ("response", "error", "message"),
    [
        (json_response(400, {"error": "invalid_grant"}), AuthError, "HTTP 400"),
        (json_response(200, {"access_token": "a"}), ResponseShapeError, "no refresh token"),
    ],
)
async def test_a_failed_exchange_says_why(
    response: httpx.Response, error: type[Exception], message: str
) -> None:
    async with mock_http(lambda _: response) as http:
        with pytest.raises(error, match=message):
            await exchange_code(
                http.client,
                "https://oauth.test/token",
                "client",
                "secret",
                authorization_request("client", 8765),
                "4/abc",
            )
