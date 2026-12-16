"""Delivering alert notices: the relay's half of the outbox.

A notice waits in the database, written with the alert change it reports. The relay takes the
next one that is due in a short transaction, and marks it as being delivered for a while, so a
second relay leaves it alone. It then posts it outside any transaction, to one of two places:

- n8n's webhook, signed: the request carries a JWT (HS256) whose claims are the notice itself,
  and n8n's workflow checks the signature and reads nothing else. n8n answers once Telegram has
  the message.
- Telegram's Bot API, where no n8n runs: the notice's text, already in Telegram's HTML, to the
  one chat. The bot's token is part of the URL, so no message or log line here repeats the URL.

Anything but a success is a failure, tried again after a wait that doubles each time, then given
up and kept for the admin. Delivery is at least once: a relay stopped between the answer and its
own write sends that notice again. A notice waits for any earlier one about the same alert, so a
resolution never arrives before its opening.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

import httpx2
import jwt
from django.db import transaction
from django.db.models import Exists, OuterRef

from adspend import __version__
from adspend.web.config import AlertChannel, N8nAlerts, TelegramAlerts
from adspend.web.pacing.models import AlertNotice

log = logging.getLogger(__name__)

ISSUER = "adspend-web"
# n8n answers when Telegram has; its Telegram node tries three times, a few seconds apart.
# Telegram itself answers in well under a second.
TIMEOUT = timedelta(seconds=30)
# A notice being delivered is left alone this long; longer than any one attempt can take.
LEASE = TIMEOUT + timedelta(minutes=1)
# Short-lived, so a token seen on the way cannot be sent again for long.
TOKEN_LIFETIME = timedelta(minutes=5)
MAX_ATTEMPTS = 8
FIRST_WAIT = timedelta(seconds=30)
LONGEST_WAIT = timedelta(hours=1)


class Outcome(StrEnum):
    SENT = "sent"
    # n8n or Telegram answered, but not with a success: this notice waits, the next one is tried.
    FAILED = "failed"
    # Nothing answered at all: the round stops, and the others wait without an attempt.
    UNREACHABLE = "unreachable"
    GIVEN_UP = "given up"


@dataclass(frozen=True, slots=True)
class Relayed:
    sent: int = 0
    # Not delivered this time; such a notice is tried again later.
    waiting: int = 0
    given_up: int = 0

    @property
    def tried(self) -> int:
        return self.sent + self.waiting + self.given_up

    @property
    def failed(self) -> int:
        return self.waiting + self.given_up


def http_client() -> httpx2.Client:
    return httpx2.Client(timeout=TIMEOUT.total_seconds())


def relay(
    configured: AlertChannel,
    http: httpx2.Client,
    now: Callable[[], datetime],
    keep_going: Callable[[], bool] = lambda: True,
) -> Relayed:
    """Delivers every notice that is due, one at a time, until none is left, the other side is
    down, or `keep_going` says to stop."""
    counts = {outcome: 0 for outcome in Outcome}
    while keep_going() and (notice := claim(now())) is not None:
        outcome = deliver(notice, configured, http, now)
        counts[outcome] += 1
        if outcome is Outcome.UNREACHABLE:
            break
    return Relayed(
        sent=counts[Outcome.SENT],
        waiting=counts[Outcome.FAILED] + counts[Outcome.UNREACHABLE],
        given_up=counts[Outcome.GIVEN_UP],
    )


def claim(at: datetime) -> AlertNotice | None:
    """The next notice that is due, marked as being delivered; None when there is none."""
    earlier = AlertNotice.objects.filter(
        alert_id=OuterRef("alert_id"),
        pk__lt=OuterRef("pk"),
        sent_at__isnull=True,
        gave_up_at__isnull=True,
    )
    with transaction.atomic():
        notice = (
            AlertNotice.objects.select_for_update(skip_locked=True)
            .filter(sent_at__isnull=True, gave_up_at__isnull=True, next_attempt_at__lte=at)
            .exclude(Exists(earlier))
            .order_by("pk")
            .first()
        )
        if notice is None:
            return None
        notice.attempts += 1
        notice.next_attempt_at = at + LEASE
        notice.save(update_fields=["attempts", "next_attempt_at"])
    return notice


def deliver(
    notice: AlertNotice, configured: AlertChannel, http: httpx2.Client, now: Callable[[], datetime]
) -> Outcome:
    """Posts one claimed notice and records how it went."""
    match configured:
        case N8nAlerts():
            outcome, problem = _to_n8n(notice, configured, http, now())
        case TelegramAlerts():
            outcome, problem = _to_telegram(notice, configured, http)
    if outcome is not Outcome.SENT:
        return _failed(notice, problem, now(), outcome)
    notice.sent_at = now()
    notice.last_error = ""
    notice.save(update_fields=["sent_at", "last_error"])
    log.info("alert notice %d sent: %s", notice.pk, notice.event)
    return Outcome.SENT


def _to_n8n(
    notice: AlertNotice, configured: N8nAlerts, http: httpx2.Client, at: datetime
) -> tuple[Outcome, str]:
    token = sign(notice, configured.secret, at)
    headers = {"Authorization": f"Bearer {token}", "User-Agent": f"adspend-web/{__version__}"}
    try:
        response = http.post(configured.url, json={}, headers=headers)
    except httpx2.HTTPError as e:
        problem = f"n8n could not be reached at {configured.url}: {str(e) or type(e).__name__}"
        return Outcome.UNREACHABLE, problem
    if response.is_success:
        return Outcome.SENT, ""
    return Outcome.FAILED, f"n8n answered {response.status_code}: {response.text.strip()[:300]}"


def _to_telegram(
    notice: AlertNotice, configured: TelegramAlerts, http: httpx2.Client
) -> tuple[Outcome, str]:
    text = notice.payload.get("text")
    if not isinstance(text, str) or not text:
        raise ValueError(f"alert notice {notice.pk} has no text to post")
    message = {
        "chat_id": configured.chat,
        "text": text,
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    }
    url = f"{configured.api_url}/bot{configured.token}/sendMessage"
    try:
        response = http.post(
            url, json=message, headers={"User-Agent": f"adspend-web/{__version__}"}
        )
    except httpx2.HTTPError as e:
        reason = (str(e) or type(e).__name__).replace(configured.token, "<token>")
        return Outcome.UNREACHABLE, f"Telegram could not be reached: {reason}"
    try:
        answer = response.json()
    except ValueError:
        answer = None
    if response.is_success and isinstance(answer, dict) and answer.get("ok") is True:
        return Outcome.SENT, ""
    said = answer.get("description") if isinstance(answer, dict) else None
    detail = said if isinstance(said, str) and said else response.reason_phrase
    return Outcome.FAILED, f"Telegram answered {response.status_code}: {detail[:300]}"


def sign(notice: AlertNotice, secret: str, at: datetime) -> str:
    """The notice as a JWT: the registered claims, then the notice's own fields."""
    issued = int(at.timestamp())
    claims = {
        "iss": ISSUER,
        "iat": issued,
        "exp": issued + int(TOKEN_LIFETIME.total_seconds()),
        "jti": f"alert-notice-{notice.pk}",
        **notice.payload,
    }
    return jwt.encode(claims, secret, algorithm="HS256")


def wait_after(attempts: int) -> timedelta:
    """How long a notice waits after its `attempts`-th attempt failed."""
    return min(FIRST_WAIT * (1 << max(attempts - 1, 0)), LONGEST_WAIT)


def _failed(notice: AlertNotice, problem: str, at: datetime, outcome: Outcome) -> Outcome:
    notice.last_error = problem
    if notice.attempts >= MAX_ATTEMPTS:
        notice.gave_up_at = at
        log.warning(
            "alert notice %d given up after %d attempts: %s", notice.pk, notice.attempts, problem
        )
        outcome = Outcome.GIVEN_UP
    else:
        notice.next_attempt_at = at + wait_after(notice.attempts)
        log.warning("alert notice %d not delivered, tried again later: %s", notice.pk, problem)
    notice.save(update_fields=["last_error", "gave_up_at", "next_attempt_at"])
    return outcome
