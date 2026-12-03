from datetime import UTC, date, datetime, timedelta

import pytest
from django.contrib.auth.models import User
from django.db import IntegrityError

from adspend.core.pacing import PacingStatus
from adspend.web.clients.models import Client
from adspend.web.pacing.alerts import AlertNotOpen, acknowledge, receive_pacing
from adspend.web.pacing.models import PacingAlert, PacingSnapshot
from tests.web.conftest import DAY, pacing_row

NOW = datetime(2026, 12, 3, 4, 20, tzinfo=UTC)
NEXT_DAY = DAY + timedelta(days=1)
OVER = PacingStatus.OVER
UNDER = PacingStatus.UNDER
ON_TRACK = PacingStatus.ON_TRACK
NO_BUDGET = PacingStatus.NO_BUDGET

pytestmark = pytest.mark.django_db


def _active() -> list[tuple[str, str, str]]:
    return sorted(
        (alert.client.slug, alert.kind, alert.state)
        for alert in PacingAlert.objects.exclude(state=PacingAlert.State.RESOLVED)
    )


def _resolutions() -> list[tuple[str, str, str]]:
    return sorted(
        (alert.client.slug, alert.kind, alert.resolution)
        for alert in PacingAlert.objects.filter(state=PacingAlert.State.RESOLVED)
    )


@pytest.mark.usefixtures("nordic")
def test_the_first_day_stores_the_pacing_and_opens_an_alert_per_client_off_pace(
    kvitka: Client,
) -> None:
    rows = (pacing_row("kvitka", OVER), pacing_row("nordic-gear", NO_BUDGET))

    received = receive_pacing(DAY, rows, NOW)

    assert (received.clients, received.opened, received.resolved, received.open) == (2, 2, 0, 2)
    assert received.newest
    assert _active() == [("kvitka", "over", "open"), ("nordic-gear", "no_budget", "open")]
    alert = PacingAlert.objects.get(client=kvitka)
    assert (alert.opened_on, alert.last_seen_on, str(alert.pacing_at_open)) == (DAY, DAY, "1.431")
    snapshot = PacingSnapshot.objects.get(client=kvitka, through_day=DAY)
    assert (snapshot.status, str(snapshot.spend_to_date_uah)) == ("over", "60000.00")
    assert snapshot.received_at == NOW


@pytest.mark.usefixtures("kvitka")
def test_a_client_on_track_raises_nothing() -> None:
    received = receive_pacing(DAY, (pacing_row("kvitka", ON_TRACK),), NOW)

    assert (received.opened, received.open) == (0, 0)
    assert PacingSnapshot.objects.count() == 1


@pytest.mark.usefixtures("kvitka")
def test_sending_the_same_day_again_changes_nothing() -> None:
    rows = (pacing_row("kvitka", OVER),)
    receive_pacing(DAY, rows, NOW)

    again = receive_pacing(DAY, rows, NOW)

    assert (again.opened, again.resolved, again.open) == (0, 0, 1)
    assert PacingAlert.objects.count() == 1
    assert PacingSnapshot.objects.count() == 1


@pytest.mark.usefixtures("kvitka")
def test_an_alert_that_still_holds_stays_open_and_follows_the_pacing() -> None:
    receive_pacing(DAY, (pacing_row("kvitka", OVER),), NOW)

    received = receive_pacing(NEXT_DAY, (pacing_row("kvitka", OVER, NEXT_DAY),), NOW)

    assert (received.opened, received.resolved, received.open) == (0, 0, 1)
    alert = PacingAlert.objects.get()
    assert (alert.opened_on, alert.last_seen_on) == (DAY, NEXT_DAY)


@pytest.mark.parametrize(
    ("then", "resolution", "still_active"),
    [
        (ON_TRACK, "back_on_track", []),
        (UNDER, "changed", [("kvitka", "under", "open")]),
    ],
)
@pytest.mark.usefixtures("kvitka")
def test_an_alert_resolves_itself_when_the_status_changes(
    then: PacingStatus, resolution: str, still_active: list[tuple[str, str, str]]
) -> None:
    receive_pacing(DAY, (pacing_row("kvitka", OVER),), NOW)

    received = receive_pacing(NEXT_DAY, (pacing_row("kvitka", then, NEXT_DAY),), NOW)

    assert received.resolved == 1
    assert _resolutions() == [("kvitka", "over", resolution)]
    assert PacingAlert.objects.get(kind="over").resolved_on == NEXT_DAY
    assert _active() == still_active


