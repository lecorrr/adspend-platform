"""HTTP plumbing shared by the connectors: retries with backoff, and JSON without floats."""

import json
import logging
import random
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import cast

import anyio
import httpx
from pydantic import BaseModel, ConfigDict

from adspend.core.errors import ConnectorError, ResponseShapeError
from adspend.core.models import JsonValue, RawPage

log = logging.getLogger(__name__)

type Sleep = Callable[[float], Awaitable[None]]


def _utc_now() -> datetime:
    return datetime.now(tz=UTC)


class Model(BaseModel):
    """Base for response models: unknown fields are ignored, missing ones fail loudly."""

    model_config = ConfigDict(extra="ignore", frozen=True)


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    attempts: int = 5
    base_delay_s: float = 1.0
    max_delay_s: float = 60.0

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError(f"attempts must be at least 1, got {self.attempts}")
        if not 0 < self.base_delay_s <= self.max_delay_s:
            raise ValueError("delays must be positive, and the base no larger than the maximum")

    def delay_s(self, retry: int, retry_after_s: float | None, jitter: float) -> float | None:
        """Seconds to wait before a retry (1 is the first), or None to give up now.

        A wait the platform asked for wins; if it is longer than this policy allows, retrying
        sooner would only be refused again, so the run fails with the platform's message.
        Otherwise the delay grows exponentially with full jitter, so parallel workers spread out.
        """
        if retry_after_s is not None:
            return retry_after_s if retry_after_s <= self.max_delay_s else None
        return jitter * min(self.max_delay_s, self.base_delay_s * 2.0 ** (retry - 1))


@dataclass(frozen=True, slots=True)
class Http:
    """What a connector needs to call out, with time and randomness injectable for tests."""

    client: httpx.AsyncClient
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    sleep: Sleep = anyio.sleep
    jitter: Callable[[], float] = random.random
    now: Callable[[], datetime] = _utc_now

    async def call[T](self, source: str, send: Callable[[], Awaitable[T]]) -> T:
        """Runs `send`, retrying transient ConnectorErrors as the policy allows."""
        retry = 0
        while True:
            try:
                return await send()
            except ConnectorError as e:
                retry += 1
                if not e.transient or retry >= self.retry.attempts:
                    raise
                wait = self.retry.delay_s(retry, e.retry_after_s, self.jitter())
                if wait is None:
                    raise
                log.warning(
                    "%s: retry %d of %d in %.1f s after: %s",
                    source,
                    retry,
                    self.retry.attempts - 1,
                    wait,
                    e,
                )
                await self.sleep(wait)


async def send_request(
    source: str, client: httpx.AsyncClient, request: httpx.Request
) -> httpx.Response:
    try:
        return await client.send(request)
    except httpx.TimeoutException as e:
        raise ConnectorError(
            source, f"timed out: {request.method} {request.url.path}", transient=True
        ) from e
    except httpx.TransportError as e:
        raise ConnectorError(
            source, f"{type(e).__name__} on {request.method} {request.url.path}", transient=True
        ) from e


def decode_json(source: str, response: httpx.Response) -> JsonValue:
    """The body as JSON with every fractional number as an exact Decimal."""
    try:
        return cast(JsonValue, json.loads(response.content, parse_float=Decimal))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ResponseShapeError(
            source, f"HTTP {response.status_code} from {response.request.url.path} is not JSON"
        ) from e


def is_transient_status(status: int) -> bool:
    return status in (408, 429) or status >= 500


def retry_after_s(response: httpx.Response) -> float | None:
    """The Retry-After header in seconds; the HTTP-date form is not used by these APIs."""
    value = response.headers.get("retry-after")
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


def raw_page(
    request: httpx.Request, response: httpx.Response, body: JsonValue, received_at: datetime
) -> RawPage:
    """The response for the archive, with the request's query but never its headers."""
    params: Mapping[str, str] = {
        key: value for key, value in request.url.params.items() if key != "access_token"
    }
    return RawPage(
        method=request.method,
        path=request.url.path,
        params=dict(params),
        status=response.status_code,
        received_at=received_at,
        body=body,
    )
