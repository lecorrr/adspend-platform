from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from adspend.connectors.http import (
    RetryPolicy,
    decode_json,
    raw_page,
    retry_after_s,
    send_request,
)
from adspend.core.errors import AuthError, ConnectorError, ResponseShapeError
from tests.support import Sleeps, mock_http


@pytest.mark.parametrize(
    ("attempts", "base", "maximum"), [(0, 1.0, 60.0), (3, 0.0, 60.0), (3, 90.0, 60.0)]
)
def test_a_retry_policy_must_make_sense(attempts: int, base: float, maximum: float) -> None:
    with pytest.raises(ValueError, match=r"attempts|delays"):
        RetryPolicy(attempts=attempts, base_delay_s=base, max_delay_s=maximum)


def test_backoff_doubles_up_to_the_maximum_and_is_scaled_by_jitter() -> None:
    policy = RetryPolicy(base_delay_s=1.0, max_delay_s=10.0)

    assert [policy.delay_s(retry, None, 1.0) for retry in (1, 2, 3, 4, 5)] == [1, 2, 4, 8, 10]
    assert policy.delay_s(3, None, 0.25) == 1.0


def test_a_wait_the_platform_asks_for_wins_unless_it_is_too_long() -> None:
    policy = RetryPolicy(max_delay_s=60.0)

    assert policy.delay_s(1, 30.0, 0.5) == 30.0
    assert policy.delay_s(1, 0.0, 0.5) == 0.0
    assert policy.delay_s(1, 61.0, 0.5) is None


def _unused(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"no request expected, got {request.url}")


def _failing(errors: list[ConnectorError]) -> Callable[[], Awaitable[str]]:
    async def send() -> str:
        if errors:
            raise errors.pop(0)
        return "done"

    return send


async def test_transient_failures_are_retried_with_backoff() -> None:
    sleeps = Sleeps()
    errors = [ConnectorError("x", "busy", transient=True) for _ in range(2)]

    async with mock_http(_unused, sleeps=sleeps, attempts=3) as http:
        assert await http.call("x", _failing(errors)) == "done"
    assert sleeps.waits == [1.0, 2.0]


async def test_the_last_attempt_raises_the_platforms_error() -> None:
    sleeps = Sleeps()
    errors = [ConnectorError("x", f"busy {n}", transient=True) for n in range(3)]

    async with mock_http(_unused, sleeps=sleeps, attempts=3) as http:
        with pytest.raises(ConnectorError, match="busy 2"):
            await http.call("x", _failing(errors))
    assert len(sleeps.waits) == 2


@pytest.mark.parametrize(
    "error",
    [
        AuthError("x", "token revoked"),
        ConnectorError("x", "bad request", transient=False),
        ConnectorError("x", "come back tomorrow", transient=True, retry_after_s=86_400),
    ],
)
async def test_errors_that_waiting_cannot_fix_fail_at_once(error: ConnectorError) -> None:
    sleeps = Sleeps()

    async with mock_http(_unused, sleeps=sleeps) as http:
        with pytest.raises(ConnectorError) as raised:
            await http.call("x", _failing([error]))
    assert raised.value is error
    assert sleeps.waits == []


@pytest.mark.parametrize(
    ("exception", "message"),
    [
        (httpx.ReadTimeout("slow"), "timed out: GET /v1/x"),
        (httpx.ConnectError("refused"), "ConnectError"),
    ],
)
async def test_network_failures_are_transient(exception: Exception, message: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exception

    async with mock_http(handler) as http:
        request = http.client.build_request("GET", "https://api.example/v1/x")
        with pytest.raises(ConnectorError, match=message) as raised:
            await send_request("x", http.client, request)
    assert raised.value.transient


def test_json_numbers_with_a_fraction_decode_exactly() -> None:
    response = httpx.Response(200, content=b'{"spend": 0.1, "n": 3, "big": 12345678.123456}')

    assert decode_json("x", response) == {
        "spend": Decimal("0.1"),
        "n": 3,
        "big": Decimal("12345678.123456"),
    }


def test_a_body_that_is_not_json_is_a_shape_error() -> None:
    response = httpx.Response(
        502, content=b"<html>Bad gateway</html>", request=httpx.Request("GET", "https://a/b")
    )

    with pytest.raises(ResponseShapeError, match="HTTP 502 from /b is not JSON"):
        decode_json("x", response)


@pytest.mark.parametrize(
    ("header", "seconds"),
    [("3", 3.0), ("0.5", 0.5), ("-1", None), ("Wed, 21 Oct 2026 07:28:00 GMT", None), (None, None)],
)
def test_retry_after_is_read_in_seconds(header: str | None, seconds: float | None) -> None:
    headers = {"retry-after": header} if header is not None else {}

    assert retry_after_s(httpx.Response(429, headers=headers)) == seconds


def test_an_archived_page_never_keeps_the_access_token() -> None:
    request = httpx.Request(
        "GET", "https://graph.example/v26.0/act_1/insights?after=abc&access_token=secret"
    )
    response = httpx.Response(200, request=request)
    at = datetime(2026, 12, 2, tzinfo=UTC)

    page = raw_page(request, response, {"data": []}, at)

    assert page.params == {"after": "abc"}
    assert page.path == "/v26.0/act_1/insights"
    assert (page.method, page.status, page.received_at) == ("GET", 200, at)
