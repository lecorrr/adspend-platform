"""What an alert's notice says, written when the alert opens or resolves.

The wording lives here, beside the alerts' rules, and travels to n8n ready to post: `text` is in
Telegram's HTML, with everything that comes from the data escaped. The plain fields beside it
are for any other channel a workflow adds.
"""

from collections.abc import Iterable
from datetime import date, datetime
from html import escape

from adspend.core.models import JsonValue
from adspend.web.pacing.models import AlertEvent, AlertNotice, PacingAlert
from adspend.web.pacing.templatetags.display import percent

# The warning sign shows as an emoji only with the selector after it.
_MARKS = {
    AlertEvent.OPENED: "\N{WARNING SIGN}\N{VARIATION SELECTOR-16}",
    AlertEvent.RESOLVED: "\N{WHITE HEAVY CHECK MARK}",
}


def record(opened: Iterable[PacingAlert], resolved: Iterable[PacingAlert], now: datetime) -> int:
    """Leaves a notice for each alert that opened or resolved; returns how many."""
    changes = [(alert, AlertEvent.OPENED) for alert in opened]
    changes += [(alert, AlertEvent.RESOLVED) for alert in resolved]
    AlertNotice.objects.bulk_create(
        AlertNotice(
            alert=alert,
            event=event,
            payload=payload(alert, event),
            created_at=now,
            next_attempt_at=now,
        )
        for alert, event in changes
    )
    return len(changes)


def payload(alert: PacingAlert, event: AlertEvent) -> dict[str, JsonValue]:
    """The notice's content: the facts of the change, and the message that tells it."""
    opened = event is AlertEvent.OPENED
    headline, detail = _opened(alert) if opened else _resolved(alert)
    day = alert.opened_on if opened else _resolved_on(alert)
    return {
        "event": event.value,
        "alert_id": alert.pk,
        "client_id": alert.client.slug,
        "client_name": alert.client.name,
        "month": alert.month.isoformat(),
        "kind": alert.kind,
        "day": day.isoformat(),
        "pacing": None if alert.pacing_at_open is None else str(alert.pacing_at_open),
        "resolution": alert.resolution,
        "headline": headline,
        "detail": detail,
        "text": f"{_MARKS[event]} <b>{escape(headline, quote=False)}</b>\n"
        f"{escape(detail, quote=False)}",
    }


def _opened(alert: PacingAlert) -> tuple[str, str]:
    name, month, day = alert.client.name, _month(alert.month), _day(alert.opened_on)
    if alert.kind == PacingAlert.Kind.NO_BUDGET:
        return (
            f"{name} has no budget for {month}",
            f"It has spend through {day}, so its pacing cannot be judged until the month has a "
            "budget.",
        )
    headline = f"{name} is {alert.get_kind_display()} in {month}"
    if alert.pacing_at_open is None:
        return headline, f"Its pace through {day} could not be worked out."
    return (
        headline,
        f"Through {day} it has spent {percent(alert.pacing_at_open)} of what its budget's pace "
        "expects by then.",
    )


def _resolved(alert: PacingAlert) -> tuple[str, str]:
    day = _day(_resolved_on(alert))
    headline = (
        f"{alert.client.name}: the {alert.get_kind_display()} alert for {_month(alert.month)} "
        "is resolved"
    )
    details = {
        PacingAlert.Resolution.BACK_ON_TRACK: f"Back on track as of {day}.",
        PacingAlert.Resolution.CHANGED: f"Its status changed as of {day}.",
        PacingAlert.Resolution.MONTH_ENDED: "The month has ended.",
        PacingAlert.Resolution.NO_DATA: f"No pacing came for the client as of {day}.",
    }
    return headline, details[PacingAlert.Resolution(alert.resolution)]


def _resolved_on(alert: PacingAlert) -> date:
    if alert.resolved_on is None:
        raise ValueError(f"the alert {alert.pk} has no day it resolved")
    return alert.resolved_on


def _month(first_day: date) -> str:
    return f"{first_day:%B %Y}"


def _day(day: date) -> str:
    return f"{day.day} {day:%B}"