@pytest.mark.usefixtures("kvitka")
def test_a_new_month_ends_the_last_months_alerts() -> None:
    november = date(2026, 11, 30)
    receive_pacing(november, (pacing_row("kvitka", OVER, november),), NOW)

    receive_pacing(DAY, (pacing_row("kvitka", OVER, DAY),), NOW)

    assert _resolutions() == [("kvitka", "over", "month_ended")]
    # Still over in December: that is a new alert, for the new month.
    december = PacingAlert.objects.get(state=PacingAlert.State.OPEN)
    assert (december.month, december.opened_on) == (date(2026, 12, 1), DAY)


@pytest.mark.usefixtures("kvitka", "nordic")
def test_a_client_missing_from_the_pacing_has_its_alert_resolved() -> None:
    receive_pacing(DAY, (pacing_row("kvitka", OVER), pacing_row("nordic-gear", UNDER)), NOW)

    receive_pacing(NEXT_DAY, (pacing_row("kvitka", OVER, NEXT_DAY),), NOW)

    assert _resolutions() == [("nordic-gear", "under", "no_data")]
    assert _active() == [("kvitka", "over", "open")]


@pytest.mark.usefixtures("kvitka")
def test_an_older_day_sent_late_is_kept_but_moves_no_alert() -> None:
    receive_pacing(NEXT_DAY, (pacing_row("kvitka", ON_TRACK, NEXT_DAY),), NOW)

    late = receive_pacing(DAY, (pacing_row("kvitka", OVER, DAY),), NOW)

    assert not late.newest
    assert (late.opened, late.open) == (0, 0)
    assert PacingSnapshot.objects.filter(through_day=DAY).exists()


@pytest.mark.usefixtures("kvitka")
def test_rows_for_clients_the_app_does_not_have_are_named_and_left_out() -> None:
    rows = (pacing_row("kvitka", ON_TRACK), pacing_row("gone", OVER), pacing_row("ghost", OVER))

    received = receive_pacing(DAY, rows, NOW)

    assert received.unknown_clients == ("ghost", "gone")
    assert received.clients == 1
    assert PacingSnapshot.objects.count() == 1
    assert PacingAlert.objects.count() == 0


def test_an_inactive_client_is_stored_but_raises_nothing(kvitka: Client) -> None:
    receive_pacing(DAY, (pacing_row("kvitka", OVER),), NOW)
    kvitka.is_active = False
    kvitka.save()

    received = receive_pacing(NEXT_DAY, (pacing_row("kvitka", OVER, NEXT_DAY),), NOW)

    assert received.clients == 1
    assert _resolutions() == [("kvitka", "over", "no_data")]
    assert _active() == []


def test_an_acknowledged_alert_stays_acknowledged_until_it_resolves(
    kvitka: Client, manager: User
) -> None:
    receive_pacing(DAY, (pacing_row("kvitka", OVER),), NOW)
    alert = PacingAlert.objects.get()

    acknowledge(alert.pk, manager.pk, "Paused two campaigns", NOW)
    receive_pacing(NEXT_DAY, (pacing_row("kvitka", OVER, NEXT_DAY),), NOW)

    alert.refresh_from_db()
    assert (alert.state, alert.acknowledged_by, alert.note) == (
        "acknowledged",
        manager,
        "Paused two campaigns",
    )
    assert alert.last_seen_on == NEXT_DAY
    third = NEXT_DAY + timedelta(days=1)
    receive_pacing(third, (pacing_row("kvitka", ON_TRACK, third),), NOW)
    alert.refresh_from_db()
    assert (alert.state, alert.resolution) == ("resolved", "back_on_track")


@pytest.mark.usefixtures("kvitka")
@pytest.mark.parametrize("first", ["acknowledge", "resolve"])
def test_only_an_open_alert_can_be_acknowledged(manager: User, first: str) -> None:
    receive_pacing(DAY, (pacing_row("kvitka", OVER),), NOW)
    alert = PacingAlert.objects.get()
    if first == "acknowledge":
        acknowledge(alert.pk, manager.pk, "", NOW)
    else:
        receive_pacing(NEXT_DAY, (pacing_row("kvitka", ON_TRACK, NEXT_DAY),), NOW)

    with pytest.raises(AlertNotOpen, match=r"the alert is (acknowledged|resolved)"):
        acknowledge(alert.pk, manager.pk, "again", NOW)


def test_the_database_holds_one_active_alert_per_kind_whatever_the_code_does(
    kvitka: Client,
) -> None:
    receive_pacing(DAY, (pacing_row("kvitka", OVER),), NOW)

    with pytest.raises(IntegrityError, match="pacing_alerts_one_active_per_kind"):
        PacingAlert.objects.create(
            client=kvitka, month=DAY.replace(day=1), kind="over", opened_on=DAY, last_seen_on=DAY
        )
