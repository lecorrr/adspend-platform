"""Delivering alert notices to n8n: the relay's half of the outbox.

A notice waits in the database, written with the alert change it reports. The relay takes the
next one that is due in a short transaction, and marks it as being delivered for a while, so a
second relay leaves it alone. It then posts it to n8n's webhook outside any transaction, signed:
the request carries a JWT (HS256) whose claims are the notice itself, and n8n's workflow checks
the signature and reads nothing else. n8n answers once Telegram has the message.

Anything but a 2xx answer is a failure, tried again after a wait that doubles each time, then
given up and kept for the admin. Delivery is at least once: a relay stopped between n8n's answer
and its own write sends that notice again. A notice waits for any earlier one about the same
alert, so a resolution never arrives before its opening.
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
from adspend.web.config import AlertSettings
from adspend.web.pacing.models import AlertNotice

log = logging.getLogger(__name__)

ISSUER = "adspend-web"
# n8n answers when Telegram has; its Telegram node tries three times, a few seconds apart.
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
    # n8n answered, but not with a success: this notice waits, the next one is tried.
    FAILED = "failed"
    # n8n did not answer at all: the round stops, and the others wait without an attempt.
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
    configured: AlertSettings,
    http: httpx2.Client,
    now: Callable[[], datetime],
    keep_going: Callable[[], bool] = lambda: True,
) -> Relayed:
    """Delivers every notice that is due, one at a time, until none is left, n8n is down, or
    `keep_going` says to stop."""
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
    notice: AlertNotice, configured: AlertSettings, http: httpx2.Client, now: Callable[[], datetime]
) -> Outcome:
    """Posts one claimed notice and records how it went."""
    token = sign(notice, configured.secret, now())
    headers = {"Authorization": f"Bearer {token}", "User-Agent": f"adspend-web/{__version__}"}
    try:
        response = http.post(configured.url, json={}, headers=headers)
    except httpx2.HTTPError as e:
        problem = f"n8n could not be reached at {configured.url}: {str(e) or type(e).__name__}"
        return _failed(notice, problem, now(), Outcome.UNREACHABLE)
    if response.is_success:
        notice.sent_at = now()
        notice.last_error = ""
        notice.save(update_fields=["sent_at", "last_error"])
        log.info("alert notice %d sent: %s", notice.pk, notice.event)
        return Outcome.SENT
    problem = f"n8n answered {response.status_code}: {response.text.strip()[:300]}"
    return _failed(notice, problem, now(), Outcome.FAILED)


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
