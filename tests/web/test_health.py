"""/api/v1/health, which the uptime monitor reads every five minutes and the watchdog every
morning: public, stale once yesterday's pacing is overdue, and asking the database only when its
answer may have changed."""

from datetime import UTC, date, datetime, time
from types import SimpleNamespace

import pytest
from django.test import Client as Browser
from django.test import override_settings
from pytest_django import DjangoAssertNumQueries

from adspend import __version__
from adspend.web.api import views
from adspend.web.clients.models import Client
from adspend.web.pacing.alerts import receive_pacing
from tests.web.conftest import pacing_row

# 08:00 in Kyiv on 11 December: the pacing through the 10th has been due since 07:30.
EIGHT_IN_KYIV = datetime(2026, 12, 11, 6, 0, tzinfo=UTC)
SEVEN_IN_KYIV = datetime(2026, 12, 11, 5, 0, tzinfo=UTC)

pytestmark = pytest.mark.django_db


def _at(monkeypatch: pytest.MonkeyPatch, now: datetime) -> None:
    monkeypatch.setattr(views, "timezone", SimpleNamespace(now=lambda: now))


def _paced_through(client: Client, day: date) -> None:
    receive_pacing(day, (pacing_row(client.slug, through_day=day),), now=EIGHT_IN_KYIV)


def test_with_yesterdays_pacing_in_the_app_is_healthy(
    monkeypatch: pytest.MonkeyPatch, kvitka: Client
) -> None:
    _at(monkeypatch, EIGHT_IN_KYIV)
    _paced_through(kvitka, date(2026, 12, 9))
    _paced_through(kvitka, date(2026, 12, 10))

    answer = Browser().get("/api/v1/health")

    assert answer.status_code == 200
    assert answer.json() == {
        "status": "ok",
        "version": __version__,
        "data_through": "2026-12-10",
        "expected_through": "2026-12-10",
    }
    assert answer["Cache-Control"] == "no-store"


@pytest.mark.parametrize(
    ("now", "newest", "status", "expected"),
    [
        (EIGHT_IN_KYIV, date(2026, 12, 9), "stale", "2026-12-10"),
        # Before 07:30 the run may still be on its way, so the day before is enough.
        (SEVEN_IN_KYIV, date(2026, 12, 9), "ok", "2026-12-09"),
        (SEVEN_IN_KYIV, date(2026, 12, 8), "stale", "2026-12-09"),
    ],
)
def test_pacing_older_than_due_is_stale(
    monkeypatch: pytest.MonkeyPatch,
    kvitka: Client,
    now: datetime,
    newest: date,
    status: str,
    expected: str,
) -> None:
    _at(monkeypatch, now)
    _paced_through(kvitka, newest)

    answer = Browser().get("/api/v1/health").json()

    assert (answer["status"], answer["data_through"], answer["expected_through"]) == (
        status,
        newest.isoformat(),
        expected,
    )


def test_without_any_pacing_the_data_is_stale(monkeypatch: pytest.MonkeyPatch) -> None:
    _at(monkeypatch, EIGHT_IN_KYIV)

    answer = Browser().get("/api/v1/health").json()

    assert (answer["status"], answer["data_through"]) == ("stale", None)


@override_settings(ADSPEND_DATA_DUE=time(9, 0))
def test_the_due_time_is_a_setting(monkeypatch: pytest.MonkeyPatch, kvitka: Client) -> None:
    _at(monkeypatch, EIGHT_IN_KYIV)
    _paced_through(kvitka, date(2026, 12, 9))

    assert Browser().get("/api/v1/health").json()["status"] == "ok"


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(views, "newest_pacing_day", views.NewestPacingDay(clock=clock))
    return clock


def _status() -> tuple[str, str | None]:
    answer = Browser().get("/api/v1/health").json()
    return answer["status"], answer["data_through"]


@pytest.mark.usefixtures("kvitka")
def test_it_needs_no_sign_in_and_asks_the_database_once_while_its_answer_holds(
    monkeypatch: pytest.MonkeyPatch, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    _at(monkeypatch, EIGHT_IN_KYIV)

    with django_assert_num_queries(1):
        first = Browser().get("/api/v1/health")
    with django_assert_num_queries(0):
        second = Browser().get("/api/v1/health")

    assert (first.status_code, second.status_code) == (200, 200)


def test_late_pacing_is_looked_for_again_after_half_an_hour(
    monkeypatch: pytest.MonkeyPatch, kvitka: Client, clock: _Clock
) -> None:
    _at(monkeypatch, EIGHT_IN_KYIV)
    assert _status() == ("stale", None)

    _paced_through(kvitka, date(2026, 12, 10))
    clock.now += 29 * 60
    assert _status() == ("stale", None)
    clock.now += 2 * 60
    assert _status() == ("ok", "2026-12-10")


def test_pacing_in_time_is_read_again_after_six_hours(
    monkeypatch: pytest.MonkeyPatch,
    kvitka: Client,
    clock: _Clock,
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    _at(monkeypatch, EIGHT_IN_KYIV)
    _paced_through(kvitka, date(2026, 12, 10))
    assert _status() == ("ok", "2026-12-10")

    clock.now += 6 * 60 * 60 - 60
    with django_assert_num_queries(0):
        _status()
    clock.now += 2 * 60
    with django_assert_num_queries(1):
        _status()


def test_a_new_due_date_reads_the_database_again(
    monkeypatch: pytest.MonkeyPatch, kvitka: Client, clock: _Clock
) -> None:
    _at(monkeypatch, SEVEN_IN_KYIV)
    _paced_through(kvitka, date(2026, 12, 9))
    assert _status() == ("ok", "2026-12-09")

    # The run lands, and at 07:30 the 10th is due: the answer is read again at once.
    _paced_through(kvitka, date(2026, 12, 10))
    _at(monkeypatch, EIGHT_IN_KYIV)
    assert _status() == ("ok", "2026-12-10")


@pytest.mark.parametrize("method", ["post", "put", "delete"])
def test_it_answers_get_alone(method: str) -> None:
    # As a server answers: the test client skips the CSRF check unless asked to make it.
    answer = getattr(Browser(enforce_csrf_checks=True), method)("/api/v1/health")

    assert answer.status_code == 405
    assert answer["Allow"] == "GET"
    assert answer.json() == {"error": "use GET"}
