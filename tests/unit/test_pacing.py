import calendar
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from adspend.core.errors import ConfigError
from adspend.core.pacing import PacingRow, PacingStatus, pacing_document, parse_pacing_document

DAY = date(2026, 12, 2)
KVITKA = PacingRow(
    client_id="kvitka",
    month=date(2026, 12, 1),
    through_day=DAY,
    days_elapsed=2,
    days_in_month=31,
    budget_uah=Decimal("650000.00"),
    spend_to_date_uah=Decimal("48043.05"),
    expected_to_date_uah=Decimal("41935.48"),
    pacing=Decimal("1.146"),
    projected_spend_uah=Decimal("744667.28"),
    status=PacingStatus.OVER,
)
UNBUDGETED = replace(
    KVITKA,
    client_id="newcomer",
    budget_uah=None,
    expected_to_date_uah=None,
    pacing=None,
    status=PacingStatus.NO_BUDGET,
)


def _row(**changes: Any) -> dict[str, Any]:
    """KVITKA as the app receives it, with some fields changed."""
    document: dict[str, Any] = json.loads(json.dumps(pacing_document((KVITKA,))))
    return {**document["rows"][0], **changes}


def test_rows_survive_the_trip_through_json_exactly() -> None:
    sent = json.dumps(pacing_document((KVITKA, UNBUDGETED)))

    received = parse_pacing_document(json.loads(sent), DAY, "the job")

    assert received == (KVITKA, UNBUDGETED)
    assert '"spend_to_date_uah": "48043.05"' in sent


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"month": "2026-12-02"}, "a month is given by its first day"),
        ({"through_day": "2026-11-30", "days_elapsed": 30}, "is not in the month 2026-12-01"),
        ({"days_elapsed": 3}, "days_elapsed is 3, not 2"),
        ({"days_in_month": 30}, "December 2026 has 31 days, not 30"),
        ({"status": "no_budget"}, "the status is no_budget exactly when there is no budget"),
        ({"budget_uah": None}, "the status is no_budget exactly when there is no budget"),
        ({"status": "ahead"}, "status: Input should be 'under', 'on_track', 'over' or 'no_budget'"),
        ({"spend_to_date_uah": "-1"}, "spend_to_date_uah: Input should be greater than or equal"),
        ({"spend_to_date_uah": "1.001"}, "no more than 2 decimal places"),
        ({"pacing": "1.0001"}, "no more than 3 decimal places"),
        ({"client_id": "Kvitka"}, "client ids are lowercase"),
        ({"extra": 1}, "rows.0.extra: Extra inputs are not permitted"),
    ],
)
def test_an_inconsistent_row_is_refused(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_pacing_document({"rows": [_row(**changes)]}, DAY, "the job")


def test_february_of_a_leap_year_has_29_days() -> None:
    row = _row(month="2028-02-01", through_day="2028-02-28", days_elapsed=28, days_in_month=29)

    (parsed,) = parse_pacing_document({"rows": [row]}, date(2028, 2, 28), "the job")

    assert parsed.days_in_month == 29


def test_every_row_must_be_through_the_day_it_is_sent_for() -> None:
    other = _row(client_id="other", through_day="2026-12-01", days_elapsed=1)

    with pytest.raises(ConfigError, match=r"rows through 2026-12-01, not 2026-12-02"):
        parse_pacing_document({"rows": [_row(), other]}, DAY, "the job")


def test_a_client_appears_once() -> None:
    with pytest.raises(ConfigError, match="more than one row for kvitka"):
        parse_pacing_document({"rows": [_row(), _row()]}, DAY, "the job")


def test_a_day_without_rows_is_valid() -> None:
    assert parse_pacing_document({"rows": []}, DAY, "the job") == ()


@pytest.mark.parametrize("document", [{}, {"rows": [], "more": 1}, [], None])
def test_a_document_of_another_shape_is_refused(document: object) -> None:
    with pytest.raises(ConfigError, match=r"^the job: "):
        parse_pacing_document(document, DAY, "the job")


@given(st.dates(min_value=date(2000, 1, 1), max_value=date(2100, 12, 31)))
def test_any_day_of_any_month_makes_a_consistent_row(day: date) -> None:
    row = replace(
        KVITKA,
        month=day.replace(day=1),
        through_day=day,
        days_elapsed=day.day,
        days_in_month=calendar.monthrange(day.year, day.month)[1],
    )

    assert parse_pacing_document(pacing_document((row,)), day, "the job") == (row,)
