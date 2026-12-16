import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from asgiref.sync import sync_to_async
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from cryptography.x509.oid import NameOID
from django.core.asgi import get_asgi_application
from django.db import connections
from django.test import Client as Browser
from django.test import override_settings
from django.urls import URLPattern
from google.auth import crypt
from google.auth import jwt as google_jwt

from adspend.connectors.app import AlertDelivery, AppApi, static_token
from adspend.connectors.http import Http, RetryPolicy
from adspend.core.accounts import parse_accounts_document
from adspend.core.billing import BillingTerms, parse_billing_terms_document
from adspend.core.budgets import parse_budgets_document
from adspend.core.models import Budget
from adspend.core.pacing import PacingStatus, pacing_document
from adspend.core.platforms import Platform
from adspend.web.api import auth
from adspend.web.api import urls as api_urls
from adspend.web.api.auth import Unauthenticated, VerifierUnavailable
from adspend.web.clients.models import AdAccount, Client, MonthlyBudget
from adspend.web.pacing.models import PacingAlert, PacingSnapshot
from tests.web.conftest import DAY, MONTH, pacing_row

TOKEN = "a-local-token-of-at-least-32-characters"
JOB = "adspend-job@adspend-lecor.iam.gserviceaccount.com"
AUDIENCE = "https://adspend-web-870444657096.us-central1.run.app"

pytestmark = pytest.mark.django_db


def _get(browser: Browser, path: str, token: str | None = TOKEN) -> httpx.Response:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    answer = browser.get(path, headers=headers)
    return httpx.Response(answer.status_code, content=answer.content, headers=dict(answer.items()))


def _put(browser: Browser, path: str, body: object, token: str = TOKEN) -> httpx.Response:
    answer = browser.put(
        path,
        data=json.dumps(body),
        content_type="application/json",
        headers={"Authorization": f"Bearer {token}"},
    )
    return httpx.Response(answer.status_code, content=answer.content)


@pytest.fixture(autouse=True)
def _local_token() -> Iterator[None]:
    with override_settings(ADSPEND_API_TOKEN=TOKEN):
        yield


