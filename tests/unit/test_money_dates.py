from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from adspend.core.dates import DateWindow, expected_through, local_today, trailing_window
from adspend.core.money import from_micros, to_micros


@pytest.mark.parametrize(
    ("amount", "micros"),
    [
        ("0.1", 100_000),
        (Decimal("12.345678"), 12_345_678),
        (7, 7_000_000),
        ("0.0000005", 0),
        ("0.0000015", 2),
        ("1234567.89", 1_234_567_890_000),
    ],
)
def test_to_micros_is_exact_and_rounds_half_to_even(
    amount: str | Decimal | int, micros: int
) -> None:
    assert to_micros(amount) == micros


@pytest.mark.parametrize("amount", ["", "12,50", "abc", "NaN", "Infinity", Decimal("-Infinity")])
def test_to_micros_refuses_what_is_not_a_finite_amount(amount: str | Decimal) -> None:
    with pytest.raises(ValueError, match="amount"):
        to_micros(amount)


@given(st.integers(min_value=-(10**15), max_value=10**15))
def test_micros_survive_the_round_trip_through_currency_units(micros: int) -> None:
    assert to_micros(from_micros(micros)) == micros


def test_a_window_counts_both_ends() -> None:
    window = DateWindow(date(2026, 11, 29), date(2026, 12, 2))

    assert window.days == 4
    assert next(window.each_day()) == date(2026, 11, 29)
    assert list(window.each_day())[-1] == date(2026, 12, 2)
    assert date(2026, 12, 2) in window
    assert date(2026, 12, 3) not in window
    assert "2026-12-01" not in window
    assert str(window) == "2026-11-29..2026-12-02"


def test_a_window_cannot_end_before_it_starts() -> None:
    with pytest.raises(ValueError, match="starts after it ends"):
        DateWindow(date(2026, 12, 2), date(2026, 12, 1))


windows = st.builds(
    lambda start, length: DateWindow(start, start + timedelta(days=length)),
    st.dates(min_value=date(2020, 1, 1), max_value=date(2030, 1, 1)),
    st.integers(min_value=0, max_value=400),
)


@given(windows, st.integers(min_value=1, max_value=120))
def test_split_covers_the_window_exactly_in_parts_no_longer_than_asked(
    window: DateWindow, max_days: int
) -> None:
    parts = window.split(max_days)

    assert [day for part in parts for day in part.each_day()] == list(window.each_day())
    assert all(part.days <= max_days for part in parts)


@given(windows.filter(lambda w: w.days >= 2))
def test_halves_cover_the_window_exactly(window: DateWindow) -> None:
    first, second = window.halves()

    assert first.start == window.start
    assert second.end == window.end
    assert first.end + timedelta(days=1) == second.start
    assert abs(first.days - second.days) <= 1


def test_a_single_day_cannot_be_halved_or_split_by_zero() -> None:
    day = DateWindow(date(2026, 12, 1), date(2026, 12, 1))

    with pytest.raises(ValueError, match="halved"):
        day.halves()
    with pytest.raises(ValueError, match="positive"):
        day.split(0)


def test_trailing_window_ends_on_the_given_day() -> None:
    assert trailing_window(date(2026, 12, 2), 7) == DateWindow(
        date(2026, 11, 26), date(2026, 12, 2)
    )
    with pytest.raises(ValueError, match="positive"):
        trailing_window(date(2026, 12, 2), 0)


@pytest.mark.parametrize(
    ("timezone", "today"),
    [
        ("UTC", date(2026, 12, 1)),
        ("Europe/Kyiv", date(2026, 12, 2)),
        ("America/Los_Angeles", date(2026, 12, 1)),
        ("Pacific/Kiritimati", date(2026, 12, 2)),
    ],
)
def test_today_is_the_account_local_calendar_day(timezone: str, today: date) -> None:
    assert local_today(datetime(2026, 12, 1, 23, 30, tzinfo=UTC), timezone) == today


def test_today_needs_an_aware_time() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        local_today(datetime(2026, 12, 1, 23, 30), "UTC")  # noqa: DTZ001


DUE = time(7, 30)
KYIV = "Europe/Kyiv"


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        # 07:29 and 07:30 in Kyiv, UTC+2 in winter: yesterday is due from 07:30 on.
        (datetime(2026, 12, 11, 5, 29, tzinfo=UTC), date(2026, 12, 9)),
        (datetime(2026, 12, 11, 5, 30, tzinfo=UTC), date(2026, 12, 10)),
        (datetime(2026, 12, 11, 21, 59, tzinfo=UTC), date(2026, 12, 10)),
        # 00:30 on the 12th in Kyiv is still the 11th in UTC.
        (datetime(2026, 12, 11, 22, 30, tzinfo=UTC), date(2026, 12, 10)),
        # In summer Kyiv is UTC+3, so the same UTC time is an hour later there.
        (datetime(2026, 7, 11, 4, 29, tzinfo=UTC), date(2026, 7, 9)),
        (datetime(2026, 7, 11, 4, 30, tzinfo=UTC), date(2026, 7, 10)),
        # The first of the month expects the last day of the month before.
        (datetime(2027, 1, 1, 6, 0, tzinfo=UTC), date(2026, 12, 31)),
    ],
)
def test_yesterday_is_expected_once_the_data_is_due_in_kyiv(now: datetime, expected: date) -> None:
    assert expected_through(now, DUE, KYIV) == expected


moments = st.datetimes(
    min_value=datetime(2000, 1, 1),  # noqa: DTZ001 - hypothesis adds the zone
    max_value=datetime(2100, 1, 1),  # noqa: DTZ001
    timezones=st.just(UTC),
)


@given(moments, st.times())
def test_the_expected_day_is_one_or_two_days_back(now: datetime, due: time) -> None:
    assert local_today(now, KYIV) - expected_through(now, due, KYIV) in (
        timedelta(days=1),
        timedelta(days=2),
    )


# Not for every due time: when the clocks go back, 03:00 to 04:00 happens twice in Kyiv.
@given(moments)
def test_the_expected_day_never_goes_backwards(now: datetime) -> None:
    later = now + timedelta(minutes=1)

    assert expected_through(later, DUE, KYIV) >= expected_through(now, DUE, KYIV)


def test_the_due_time_has_no_zone_of_its_own() -> None:
    with pytest.raises(ValueError, match="without a zone"):
        expected_through(datetime(2026, 12, 11, 6, 0, tzinfo=UTC), time(7, 30, tzinfo=UTC), KYIV)
