from datetime import date
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from adspend.core.budgets import parse_budgets_csv, parse_budgets_document
from adspend.core.errors import ConfigError
from adspend.core.models import Budget
from adspend.core.money import from_micros
from tests.support import SYNTHETIC_BUDGETS

HEADER = "client_id,month,budget_uah\n"


def test_the_synthetic_budgets_parse_into_micros_sorted_by_client_and_month() -> None:
    budgets = parse_budgets_csv(SYNTHETIC_BUDGETS.read_text(encoding="utf-8"), "budgets.csv")

    assert len(budgets) == 33
    assert {b.client_id for b in budgets} == {"demo-store", "kvitka", "nordic-gear"}
    assert budgets[0] == Budget("demo-store", date(2026, 8, 1), 480_000_000_000)
    assert budgets == tuple(sorted(budgets, key=lambda b: (b.client_id, b.month)))
    kvitka_december = next(
        b for b in budgets if b.client_id == "kvitka" and b.month == date(2026, 12, 1)
    )
    assert from_micros(kvitka_december.budget_micros) == Decimal("650000")


def test_kopecks_are_kept_exactly() -> None:
    (budget,) = parse_budgets_csv(HEADER + "acme,2026-12-01,1234.56\n", "x.csv")

    assert budget.budget_micros == 1_234_560_000


@pytest.mark.parametrize(
    ("row", "message"),
    [
        ("Acme,2026-12-01,100", "line 2: client_id: Value error, client ids are lowercase"),
        ("acme,2026-12-02,100", "line 2: month: Value error, a month is given by its first day"),
        ("acme,December,100", "line 2: month: Input should be a valid date"),
        ("acme,2026-12-01,-1", "line 2: budget_uah: Input should be greater than or equal to 0"),
        ("acme,2026-12-01,0.001", "line 2: budget_uah: Decimal input should have no more than 2"),
        ("acme,2026-12-01,abc", "line 2: budget_uah: Input should be a valid decimal"),
        ("acme,2026-12-01", "line 2: fewer fields than the header names"),
        ("acme,2026-12-01,100,extra", "line 2: more fields than the header names"),
    ],
)
def test_a_bad_row_is_refused_with_its_line(row: str, message: str) -> None:
    with pytest.raises(ConfigError, match=f"^x.csv, {message}"):
        parse_budgets_csv(HEADER + row + "\n", "x.csv")


@pytest.mark.parametrize(
    "header", ["client,month,budget_uah\n", "client_id,month\n", "month,client_id,budget_uah\n", ""]
)
def test_the_columns_must_be_the_three_known_ones_in_order(header: str) -> None:
    with pytest.raises(ConfigError, match="the columns must be client_id,month,budget_uah"):
        parse_budgets_csv(header + "acme,2026-12-01,100\n", "x.csv")


def test_a_month_given_twice_for_a_client_is_refused() -> None:
    text = HEADER + "acme,2026-12-01,100\nacme,2026-12-01,200\nbeta,2026-12-01,1\n"

    with pytest.raises(ConfigError, match=r"more than one budget for acme 2026-12$"):
        parse_budgets_csv(text, "x.csv")


def test_no_budgets_at_all_is_a_valid_file() -> None:
    assert parse_budgets_csv(HEADER, "x.csv") == ()


def test_the_apps_document_parses_like_the_file() -> None:
    document = {
        "budgets": [
            {"client_id": "kvitka", "month": "2026-12-01", "budget_uah": "650000.00"},
            {"client_id": "acme", "month": "2026-11-01", "budget_uah": Decimal("10.5")},
        ]
    }

    assert parse_budgets_document(document, "the app") == (
        Budget("acme", date(2026, 11, 1), 10_500_000),
        Budget("kvitka", date(2026, 12, 1), 650_000_000_000),
    )


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ({}, "the app: budgets: Field required"),
        ({"budgets": [], "next": 1}, "the app: next: Extra inputs are not permitted"),
        ([], "the app: document: Input should be a valid dictionary"),
        (
            {"budgets": [{"client_id": "a", "month": "2026-12-01", "budget_uah": 1, "x": 1}]},
            "the app: budgets.0.x: Extra inputs are not permitted",
        ),
    ],
)
def test_a_document_of_another_shape_is_refused(document: object, message: str) -> None:
    with pytest.raises(ConfigError, match=f"^{message}"):
        parse_budgets_document(document, "the app")


@given(st.decimals(min_value=0, max_value=Decimal("999999999999.99"), places=2, allow_nan=False))
def test_every_amount_with_kopecks_round_trips_through_micros(amount: Decimal) -> None:
    (budget,) = parse_budgets_csv(HEADER + f"acme,2026-12-01,{amount}\n", "x.csv")

    assert from_micros(budget.budget_micros) == amount
