"""The API's endpoints: the clients, the budgets and the contract terms the jobs read, the day's
pacing the daily job sends and the alerts it then asks the app to deliver, and the health the
watchdog reads. Each answers JSON, errors included: {"error": "..."}."""

import json
import logging
import threading
import time
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from functools import wraps

from django.conf import settings
from django.db.models import Max
from django.http import HttpRequest, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from pydantic import ValidationError

from adspend import __version__
from adspend.core.dates import AGENCY_TIMEZONE, expected_through
from adspend.core.errors import ConfigError
from adspend.core.pacing import parse_pacing_document
from adspend.web.api.auth import Forbidden, Unauthenticated, VerifierUnavailable, caller
from adspend.web.api.documents import (
    billing_terms_document,
    budgets_document,
    clients_document,
)
from adspend.web.pacing import relay
from adspend.web.pacing.alerts import receive_pacing
from adspend.web.pacing.models import AlertNotice, PacingSnapshot

log = logging.getLogger(__name__)

type ApiView = Callable[..., JsonResponse]

# How long one call delivers alert notices before it answers. Cloud Run ends a request after 60
# seconds, and the attempt in flight at the end may still take the relay's whole timeout.
DELIVERY_BUDGET_S = 20.0


def _error(status: int, message: str) -> JsonResponse:
    response = JsonResponse({"error": message}, status=status)
    if status == 401:
        response["WWW-Authenticate"] = "Bearer"
    return response


def api(method: str) -> Callable[[ApiView], ApiView]:
    """One HTTP method, a caller the API accepts, and JSON errors. Token auth, so no CSRF."""

    def decorate(view: ApiView) -> ApiView:
        @csrf_exempt
        @wraps(view)
        def wrapper(request: HttpRequest, **kwargs: object) -> JsonResponse:
            if request.method != method:
                response = _error(405, f"use {method}")
                response["Allow"] = method
                return response
            try:
                who = caller(request)
            except Unauthenticated as e:
                return _error(401, str(e))
            except Forbidden as e:
                return _error(403, str(e))
            except VerifierUnavailable as e:
                return _error(503, str(e))
            log.info("API %s %s by %s", request.method, request.path, who)
            return view(request, **kwargs)

        return wrapper

    return decorate


class NewestPacingDay:
    """The newest day of pacing in the app, read from the database only when the answer may have
    changed. Each query wakes Neon's compute, which then runs five more minutes before it stops,
    and the free plan has 100 compute hours a month: an uptime monitor asking every five minutes
    must not keep it awake. A day in time for today's due date is kept six hours; a late one half
    an hour, so pacing that lands late shows soon after; a new due date reads it again."""

    KEPT_IN_TIME_S = 6 * 60 * 60
    KEPT_LATE_S = 30 * 60

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._read: tuple[date, date | None, float] | None = None  # due date, newest day, read at

    def for_due_date(self, expected: date) -> date | None:
        with self._lock:
            now = self._clock()
            if self._read is not None:
                read_for, newest, read_at = self._read
                in_time = newest is not None and newest >= expected
                kept_s = self.KEPT_IN_TIME_S if in_time else self.KEPT_LATE_S
                if read_for == expected and now - read_at < kept_s:
                    return newest
            day: date | None = PacingSnapshot.objects.aggregate(day=Max("through_day"))["day"]
            self._read = (expected, day, now)
            return day


newest_pacing_day = NewestPacingDay()


# It changes nothing, so the CSRF check has nothing to protect; exempt, another method gets the
# API's JSON 405 rather than Django's CSRF page.
@csrf_exempt
def health(request: HttpRequest) -> JsonResponse:
    """Whether the app answers, its database with it, and whether the daily run's pacing is as new
    as it should be by now. Public, for the uptime monitor and the watchdog outside Google Cloud:
    it names the release and two days, and nothing of any client."""
    if request.method != "GET":
        response = _error(405, "use GET")
        response["Allow"] = "GET"
        return response
    expected = expected_through(timezone.now(), settings.ADSPEND_DATA_DUE, AGENCY_TIMEZONE)
    through = newest_pacing_day.for_due_date(expected)
    fresh = through is not None and through >= expected
    response = JsonResponse(
        {
            "status": "ok" if fresh else "stale",
            "version": __version__,
            "data_through": None if through is None else through.isoformat(),
            "expected_through": expected.isoformat(),
        }
    )
    response["Cache-Control"] = "no-store"
    return response


@api("GET")
def clients(request: HttpRequest) -> JsonResponse:
    try:
        document = clients_document()
    except ValidationError as e:
        log.error("an ad account breaks the accounts rules: %s", e)
        return _error(500, f"an ad account in the app breaks the accounts rules: {e}")
    if document is None:
        return _error(409, "no active client has an active ad account")
    return JsonResponse(document)


@api("GET")
def budgets(request: HttpRequest) -> JsonResponse:
    return JsonResponse(budgets_document())


@api("GET")
def billing_terms(request: HttpRequest) -> JsonResponse:
    # The database holds every rule of the terms as a constraint, so each row parses.
    return JsonResponse(billing_terms_document())


@api("PUT")
def pacing(request: HttpRequest, day: str) -> JsonResponse:
    try:
        through_day = date.fromisoformat(day)
        body = json.loads(request.body, parse_float=Decimal)
        rows = parse_pacing_document(body, through_day, "the pacing")
    except ValueError as e:
        return _error(400, f"not a pacing document: {e}")
    except ConfigError as e:
        return _error(400, str(e))
    received = receive_pacing(through_day, rows, now=timezone.now())
    log.info(
        "pacing through %s: %d clients, alerts %d opened, %d resolved, %d open%s",
        through_day,
        received.clients,
        received.opened,
        received.resolved,
        received.open,
        "" if received.newest else " (an older day: alerts unchanged)",
    )
    return JsonResponse(
        {
            "through_day": through_day.isoformat(),
            "clients": received.clients,
            "unknown_clients": list(received.unknown_clients),
            "alerts": {
                "opened": received.opened,
                "resolved": received.resolved,
                "open": received.open,
            },
        }
    )


@api("POST")
def deliver_alerts(request: HttpRequest) -> JsonResponse:
    """Delivers the alert notices that are due, for the daily run that has just sent its pacing:
    on Cloud Run no relay runs beside the app. It answers how many went, how many still wait,
    and the last problem of the oldest one waiting, or else of the one given up last."""
    configured = settings.ADSPEND_ALERTS
    if configured is None:
        return JsonResponse(
            {"delivering": False, "sent": 0, "given_up": 0, "waiting": 0, "problem": ""}
        )
    deadline = time.monotonic() + DELIVERY_BUDGET_S
    with relay.http_client() as http:
        relayed = relay.relay(configured, http, timezone.now, lambda: time.monotonic() < deadline)
    waiting = AlertNotice.objects.filter(sent_at__isnull=True, gave_up_at__isnull=True)
    count = waiting.count()
    troubled = waiting.exclude(last_error="").order_by("pk").first()
    if troubled is None and relayed.given_up:
        given_up = AlertNotice.objects.filter(gave_up_at__isnull=False)
        troubled = given_up.order_by("-gave_up_at", "-pk").first()
    log.info(
        "alert notices: %d sent, %d given up, %d waiting", relayed.sent, relayed.given_up, count
    )
    return JsonResponse(
        {
            "delivering": True,
            "sent": relayed.sent,
            "given_up": relayed.given_up,
            "waiting": count,
            "problem": troubled.last_error if troubled else "",
        }
    )