@pytest.fixture
def google(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Google identity tokens are checked by `claims`; the network is not called."""
    claims: dict[str, Any] = {"email": JOB, "email_verified": True}

    def verify(token: str, audience: str) -> Mapping[str, Any]:
        if token != "google-signed":
            raise Unauthenticated("not a valid Google identity token for this app: bad signature")
        assert audience == AUDIENCE
        return claims

    monkeypatch.setattr(auth, "verify_google_token", verify)
    return claims


# Who may call


@pytest.mark.parametrize(
    "header", ["", "Bearer", "Basic dXNlcjpwYXNz", f"Token {TOKEN}", "Bearer wrong-token"]
)
@pytest.mark.usefixtures("kvitka")
def test_a_request_without_an_accepted_token_is_refused(header: str) -> None:
    answer = Browser().get("/api/v1/clients", headers={"Authorization": header} if header else {})

    assert answer.status_code == 401
    assert answer["WWW-Authenticate"] == "Bearer"
    assert "error" in answer.json()


@pytest.mark.usefixtures("kvitka")
def test_the_local_token_is_accepted() -> None:
    assert _get(Browser(), "/api/v1/clients").status_code == 200


@pytest.mark.usefixtures("kvitka", "google")
@override_settings(ADSPEND_API_TOKEN="", ADSPEND_API_AUDIENCE=AUDIENCE, ADSPEND_API_CALLERS={JOB})
def test_the_jobs_google_identity_is_accepted() -> None:
    assert _get(Browser(), "/api/v1/clients", "google-signed").status_code == 200


@pytest.mark.usefixtures("kvitka")
@override_settings(ADSPEND_API_TOKEN="", ADSPEND_API_AUDIENCE=AUDIENCE, ADSPEND_API_CALLERS={JOB})
@pytest.mark.parametrize(
    ("claims", "status", "message"),
    [
        ({"email": "someone@example.com", "email_verified": True}, 403, "may not call this API"),
        ({"email": JOB, "email_verified": False}, 403, "names no verified account"),
        ({"sub": "123"}, 403, "names no verified account"),
    ],
)
def test_a_google_identity_that_is_not_the_job_is_forbidden(
    google: dict[str, Any], claims: dict[str, Any], status: int, message: str
) -> None:
    google.clear()
    google.update(claims)

    answer = _get(Browser(), "/api/v1/clients", "google-signed")

    assert answer.status_code == status
    assert message in answer.json()["error"]


@pytest.mark.usefixtures("kvitka", "google")
@override_settings(ADSPEND_API_TOKEN="", ADSPEND_API_AUDIENCE=AUDIENCE, ADSPEND_API_CALLERS={JOB})
def test_a_token_google_did_not_sign_is_refused() -> None:
    answer = _get(Browser(), "/api/v1/clients", "forged")

    assert answer.status_code == 401
    assert "bad signature" in answer.json()["error"]


@pytest.mark.usefixtures("kvitka")
@override_settings(ADSPEND_API_TOKEN="", ADSPEND_API_AUDIENCE=AUDIENCE, ADSPEND_API_CALLERS={JOB})
def test_when_googles_keys_cannot_be_fetched_the_job_is_told_to_try_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unavailable(token: str, audience: str) -> Mapping[str, Any]:
        raise VerifierUnavailable("Google's signing keys could not be fetched")

    monkeypatch.setattr(auth, "verify_google_token", unavailable)

    assert _get(Browser(), "/api/v1/clients", "google-signed").status_code == 503


@pytest.mark.usefixtures("kvitka")
@override_settings(ADSPEND_API_TOKEN="")
def test_with_neither_a_token_nor_callers_configured_nothing_gets_in() -> None:
    answer = _get(Browser(), "/api/v1/clients", TOKEN)

    assert answer.status_code == 401
    assert answer.json()["error"] == "this token is not accepted here"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/api/v1/clients"),
        ("put", "/api/v1/budgets"),
        ("post", "/api/v1/billing-terms"),
        ("get", "/api/v1/pacing/2026-12-02"),
        ("put", "/api/v1/alerts/deliver"),
    ],
)
def test_each_endpoint_answers_one_method(method: str, path: str) -> None:
    answer = getattr(Browser(), method)(path, headers={"Authorization": f"Bearer {TOKEN}"})

    assert answer.status_code == 405
    assert answer["Allow"] in ("GET", "PUT", "POST")


# A new route is closed until it is added here on purpose; health tells nothing of any client.
PUBLIC_ROUTES = {"api-health"}


def test_the_public_routes_exist() -> None:
    assert PUBLIC_ROUTES.issubset(route.name for route in api_urls.urlpatterns)


@pytest.mark.parametrize(
    "route",
    [route for route in api_urls.urlpatterns if route.name not in PUBLIC_ROUTES],
    ids=lambda route: str(route.name),
)
@pytest.mark.usefixtures("kvitka")
def test_every_other_route_wants_a_caller_whatever_the_method(route: URLPattern) -> None:
    path = "/api/v1/" + re.sub(r"<[^>]+>", "2026-12-02", str(route.pattern))
    browser = Browser()

    statuses = {
        browser.get(path).status_code,
        browser.put(path, data="{}", content_type="application/json").status_code,
        browser.post(path, data="{}", content_type="application/json").status_code,
    }

    # Its own method without a credential is 401; the other method is 405 either way.
    assert statuses == {401, 405}, path


# What it answers


def test_clients_are_the_active_ones_with_active_accounts_as_the_job_parses_them(
    kvitka: Client, nordic: Client
) -> None:
    AdAccount.objects.create(
        client=kvitka,
        platform="tiktok",
        account_id="7301234567890123451",
        name="Kvitka | TikTok, paused",
        currency="UAH",
        timezone="Europe/Kyiv",
        is_active=False,
    )
    Client.objects.create(slug="no-accounts", name="No Accounts Yet")
    nordic.is_active = False
    nordic.save()

    answer = _get(Browser(), "/api/v1/clients")

    (client,) = parse_accounts_document(answer.json(), "the app")
    assert client.id == "kvitka"
    (account,) = client.accounts
    assert (account.platform, account.account_id, account.lookback_days) == (
        Platform.META,
        "1023456789012341",
        7,
    )


def test_without_a_client_to_fetch_the_job_is_told_why(kvitka: Client) -> None:
    kvitka.accounts.update(is_active=False)

    answer = _get(Browser(), "/api/v1/clients")

    assert answer.status_code == 409
    assert answer.json() == {"error": "no active client has an active ad account"}


def test_budgets_are_every_active_clients_as_the_job_parses_them(
    kvitka: Client, nordic: Client
) -> None:
    MonthlyBudget.objects.create(client=kvitka, month=date(2027, 1, 1), amount_uah=Decimal("1.5"))
    MonthlyBudget.objects.create(client=nordic, month=MONTH, amount_uah=Decimal(9))
    nordic.is_active = False
    nordic.save()

    answer = _get(Browser(), "/api/v1/budgets")

    assert parse_budgets_document(answer.json(), "the app") == (
        Budget("kvitka", MONTH, 650_000_000_000),
        Budget("kvitka", date(2027, 1, 1), 1_500_000),
    )
    assert answer.json()["budgets"][0]["budget_uah"] == "650000.00"


def test_billing_terms_are_every_client_with_a_fee_even_inactive_as_billing_parses_them(
    kvitka: Client, nordic: Client
) -> None:
    Client.objects.filter(pk=kvitka.pk).update(
        fee_percent=Decimal("12.5"), minimum_fee_uah=Decimal(15000), invoices_spend=True
    )
    Client.objects.filter(pk=nordic.pk).update(fee_percent=Decimal(10), is_active=False)
    Client.objects.create(slug="prospect", name="Prospect, no contract yet")

    answer = _get(Browser(), "/api/v1/billing-terms")

    assert parse_billing_terms_document(answer.json(), "the app") == (
        BillingTerms("kvitka", "Kvitka Flowers", Decimal("12.5"), Decimal(15000), True, 10),
        BillingTerms("nordic-gear", "Nordic Gear", Decimal(10), Decimal(0), False, 10),
    )
    assert answer.json()["clients"][0]["billing"]["fee_percent"] == "12.50"


def test_billing_terms_need_the_same_token_as_the_rest() -> None:
    assert _get(Browser(), "/api/v1/billing-terms", token=None).status_code == 401


def test_the_clients_document_carries_no_contract_terms(kvitka: Client) -> None:
    Client.objects.filter(pk=kvitka.pk).update(fee_percent=Decimal("12.5"))

    (client,) = _get(Browser(), "/api/v1/clients").json()["clients"]

    assert "billing" not in client


@pytest.mark.usefixtures("kvitka", "nordic")
def test_a_days_pacing_is_stored_and_answered_with_what_it_did() -> None:
    rows = (pacing_row("kvitka", PacingStatus.OVER), pacing_row("nordic-gear", PacingStatus.UNDER))

    answer = _put(Browser(), "/api/v1/pacing/2026-12-02", pacing_document(rows))

    assert answer.status_code == 200
    assert answer.json() == {
        "through_day": "2026-12-02",
        "clients": 2,
        "unknown_clients": [],
        "alerts": {"opened": 2, "resolved": 0, "open": 2},
    }
    assert PacingSnapshot.objects.filter(through_day=DAY).count() == 2


@pytest.mark.usefixtures("kvitka")
@pytest.mark.parametrize(
    ("path", "body", "message"),
    [
        ("/api/v1/pacing/2026-12-02", "{", "not a pacing document"),
        ("/api/v1/pacing/yesterday", {"rows": []}, "not a pacing document"),
        ("/api/v1/pacing/2026-12-03", None, "rows through 2026-12-02, not 2026-12-03"),
        ("/api/v1/pacing/2026-12-02", {"rows": [], "x": 1}, "x: Extra inputs are not permitted"),
    ],
)
def test_a_pacing_document_that_breaks_the_rules_is_refused_and_nothing_stored(
    path: str, body: object, message: str
) -> None:
    sent = pacing_document((pacing_row("kvitka"),)) if body is None else body
    raw = sent if isinstance(sent, str) else json.dumps(sent)
    answer = Browser().put(
        path,
        data=raw,
        content_type="application/json",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )

    assert answer.status_code == 400
    assert message in answer.json()["error"]
    assert PacingSnapshot.objects.count() == 0


# The job's own client against the app: the contract both halves keep.


@pytest.mark.django_db(transaction=True)
async def test_the_jobs_api_client_and_the_app_understand_each_other() -> None:
    @sync_to_async
    def arrange() -> None:
        client = Client.objects.create(slug="kvitka", name="Kvitka Flowers")
        AdAccount.objects.create(
            client=client,
            platform="google_ads",
            account_id="5551230001",
            name="Kvitka | Google Ads",
            currency="UAH",
            timezone="Europe/Kyiv",
            lookback_days=14,
        )
        MonthlyBudget.objects.create(client=client, month=MONTH, amount_uah=Decimal("650000.5"))

    @sync_to_async
    def stored() -> tuple[int, list[str]]:
        return (
            PacingSnapshot.objects.count(),
            [alert.kind for alert in PacingAlert.objects.all()],
        )

    await arrange()
    # Django types the ASGI scope as a dict where httpx asks for any mutable mapping.
    django: Any = get_asgi_application()
    transport = httpx.ASGITransport(app=django)
    try:
        async with httpx.AsyncClient(transport=transport) as client:
            api = AppApi("http://testserver", static_token(TOKEN), Http(client, RetryPolicy(1)))

            (kvitka,) = await api.clients()
            budgets = await api.budgets()
            receipt = await api.publish_pacing(DAY, (pacing_row("kvitka", PacingStatus.OVER),))
            delivery = await api.deliver_alerts()
        snapshots, kinds = await stored()
    finally:
        await sync_to_async(connections.close_all)()

    assert (kvitka.id, kvitka.accounts[0].account_id, kvitka.accounts[0].lookback_days) == (
        "kvitka",
        "5551230001",
        14,
    )
    assert budgets == (Budget("kvitka", MONTH, 650_000_500_000),)
    assert (receipt.clients, receipt.alerts_opened, receipt.alerts_open) == (1, 1, 1)
    assert (snapshots, kinds) == (1, ["over"])
    # These tests' app keeps its alerts on its pages.
    assert delivery == AlertDelivery(delivering=False, sent=0, given_up=0, waiting=0, problem="")


def test_an_account_the_rules_refuse_is_reported_not_sent(kvitka: Client) -> None:
    # Written past the model's checks; the database has no rule for time zones.
    kvitka.accounts.update(timezone="Mars/Olympus")

    answer = _get(Browser(), "/api/v1/clients")

    assert answer.status_code == 500
    assert "unknown time zone: 'Mars/Olympus'" in answer.json()["error"]


@pytest.mark.parametrize(
    ("failure", "raised"),
    [
        (ValueError("Token expired, 1764730000 < 1764733600"), Unauthenticated),
        ("transport", VerifierUnavailable),
    ],
)
def test_the_google_check_turns_googles_errors_into_answers(
    monkeypatch: pytest.MonkeyPatch, failure: object, raised: type[Exception]
) -> None:
    from google.auth import exceptions as google_errors
    from google.oauth2 import id_token

    def verify(token: str, request: object, audience: str, clock_skew_in_seconds: int) -> None:
        assert clock_skew_in_seconds == 10
        if failure == "transport":
            raise google_errors.TransportError("certs unreachable")
        assert isinstance(failure, Exception)
        raise failure

    monkeypatch.setattr(id_token, "verify_oauth2_token", verify)

    with pytest.raises(raised):
        auth.verify_google_token("eyJ.x.y", AUDIENCE)


# Google's own check, run for real: the tokens are signed with a key of the tests', whose
# certificate the fetch of Google's certificates serves.

SIGNED_AT = datetime(2026, 12, 3, 4, 0, tzinfo=UTC)


def _seconds(moment: datetime) -> int:
    return int(moment.timestamp())


@dataclass(frozen=True)
class SigningKey:
    signer: crypt.RSASigner
    certs: bytes

    def token(self, **changes: object) -> str:
        claims: dict[str, object] = {
            "iss": "https://accounts.google.com",
            "aud": AUDIENCE,
            "sub": "108800000000000000001",
            "email": JOB,
            "email_verified": True,
            "iat": _seconds(SIGNED_AT),
            "exp": _seconds(SIGNED_AT + timedelta(hours=1)),
        }
        token: bytes = google_jwt.encode(self.signer, claims | changes)
        return token.decode()


def _signing_key(key_id: str) -> SigningKey:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "adspend tests")])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(SIGNED_AT - timedelta(days=1))
        .not_valid_after(SIGNED_AT + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    private = key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    certs = json.dumps({key_id: certificate.public_bytes(Encoding.PEM).decode()})
    return SigningKey(crypt.RSASigner.from_string(private, key_id), certs.encode())


@pytest.fixture(scope="module")
def signing_key() -> SigningKey:
    return _signing_key("google-key-1")


@pytest.fixture
def google_serves(monkeypatch: pytest.MonkeyPatch, signing_key: SigningKey) -> SigningKey:
    """Google's certificates are the test key's, and Google's clock is five minutes past signing."""
    from google.auth import _helpers
    from google.auth.transport import requests as google_requests

    def fetch(url: str, method: str = "GET", **_: object) -> SimpleNamespace:
        assert (url, method) == ("https://www.googleapis.com/oauth2/v1/certs", "GET")
        return SimpleNamespace(status=200, data=signing_key.certs)

    later = (SIGNED_AT + timedelta(minutes=5)).replace(tzinfo=None)  # google-auth's naive UTC
    monkeypatch.setattr(google_requests, "Request", lambda: fetch)
    monkeypatch.setattr(_helpers, "utcnow", lambda: later)
    return signing_key


def test_the_google_check_returns_the_claims_of_a_token_signed_for_this_app(
    google_serves: SigningKey,
) -> None:
    claims = auth.verify_google_token(google_serves.token(), AUDIENCE)

    assert (claims["email"], claims["email_verified"], claims["aud"]) == (JOB, True, AUDIENCE)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"aud": "https://another-app.example"}, "wrong audience"),
        ({"iss": "https://accounts.example.com"}, "Wrong issuer"),
        ({"exp": _seconds(SIGNED_AT + timedelta(minutes=4))}, "Token expired"),
        ({"iat": _seconds(SIGNED_AT + timedelta(minutes=20))}, "Token used too early"),
    ],
)
def test_the_google_check_refuses_a_token_for_another_app_issuer_or_time(
    google_serves: SigningKey, changes: dict[str, object], message: str
) -> None:
    with pytest.raises(Unauthenticated, match=message):
        auth.verify_google_token(google_serves.token(**changes), AUDIENCE)


def test_the_google_check_refuses_a_token_signed_with_another_key(
    google_serves: SigningKey,
) -> None:
    impostor = _signing_key("google-key-1")  # Google's key id on someone else's key

    with pytest.raises(Unauthenticated, match="Could not verify token signature"):
        auth.verify_google_token(impostor.token(), AUDIENCE)
