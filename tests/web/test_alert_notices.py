"""Alert notices: what each says, that they are kept only where alerts are sent on, and how the
relay delivers them, to n8n signed or straight to Telegram, in order, once, and again after a
failure."""

import io
import json
import logging
import os
import signal
import threading
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx2
import jwt
import pytest
from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import Client as Browser
from django.test import override_settings
from django.utils import timezone

from adspend.core.pacing import PacingStatus, parse_pacing_document
from adspend.web.api import views
from adspend.web.clients.models import Client
from adspend.web.config import N8nAlerts, TelegramAlerts
from adspend.web.pacing import relay
from adspend.web.pacing.alerts import receive_pacing
from adspend.web.pacing.management.commands import relay_alerts
from adspend.web.pacing.models import AlertEvent, AlertNotice, PacingAlert
from adspend.web.pacing.notices import payload
from tests.support import load_script
from tests.web.conftest import DAY, pacing_row

URL = "http://n8n:5678/webhook/adspend-alerts"
SECRET = "alerts-signing-key-for-tests-only-0123456789"
ALERTS = N8nAlerts(URL, SECRET)
NOW = datetime(2026, 12, 2, 7, 0, tzinfo=UTC)
NEXT_DAY = date(2026, 12, 3)
WARNING = "\N{WARNING SIGN}\N{VARIATION SELECTOR-16}"
# The relay's message has a no-break space before the per cent sign, as every page does.
OVER_DETAIL = (
    "Through 2 December it has spent 143.1\N{NO-BREAK SPACE}% of what its budget's pace expects "
    "by then."
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _alerts_sent_on() -> Iterator[None]:
    with override_settings(ADSPEND_ALERTS=ALERTS):
        yield


def _over(client: Client, day: date = DAY) -> None:
    receive_pacing(day, (pacing_row(client.slug, PacingStatus.OVER, day),), NOW)


def _notices() -> list[AlertNotice]:
    return list(AlertNotice.objects.order_by("pk"))


# What a notice says


def test_an_alert_that_opens_leaves_a_notice_that_says_so(kvitka: Client) -> None:
    _over(kvitka)

    (notice,) = _notices()
    alert = PacingAlert.objects.get()
    assert (notice.alert, notice.event, notice.attempts) == (alert, AlertEvent.OPENED, 0)
    assert notice.created_at == notice.next_attempt_at == NOW
    assert notice.payload == {
        "event": "alert.opened",
        "alert_id": alert.pk,
        "client_id": "kvitka",
        "client_name": "Kvitka Flowers",
        "month": "2026-12-01",
        "kind": "over",
        "day": "2026-12-02",
        "pacing": "1.431",
        "resolution": "",
        "headline": "Kvitka Flowers is over budget in December 2026",
        "detail": OVER_DETAIL,
        "text": f"{WARNING} <b>Kvitka Flowers is over budget in December 2026</b>\n{OVER_DETAIL}",
    }


@pytest.mark.parametrize(
    ("status", "headline", "detail"),
    [
        (
            PacingStatus.UNDER,
            "Kvitka Flowers is under budget in December 2026",
            "Through 2 December it has spent 23.8\N{NO-BREAK SPACE}% of what its budget's pace "
            "expects by then.",
        ),
        (
            PacingStatus.NO_BUDGET,
            "Kvitka Flowers has no budget for December 2026",
            "It has spend through 2 December, so its pacing cannot be judged until the month has "
            "a budget.",
        ),
    ],
)
def test_each_kind_of_alert_has_its_own_words(
    kvitka: Client, status: PacingStatus, headline: str, detail: str
) -> None:
    receive_pacing(DAY, (pacing_row("kvitka", status),), NOW)

    (notice,) = _notices()
    assert (notice.payload["headline"], notice.payload["detail"]) == (headline, detail)


@pytest.mark.parametrize(
    ("next_day", "status", "detail"),
    [
        (NEXT_DAY, PacingStatus.ON_TRACK, "Back on track as of 3 December."),
        (NEXT_DAY, PacingStatus.UNDER, "Its status changed as of 3 December."),
        (NEXT_DAY, None, "No pacing came for the client as of 3 December."),
        (date(2027, 1, 1), PacingStatus.ON_TRACK, "The month has ended."),
    ],
)
def test_a_resolution_says_why_the_alert_is_over(
    kvitka: Client, nordic: Client, next_day: date, status: PacingStatus | None, detail: str
) -> None:
    _over(kvitka)
    rows = [pacing_row("nordic-gear", PacingStatus.NO_BUDGET, next_day)]
    if status is not None:
        rows.append(pacing_row("kvitka", status, next_day))

    receive_pacing(next_day, tuple(rows), NOW + timedelta(days=1))

    resolved = AlertNotice.objects.get(event=AlertEvent.RESOLVED)
    assert resolved.payload["headline"] == (
        "Kvitka Flowers: the over budget alert for December 2026 is resolved"
    )
    assert resolved.payload["detail"] == detail
    assert resolved.payload["text"] == (
        "\N{WHITE HEAVY CHECK MARK} <b>Kvitka Flowers: the over budget alert for December 2026 "
        f"is resolved</b>\n{detail}"
    )
    assert resolved.payload["day"] == next_day.isoformat()
    over = PacingAlert.objects.get(client=kvitka, kind=PacingAlert.Kind.OVER)
    assert resolved.payload["resolution"] == over.resolution


def test_a_pace_that_could_not_be_worked_out_is_said_so(kvitka: Client) -> None:
    row = replace(pacing_row("kvitka", PacingStatus.OVER), pacing=None)

    receive_pacing(DAY, (row,), NOW)

    (notice,) = _notices()
    assert notice.payload["detail"] == "Its pace through 2 December could not be worked out."
    assert notice.payload["pacing"] is None
    assert str(notice) == "Kvitka Flowers 2026-12 over budget (open): opened"


def test_a_resolution_without_its_day_is_a_bug_not_a_message(kvitka: Client) -> None:
    _over(kvitka)
    alert = PacingAlert.objects.get()

    with pytest.raises(ValueError, match=f"the alert {alert.pk} has no day it resolved"):
        payload(alert, AlertEvent.RESOLVED)


def test_a_name_with_markup_is_escaped_in_the_message_only(manager: User) -> None:
    client = Client.objects.create(
        slug="smith", name="Smith & Sons <Shop>", account_manager=manager
    )

    _over(client)

    (notice,) = _notices()
    assert notice.payload["client_name"] == "Smith & Sons <Shop>"
    assert notice.payload["headline"] == "Smith & Sons <Shop> is over budget in December 2026"
    assert str(notice.payload["text"]).startswith(
        f"{WARNING} <b>Smith &amp; Sons &lt;Shop&gt; is over budget in December 2026</b>"
    )


def test_the_same_day_again_or_an_older_one_leaves_no_new_notice(kvitka: Client) -> None:
    _over(kvitka)
    _over(kvitka)
    receive_pacing(
        date(2026, 12, 1), (pacing_row("kvitka", PacingStatus.ON_TRACK, date(2026, 12, 1)),), NOW
    )

    assert len(_notices()) == 1


def test_the_end_to_end_check_expects_what_the_app_writes(kvitka: Client) -> None:
    check = load_script("check_alerts")
    for day, status, spend, pacing in [
        (2, "over", "60000.00", "1.431"),
        (3, "on_track", "62000.00", "0.986"),
    ]:
        document = {"rows": [check.pacing_row(day, status, spend, pacing)]}
        through = date(2026, 12, day)
        receive_pacing(through, parse_pacing_document(document, through, "the check"), NOW)

    opened, resolved = (notice.payload["text"] for notice in _notices())
    assert (opened, resolved) == (check.OPENED, check.RESOLVED)


def test_where_alerts_stay_on_the_pages_no_notice_is_kept(kvitka: Client) -> None:
    with override_settings(ADSPEND_ALERTS=None):
        _over(kvitka)

    assert PacingAlert.objects.count() == 1
    assert not AlertNotice.objects.exists()


# Delivering them


class N8n:
    """n8n's webhook: records each request, and answers from a list, the last answer repeated."""

    def __init__(self, *answers: int | Exception) -> None:
        self.answers = list(answers) or [200]
        self.requests: list[httpx2.Request] = []
        # Set each time it takes a notice.
        self.took = threading.Event()

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        if answer >= 400:
            return httpx2.Response(answer, json={"message": "Error"})
        self.took.set()
        return httpx2.Response(answer, json={"message_id": len(self.requests)})

    def client(self) -> httpx2.Client:
        return httpx2.Client(transport=httpx2.MockTransport(self.handle))

    def claims(self, index: int = -1) -> dict[str, Any]:
        """The request's claims, checked as n8n's webhook checks them, HS256 with the shared
        key, but for the expiry: these tests' clock is in the past."""
        token = self.requests[index].headers["authorization"].removeprefix("Bearer ")
        claims: dict[str, Any] = jwt.decode(
            token,
            SECRET,
            algorithms=["HS256"],
            issuer=relay.ISSUER,
            options={"verify_exp": False},
        )
        return claims


def test_the_relay_waits_for_n8n_no_longer_than_its_lease() -> None:
    with relay.http_client() as http:
        assert http.timeout.read == relay.TIMEOUT.total_seconds()
    assert relay.LEASE > relay.TIMEOUT


def _relay(n8n: N8n, at: datetime) -> relay.Relayed:
    with n8n.client() as http:
        return relay.relay(ALERTS, http, lambda: at)


def test_a_due_notice_is_sent_signed_and_marked_sent(kvitka: Client) -> None:
    _over(kvitka)
    n8n = N8n()

    relayed = _relay(n8n, NOW + timedelta(seconds=5))

    (notice,) = _notices()
    assert relayed == relay.Relayed(sent=1)
    assert (notice.sent_at, notice.attempts, notice.last_error) == (
        NOW + timedelta(seconds=5),
        1,
        "",
    )
    (request,) = n8n.requests
    assert (request.method, str(request.url), request.content) == ("POST", URL, b"{}")
    assert request.headers["user-agent"].startswith("adspend-web/")
    claims = n8n.claims()
    assert {key: claims[key] for key in notice.payload} == notice.payload
    assert claims["jti"] == f"alert-notice-{notice.pk}"
    assert claims["exp"] - claims["iat"] == 300
    assert _relay(n8n, NOW + timedelta(hours=1)) == relay.Relayed()  # sent once only


def test_n8n_refuses_a_token_signed_with_another_key_or_too_old(kvitka: Client) -> None:
    _over(kvitka)
    notice = AlertNotice.objects.get()
    fresh = relay.sign(notice, SECRET, timezone.now())
    stale = relay.sign(notice, SECRET, timezone.now() - timedelta(minutes=6))
    forged = relay.sign(notice, "another-key-another-key-another-key-0000", timezone.now())

    assert jwt.decode(fresh, SECRET, algorithms=["HS256"])["event"] == "alert.opened"
    with pytest.raises(jwt.ExpiredSignatureError):
        jwt.decode(stale, SECRET, algorithms=["HS256"])
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(forged, SECRET, algorithms=["HS256"])


def test_a_notice_n8n_does_not_take_waits_longer_each_time_then_is_given_up(
    kvitka: Client,
) -> None:
    _over(kvitka)
    n8n = N8n(500)
    at = NOW
    waits = []

    for _ in range(relay.MAX_ATTEMPTS):
        relayed = _relay(n8n, at)
        notice = AlertNotice.objects.get()
        if notice.gave_up_at is None:
            assert relayed == relay.Relayed(waiting=1)
            waits.append(notice.next_attempt_at - at)
            at = notice.next_attempt_at
        else:
            assert relayed == relay.Relayed(given_up=1)

    minutes = [wait.total_seconds() / 60 for wait in waits]
    assert minutes == [0.5, 1, 2, 4, 8, 16, 32]
    assert (notice.attempts, notice.gave_up_at, notice.sent_at) == (relay.MAX_ATTEMPTS, at, None)
    assert notice.last_error == 'n8n answered 500: {"message":"Error"}'
    assert _relay(n8n, at + timedelta(days=1)) == relay.Relayed()
    assert len(n8n.requests) == relay.MAX_ATTEMPTS
    assert relay.wait_after(12) == relay.LONGEST_WAIT


def test_when_n8n_cannot_be_reached_the_round_stops_without_trying_the_rest(
    kvitka: Client, nordic: Client
) -> None:
    receive_pacing(
        DAY,
        (
            pacing_row("kvitka", PacingStatus.OVER),
            pacing_row("nordic-gear", PacingStatus.NO_BUDGET),
        ),
        NOW,
    )
    n8n = N8n(httpx2.ConnectError("Connection refused"))

    relayed = _relay(n8n, NOW)

    first, second = _notices()
    assert relayed == relay.Relayed(waiting=1)
    assert (first.attempts, first.next_attempt_at) == (1, NOW + relay.FIRST_WAIT)
    assert first.last_error == f"n8n could not be reached at {URL}: Connection refused"
    assert (second.attempts, second.next_attempt_at) == (0, NOW)


def test_a_resolution_waits_for_its_opening(kvitka: Client) -> None:
    _over(kvitka)
    receive_pacing(NEXT_DAY, (pacing_row("kvitka", PacingStatus.ON_TRACK, NEXT_DAY),), NOW)
    n8n = N8n(500, 200)

    first_round = _relay(n8n, NOW)
    second_round = _relay(n8n, NOW + relay.FIRST_WAIT)

    assert first_round == relay.Relayed(waiting=1)
    assert second_round == relay.Relayed(sent=2)
    events = [n8n.claims(index)["event"] for index in range(3)]
    assert events == ["alert.opened", "alert.opened", "alert.resolved"]


def test_a_notice_being_delivered_is_not_taken_again_until_its_lease_runs_out(
    kvitka: Client,
) -> None:
    _over(kvitka)

    taken = relay.claim(NOW)
    again = relay.claim(NOW + relay.LEASE - timedelta(seconds=1))
    after_the_lease = relay.claim(NOW + relay.LEASE)

    assert taken is not None
    assert again is None
    assert after_the_lease is not None
    assert after_the_lease.attempts == 2


@pytest.mark.django_db(transaction=True)
def test_relays_claiming_at_the_same_moment_take_each_notice_once() -> None:
    manager = User.objects.create_user("max")
    clients = [
        Client.objects.create(slug=f"client-{n}", name=f"Client {n}", account_manager=manager)
        for n in range(3)
    ]
    receive_pacing(DAY, tuple(pacing_row(c.slug, PacingStatus.OVER) for c in clients), NOW)
    start = threading.Barrier(8)
    taken: list[int] = []

    def take() -> None:
        try:
            start.wait()
            notice = relay.claim(NOW)
            if notice is not None:
                taken.append(notice.pk)
        finally:
            connection.close()

    threads = [threading.Thread(target=take) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(taken) == sorted(AlertNotice.objects.values_list("pk", flat=True))
    assert AlertNotice.objects.filter(attempts=1).count() == 3


# Straight to Telegram

BOT_TOKEN = "1234567890:AAtests-only-bot-token-tests-only"
CHAT = "-1001234567890"
TELEGRAM = TelegramAlerts(CHAT, BOT_TOKEN, "https://api.telegram.org")


class BotApi:
    """Telegram's Bot API: records each request, and answers from a list, the last repeated."""

    def __init__(self, *answers: httpx2.Response | Exception) -> None:
        self.answers = list(answers) or [httpx2.Response(200, json={"ok": True, "result": {}})]
        self.requests: list[httpx2.Request] = []

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def relay(self, at: datetime, channel: TelegramAlerts = TELEGRAM) -> relay.Relayed:
        with httpx2.Client(transport=httpx2.MockTransport(self.handle)) as http:
            return relay.relay(channel, http, lambda: at)


def test_a_due_notice_goes_to_the_chat_in_telegrams_html(kvitka: Client) -> None:
    _over(kvitka)
    bot = BotApi()

    relayed = bot.relay(NOW + timedelta(seconds=5))

    (notice,) = _notices()
    (request,) = bot.requests
    assert relayed == relay.Relayed(sent=1)
    assert notice.sent_at == NOW + timedelta(seconds=5)
    assert (request.method, str(request.url)) == (
        "POST",
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
    )
    assert json.loads(request.content) == {
        "chat_id": CHAT,
        "text": notice.payload["text"],
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    }


REFUSED = httpx2.Response(
    400, json={"ok": False, "error_code": 400, "description": "Bad Request: chat not found"}
)


@pytest.mark.parametrize(
    ("answer", "outcome", "problem"),
    [
        (REFUSED, relay.Relayed(waiting=1), "Telegram answered 400: Bad Request: chat not found"),
        (
            httpx2.Response(502, text="<html>Bad Gateway</html>"),
            relay.Relayed(waiting=1),
            "Telegram answered 502: Bad Gateway",
        ),
        (
            httpx2.Response(200, json={"ok": False, "description": "Forbidden: bot was kicked"}),
            relay.Relayed(waiting=1),
            "Telegram answered 200: Forbidden: bot was kicked",
        ),
        (
            httpx2.ConnectError(f"cannot reach https://api.telegram.org/bot{BOT_TOKEN}/x"),
            relay.Relayed(waiting=1),
            "Telegram could not be reached: cannot reach https://api.telegram.org/bot<token>/x",
        ),
    ],
)
def test_telegrams_refusal_is_kept_in_its_words_and_never_with_the_token(
    kvitka: Client,
    caplog: pytest.LogCaptureFixture,
    answer: httpx2.Response | Exception,
    outcome: relay.Relayed,
    problem: str,
) -> None:
    _over(kvitka)

    relayed = BotApi(answer).relay(NOW)

    notice = AlertNotice.objects.get()
    assert relayed == outcome
    assert notice.last_error == problem
    assert notice.next_attempt_at == NOW + relay.FIRST_WAIT
    # Nothing logged repeats the URL, the HTTP client's own line for each request included.
    assert caplog.records
    assert BOT_TOKEN not in caplog.text


def test_the_http_clients_request_lines_are_not_logged() -> None:
    assert not logging.getLogger("httpx2").isEnabledFor(logging.INFO)
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)


def test_what_the_relay_posts_is_what_telegram_takes(kvitka: Client, manager: User) -> None:
    """Against the fake Telegram that CI's alerts job uses, which parses the HTML as Telegram
    does: a name with markup in it, and an opening and its resolution, in order."""
    fake_telegram = load_script("fake_telegram")
    server = fake_telegram.serve("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    channel = replace(TELEGRAM, api_url=f"http://127.0.0.1:{server.server_address[1]}")
    try:
        kvitka.name = "Kvitka <Flowers> & Co"
        kvitka.save()
        _over(kvitka)
        receive_pacing(NEXT_DAY, (pacing_row(kvitka.slug, PacingStatus.ON_TRACK, NEXT_DAY),), NOW)
        with httpx2.Client(timeout=10) as http:
            relayed = relay.relay(channel, http, lambda: NOW + timedelta(days=1))
            taken = http.get(f"{channel.api_url}/messages").json()
    finally:
        server.shutdown()
        server.server_close()

    opening, resolution = _notices()
    assert relayed == relay.Relayed(sent=2)
    assert [(m["token"], m["chat_id"], m["text"]) for m in taken] == [
        (BOT_TOKEN, CHAT, opening.payload["text"]),
        (BOT_TOKEN, CHAT, resolution.payload["text"]),
    ]
    assert "Kvitka &lt;Flowers&gt; &amp; Co" in taken[0]["text"]


# Delivered when the daily run asks

API_TOKEN = "a-local-token-of-at-least-32-characters"


def _ask(bot: BotApi, monkeypatch: pytest.MonkeyPatch, alerts: object = TELEGRAM) -> Any:
    monkeypatch.setattr(
        relay, "http_client", lambda: httpx2.Client(transport=httpx2.MockTransport(bot.handle))
    )
    with override_settings(ADSPEND_API_TOKEN=API_TOKEN, ADSPEND_ALERTS=alerts):
        answer = Browser().post(
            "/api/v1/alerts/deliver",
            data="{}",
            content_type="application/json",
            headers={"Authorization": f"Bearer {API_TOKEN}"},
        )
    assert answer.status_code == 200
    return answer.json()


def test_the_daily_runs_request_delivers_what_is_due(
    kvitka: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    _over(kvitka)
    AlertNotice.objects.update(next_attempt_at=timezone.now())
    bot = BotApi()

    answer = _ask(bot, monkeypatch)

    assert answer == {"delivering": True, "sent": 1, "given_up": 0, "waiting": 0, "problem": ""}
    assert len(bot.requests) == 1
    assert AlertNotice.objects.get().sent_at is not None


def test_what_still_waits_is_counted_with_the_oldest_ones_problem(
    kvitka: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    _over(kvitka)
    AlertNotice.objects.update(next_attempt_at=timezone.now())

    answer = _ask(BotApi(REFUSED), monkeypatch)

    assert answer == {
        "delivering": True,
        "sent": 0,
        "given_up": 0,
        "waiting": 1,
        "problem": "Telegram answered 400: Bad Request: chat not found",
    }


def test_a_notice_given_up_answers_its_problem_when_none_waits(
    kvitka: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    _over(kvitka)
    AlertNotice.objects.update(next_attempt_at=timezone.now(), attempts=relay.MAX_ATTEMPTS - 1)

    answer = _ask(BotApi(REFUSED), monkeypatch)

    assert answer == {
        "delivering": True,
        "sent": 0,
        "given_up": 1,
        "waiting": 0,
        "problem": "Telegram answered 400: Bad Request: chat not found",
    }


def test_the_request_starts_nothing_once_its_time_is_up(
    kvitka: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    _over(kvitka)
    AlertNotice.objects.update(next_attempt_at=timezone.now())
    monkeypatch.setattr(views, "DELIVERY_BUDGET_S", 0.0)
    bot = BotApi()

    answer = _ask(bot, monkeypatch)

    assert (answer["sent"], answer["waiting"], bot.requests) == (0, 1, [])


def test_where_alerts_stay_on_the_pages_the_request_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer = _ask(BotApi(), monkeypatch, alerts=None)

    assert answer == {"delivering": False, "sent": 0, "given_up": 0, "waiting": 0, "problem": ""}


# The command


@pytest.fixture
def n8n(monkeypatch: pytest.MonkeyPatch) -> N8n:
    """n8n behind the relay command's HTTP client. The command's rounds keep their connection
    to the database: closing it would end the transaction each test runs in."""
    fake = N8n()
    monkeypatch.setattr(relay, "http_client", fake.client)
    monkeypatch.setattr(relay_alerts, "close_old_connections", lambda: None)
    return fake


def _command(*arguments: str) -> str:
    out = io.StringIO()
    call_command("relay_alerts", *arguments, stdout=out)
    return out.getvalue()


def test_the_command_once_delivers_what_is_due(kvitka: Client, n8n: N8n) -> None:
    _over(kvitka)
    AlertNotice.objects.update(next_attempt_at=timezone.now())

    out = _command("--once")

    assert out == "alert notices: 1 sent, 0 to try again, 0 given up\n"
    assert AlertNotice.objects.get().sent_at is not None


def test_the_command_once_fails_when_a_notice_was_not_delivered(kvitka: Client, n8n: N8n) -> None:
    _over(kvitka)
    AlertNotice.objects.update(next_attempt_at=timezone.now())
    n8n.answers = [403]

    with pytest.raises(CommandError, match="some alert notices were not delivered"):
        _command("--once")


@pytest.mark.parametrize(
    ("alerts", "arguments", "message"),
    [
        (None, ["--once"], "alerts are not sent from here: set ADSPEND_WEB_ALERTS_URL"),
        (ALERTS, ["--every", "0"], "--every is a number of seconds above 0"),
    ],
)
def test_the_command_says_what_it_lacks(
    alerts: N8nAlerts | None, arguments: list[str], message: str
) -> None:
    with override_settings(ADSPEND_ALERTS=alerts), pytest.raises(CommandError, match=message):
        _command(*arguments)


def test_the_command_runs_rounds_until_it_is_stopped(kvitka: Client, n8n: N8n) -> None:
    _over(kvitka)
    AlertNotice.objects.update(next_attempt_at=timezone.now())
    handler = signal.getsignal(signal.SIGTERM)

    def stop_after_the_first_notice() -> None:
        if n8n.took.wait(timeout=10):
            os.kill(os.getpid(), signal.SIGTERM)

    stopper = threading.Thread(target=stop_after_the_first_notice)
    stopper.start()
    out = _command("--every", "0.05")
    stopper.join(timeout=10)

    assert out.splitlines()[0] == f"relaying alert notices to {URL} every 0.05 s"
    assert "alert notices: 1 sent, 0 to try again, 0 given up" in out
    assert out.splitlines()[-1] == "stopped"
    assert signal.getsignal(signal.SIGTERM) is handler


# The leads see how each was delivered


def test_a_lead_reads_the_notices_in_the_admin(lead: User, kvitka: Client) -> None:
    _over(kvitka)
    lead.is_staff = True
    lead.save()
    browser = Browser()
    browser.force_login(lead)

    listed = browser.get("/admin/pacing/alertnotice/")
    notice = AlertNotice.objects.get()

    assert listed.status_code == 200
    assert "Kvitka Flowers" in listed.content.decode()
    assert browser.post(f"/admin/pacing/alertnotice/{notice.pk}/change/", {}).status_code == 403
