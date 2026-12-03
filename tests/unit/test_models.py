from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from adspend.core.dates import trailing_window
from adspend.core.errors import DataError
from adspend.core.landing import check_account, check_rows
from adspend.core.models import AccountInfo, Budget, FxRate, Run
from adspend.core.platforms import Platform
from tests.support import AS_OF, make_account, make_day


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"account_id": ""}, "must not be empty"),
        ({"campaign_id": ""}, "must not be empty"),
        ({"currency": "usd"}, "ISO 4217"),
        ({"currency": "US"}, "ISO 4217"),
        ({"impressions": -1}, "impressions must not be negative"),
        ({"clicks": -1}, "clicks must not be negative"),
        ({"spend_micros": -1}, "spend_micros must not be negative"),
        ({"conversion_value_micros": -1}, "conversion_value_micros must not be negative"),
        ({"conversions": -0.5}, "conversions must be a non-negative number"),
        ({"conversions": float("nan")}, "conversions must be a non-negative number"),
        ({"conversions": float("inf")}, "conversions must be a non-negative number"),
    ],
)
def test_a_campaign_day_refuses_impossible_values(change: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        make_day(make_account(), **change)


@pytest.mark.parametrize(
    ("currency", "rate", "message"),
    [
        ("usd", Decimal("41.5"), "ISO 4217"),
        ("USD", Decimal(0), "positive"),
        ("USD", Decimal("-41.5"), "positive"),
        ("USD", Decimal("NaN"), "positive"),
    ],
)
def test_an_exchange_rate_is_positive_for_a_real_currency(
    currency: str, rate: Decimal, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        FxRate(AS_OF, currency, rate)


def test_run_ids_sort_by_start_time_and_differ_within_a_second() -> None:
    at = datetime(2026, 12, 2, 7, 5, 9, tzinfo=UTC)
    first, again = Run.start(at), Run.start(at)
    later = Run.start(at + timedelta(seconds=1))

    assert first.id.startswith("20261202T070509Z-")
    assert first.id != again.id
    assert sorted([later.id, first.id])[0] == first.id


def test_a_run_starts_at_an_aware_time() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        Run.start(datetime(2026, 12, 2, 7, 5))  # noqa: DTZ001


def test_the_platform_must_agree_on_the_currency() -> None:
    account = make_account(currency="UAH")

    check_account(account, AccountInfo(currency="UAH", timezone=None, name=None))
    with pytest.raises(DataError, match="reports currency USD, the configuration says UAH"):
        check_account(account, AccountInfo(currency="USD", timezone="UTC", name="x"))


WINDOW = trailing_window(AS_OF, 7)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"account_id": "999"}, "belongs to meta:999"),
        ({"platform": Platform.TIKTOK}, "belongs to tiktok:"),
        ({"day": AS_OF + timedelta(days=1)}, "outside the requested window"),
        ({"day": WINDOW.start - timedelta(days=1)}, "outside the requested window"),
        ({"currency": "EUR"}, "currency EUR, expected USD"),
    ],
)
def test_a_batch_with_a_foreign_row_is_refused(change: dict[str, Any], message: str) -> None:
    account = make_account()
    rows = [make_day(account), make_day(account, campaign_id="222", **change)]

    with pytest.raises(DataError, match=message):
        check_rows(account, WINDOW, rows)


def test_a_batch_with_a_repeated_campaign_day_is_refused() -> None:
    account = make_account()

    with pytest.raises(DataError, match="twice"):
        check_rows(account, WINDOW, [make_day(account), make_day(account, clicks=3)])


def test_a_clean_batch_passes() -> None:
    account = make_account()
    rows = [
        make_day(account, day=day, campaign_id=campaign)
        for day in WINDOW.each_day()
        for campaign in ("1", "2")
    ]

    check_rows(account, WINDOW, rows)
    check_rows(account, WINDOW, [])


@pytest.mark.parametrize(
    ("month", "micros", "message"),
    [
        (date(2026, 12, 2), 1, "a budget's month is given by its first day, not 2026-12-02"),
        (date(2026, 12, 1), -1, "a budget must not be negative, got -1"),
    ],
)
def test_a_budget_is_for_a_whole_month_and_not_negative(
    month: date, micros: int, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        Budget("acme", month, micros)
