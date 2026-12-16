"""The adspend app's API, as the daily job uses it: the clients with their ad accounts and the
budgets before a run, the day's pacing after it, and then the alerts it opened or resolved, which
the app delivers when asked; and the clients' contract terms, which the billing run reads.

Every call carries a bearer token. On Google Cloud it is an identity token for the job's own
service account, from the metadata server, which the app verifies; against a local app it is the
token both sides were given. The answers are parsed by the same rules as the files they replace.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date

import httpx
from pydantic import Field

from adspend.connectors.http import (
    Http,
    Model,
    decode_json,
    is_transient_status,
    retry_after_s,
    send_request,
)
from adspend.core.accounts import parse_accounts_document
from adspend.core.billing import BillingTerms, parse_billing_terms_document
from adspend.core.budgets import parse_budgets_document
from adspend.core.errors import AuthError, ConnectorError, ResponseShapeError
from adspend.core.models import Budget, Client, JsonValue
from adspend.core.pacing import PacingRow, pacing_document

SOURCE = "the app"
METADATA = "the metadata server"
_IDENTITY_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity"
)

type TokenSource = Callable[[], Awaitable[str]]


@dataclass(frozen=True, slots=True)
class PacingReceipt:
    """What the app did with a day's pacing."""

    clients: int
    unknown_clients: tuple[str, ...]
    alerts_opened: int
    alerts_resolved: int
    alerts_open: int


class _AlertCounts(Model):
    opened: int
    resolved: int
    open: int


class _Receipt(Model):
    clients: int
    unknown_clients: tuple[str, ...]
    alerts: _AlertCounts


@dataclass(frozen=True, slots=True)
class AlertDelivery:
    """What the app did when asked to deliver its alert notices. `waiting` counts every notice
    not yet delivered, with `problem`, the oldest one's last failure."""

    delivering: bool
    sent: int
    given_up: int
    waiting: int
    problem: str


class _Delivery(Model):
    delivering: bool
    sent: int = Field(ge=0)
    given_up: int = Field(ge=0)
    waiting: int = Field(ge=0)
    problem: str


class _Error(Model):
    error: str


class AppApi:
    def __init__(self, base_url: str, tokens: TokenSource, http: Http) -> None:
        self._base_url = base_url.rstrip("/")
        self._tokens = tokens
        self._http = http

    async def clients(self) -> tuple[Client, ...]:
        """The active clients that have at least one active ad account."""
        body = await self._call("GET", "/api/v1/clients")
        return parse_accounts_document(body, f"{SOURCE} (clients)")

    async def budgets(self) -> tuple[Budget, ...]:
        body = await self._call("GET", "/api/v1/budgets")
        return parse_budgets_document(body, f"{SOURCE} (budgets)")

    async def billing_terms(self) -> tuple[BillingTerms, ...]:
        """Every client's contract terms, inactive clients' included."""
        body = await self._call("GET", "/api/v1/billing-terms")
        return parse_billing_terms_document(body, f"{SOURCE} (billing terms)")

    async def publish_pacing(self, through_day: date, rows: tuple[PacingRow, ...]) -> PacingReceipt:
        """Replaces the app's pacing for that day; sending the same day again changes nothing."""
        path = f"/api/v1/pacing/{through_day.isoformat()}"
        body = await self._call("PUT", path, pacing_document(rows))
        try:
            receipt = _Receipt.model_validate(body)
        except ValueError as e:
            raise ResponseShapeError(SOURCE, f"unexpected answer to PUT {path}: {e}") from e
        return PacingReceipt(
            clients=receipt.clients,
            unknown_clients=receipt.unknown_clients,
            alerts_opened=receipt.alerts.opened,
            alerts_resolved=receipt.alerts.resolved,
            alerts_open=receipt.alerts.open,
        )

    async def deliver_alerts(self) -> AlertDelivery:
        """Asks the app to deliver the alert notices that are due: on Cloud Run nothing else
        does. Asking again is safe; a notice goes once."""
        path = "/api/v1/alerts/deliver"
        body = await self._call("POST", path, {})
        try:
            delivery = _Delivery.model_validate(body)
        except ValueError as e:
            raise ResponseShapeError(SOURCE, f"unexpected answer to POST {path}: {e}") from e
        return AlertDelivery(
            delivering=delivery.delivering,
            sent=delivery.sent,
            given_up=delivery.given_up,
            waiting=delivery.waiting,
            problem=delivery.problem,
        )

    async def _call(self, method: str, path: str, body: JsonValue = None) -> JsonValue:
        async def send() -> JsonValue:
            request = self._http.client.build_request(
                method,
                self._base_url + path,
                json=body,
                headers={"Authorization": f"Bearer {await self._tokens()}"},
            )
            response = await send_request(SOURCE, self._http.client, request)
            if response.status_code == 200:
                return decode_json(SOURCE, response)
            raise _failure(method, path, response)

        return await self._http.call(SOURCE, send)


def _failure(method: str, path: str, response: httpx.Response) -> ConnectorError:
    status = response.status_code
    where = f"HTTP {status} on {method} {path}"
    detail = _detail(response)
    if status in (401, 403):
        return AuthError(SOURCE, f"{where}: {detail}; check the app's API_CALLERS or token")
    if status == 404:
        return ConnectorError(
            SOURCE, f"{where}: is ADSPEND_APP__URL the app's address?", transient=False
        )
    return ConnectorError(
        SOURCE,
        f"{where}: {detail}",
        transient=is_transient_status(status),
        retry_after_s=retry_after_s(response),
    )


def _detail(response: httpx.Response) -> str:
    """The app's own error message; anything else (a proxy's HTML page) is not repeated."""
    try:
        return _Error.model_validate(decode_json(SOURCE, response)).error
    except (ConnectorError, ValueError):
        return response.reason_phrase or "no detail"


def google_identity_tokens(http: Http, audience: str) -> TokenSource:
    """Identity tokens for the service account this runs as, from the metadata server."""

    async def token() -> str:
        request = http.client.build_request(
            "GET",
            _IDENTITY_URL,
            params={"audience": audience, "format": "full"},
            headers={"Metadata-Flavor": "Google"},
        )
        try:
            response = await send_request(METADATA, http.client, request)
        except ConnectorError as e:
            raise AuthError(
                METADATA,
                f"unreachable ({e}), so there is no identity token for the app; outside Google "
                "Cloud, give the local app's token in ADSPEND_APP__TOKEN",
            ) from e
        if response.status_code != 200 or not response.text.strip():
            raise AuthError(METADATA, f"HTTP {response.status_code}: no identity token")
        return response.text.strip()

    return token


def static_token(value: str) -> TokenSource:
    async def token() -> str:
        return value

    return token
