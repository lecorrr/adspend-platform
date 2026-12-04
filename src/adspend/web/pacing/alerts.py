"""Receiving a day's pacing: store it, then open and resolve alerts.

Only the newest day moves the alerts. The same day sent again replaces its snapshots and finds
the alerts already as they should be; an older day sent late is stored and changes nothing else.
So a repeated or delayed run is harmless. Where alerts are sent on, each one that opens or
resolves leaves a notice in the same transaction, for the relay to deliver.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime

from django.conf import settings
from django.db import connection, transaction
from django.db.models import QuerySet

from adspend.core.pacing import PacingRow, PacingStatus
from adspend.web.clients.models import Client
from adspend.web.pacing import notices
from adspend.web.pacing.models import PacingAlert, PacingSnapshot

ACTIVE = (PacingAlert.State.OPEN, PacingAlert.State.ACKNOWLEDGED)
_ALERTING = frozenset({PacingStatus.OVER, PacingStatus.UNDER, PacingStatus.NO_BUDGET})
# One evaluation at a time across every instance; any constant of this app's own will do.
_EVALUATION_LOCK = 0x41D5_0001


@dataclass(frozen=True, slots=True)
class Received:
    through_day: date
    clients: int
    unknown_clients: tuple[str, ...]
    opened: int
    resolved: int
    open: int
    newest: bool


class AlertNotOpen(Exception):
    """Only an open alert can be acknowledged."""


def active_alerts() -> QuerySet[PacingAlert]:
    return PacingAlert.objects.filter(state__in=ACTIVE)


@transaction.atomic
def receive_pacing(through_day: date, rows: tuple[PacingRow, ...], now: datetime) -> Received:
    """Replaces the day's snapshots with these rows and, for the newest day, updates the alerts.

    Rows for clients the app does not have are left out and named in the result.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_EVALUATION_LOCK])
    slugs = {row.client_id for row in rows}
    clients = {client.slug: client for client in Client.objects.filter(slug__in=slugs)}
    known = {row.client_id: row for row in rows if row.client_id in clients}
    PacingSnapshot.objects.filter(through_day=through_day).delete()
    PacingSnapshot.objects.bulk_create(
        _snapshot(clients[slug], row, now) for slug, row in known.items()
    )
    unknown = tuple(sorted(slugs - clients.keys()))
    if PacingSnapshot.objects.filter(through_day__gt=through_day).exists():
        return Received(
            through_day, len(known), unknown, 0, 0, active_alerts().count(), newest=False
        )
    # An inactive client's spend may still show this month; it raises nothing.
    alerting = {slug: row for slug, row in known.items() if clients[slug].is_active}
    opened, resolved = _evaluate(through_day, alerting, clients)
    if settings.ADSPEND_ALERTS is not None:
        notices.record(opened, resolved, now)
    return Received(
        through_day,
        len(known),
        unknown,
        len(opened),
        len(resolved),
        active_alerts().count(),
        newest=True,
    )


def acknowledge(alert_id: int, user_id: int, note: str, now: datetime) -> PacingAlert:
    """Marks an open alert as seen; it still resolves itself when the pacing changes."""
    with transaction.atomic():
        alert = PacingAlert.objects.select_for_update().get(pk=alert_id)
        if alert.state != PacingAlert.State.OPEN:
            raise AlertNotOpen(f"the alert is {alert.state}")
        alert.state = PacingAlert.State.ACKNOWLEDGED
        alert.acknowledged_by_id = user_id
        alert.acknowledged_at = now
        alert.note = note
        alert.save(
            update_fields=["state", "acknowledged_by", "acknowledged_at", "note", "updated_at"]
        )
    return alert


def _evaluate(
    through_day: date, rows: Mapping[str, PacingRow], clients: Mapping[str, Client]
) -> tuple[list[PacingAlert], list[PacingAlert]]:
    """The alerts that opened and those that resolved."""
    month = through_day.replace(day=1)
    still_active: set[tuple[int, date, str]] = set()
    resolved = []
    for alert in active_alerts().select_for_update().select_related("client"):
        row = rows.get(alert.client.slug)
        if row is not None and alert.month == month and row.status.value == alert.kind:
            alert.last_seen_on = through_day
            alert.latest_pacing = row.pacing
            alert.save(update_fields=["last_seen_on", "latest_pacing", "updated_at"])
            still_active.add((alert.client_id, alert.month, alert.kind))
            continue
        alert.state = PacingAlert.State.RESOLVED
        alert.resolved_on = through_day
        alert.resolution = _resolution(alert, row, month)
        alert.save(update_fields=["state", "resolved_on", "resolution", "updated_at"])
        resolved.append(alert)
    new = [
        PacingAlert(
            client=clients[slug],
            month=row.month,
            kind=row.status.value,
            opened_on=through_day,
            last_seen_on=through_day,
            pacing_at_open=row.pacing,
            latest_pacing=row.pacing,
        )
        for slug, row in rows.items()
        if row.status in _ALERTING
        and (clients[slug].pk, row.month, row.status.value) not in still_active
    ]
    PacingAlert.objects.bulk_create(new)
    return new, resolved


def _resolution(alert: PacingAlert, row: PacingRow | None, month: date) -> str:
    """Why an alert the newest pacing no longer bears out is over."""
    if alert.month < month:
        return PacingAlert.Resolution.MONTH_ENDED
    if row is None:
        return PacingAlert.Resolution.NO_DATA
    if row.status is PacingStatus.ON_TRACK:
        return PacingAlert.Resolution.BACK_ON_TRACK
    return PacingAlert.Resolution.CHANGED


def _snapshot(client: Client, row: PacingRow, now: datetime) -> PacingSnapshot:
    return PacingSnapshot(
        client=client,
        through_day=row.through_day,
        month=row.month,
        days_elapsed=row.days_elapsed,
        days_in_month=row.days_in_month,
        budget_uah=row.budget_uah,
        spend_to_date_uah=row.spend_to_date_uah,
        expected_to_date_uah=row.expected_to_date_uah,
        pacing=row.pacing,
        projected_spend_uah=row.projected_spend_uah,
        status=row.status.value,
        received_at=now,
    )
