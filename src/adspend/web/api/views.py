"""The API's endpoints: the clients, the budgets and the contract terms the jobs read, and the
day's pacing the daily job sends. Each answers JSON, errors included: {"error": "..."}."""

import json
import logging
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from functools import wraps

from django.http import HttpRequest, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from pydantic import ValidationError

from adspend.core.errors import ConfigError
from adspend.core.pacing import parse_pacing_document
from adspend.web.api.auth import Forbidden, Unauthenticated, VerifierUnavailable, caller
from adspend.web.api.documents import (
    billing_terms_document,
    budgets_document,
    clients_document,
)
from adspend.web.pacing.alerts import receive_pacing

log = logging.getLogger(__name__)

type ApiView = Callable[..., JsonResponse]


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
