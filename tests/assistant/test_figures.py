from decimal import ROUND_HALF_UP, Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from adspend.assistant.figures import figures, mentions, unsupported

NBSP = "\N{NO-BREAK SPACE}"
NARROW = "\N{NARROW NO-BREAK SPACE}"


def _english(value: Decimal, places: int) -> str:
    return f"{value:,.{places}f}"


def _ukrainian(value: Decimal, places: int, space: str = NBSP) -> str:
    return f"{value:,.{places}f}".replace(",", space).replace(".", ",")


amounts = st.decimals(
    min_value=Decimal("0.01"), max_value=Decimal("999999999.99"), places=2, allow_nan=False
)


@given(amounts, st.sampled_from([2, 1, 0]))
def test_an_amount_is_found_as_english_writes_it_rounded_to_the_digits_shown(
    value: Decimal, places: int
) -> None:
    assert mentions(f"Kvitka spent {_english(value, places)} UAH.", value)


@given(amounts, st.sampled_from([2, 0]), st.sampled_from([" ", NBSP, NARROW]))
def test_an_amount_is_found_as_ukrainian_writes_it(value: Decimal, places: int, space: str) -> None:
    assert mentions(f"Квітка витратила {_ukrainian(value, places, space)} грн.", value)


@given(amounts)
def test_an_amount_off_by_more_than_its_last_digit_is_not_found(value: Decimal) -> None:
    written = _english(value + Decimal("0.02"), 2)

    assert not mentions(f"spent {written} UAH", value)


@given(st.decimals(min_value=Decimal("0.0001"), max_value=Decimal("5"), places=4))
def test_a_ratio_is_found_as_a_percentage_to_one_decimal(ratio: Decimal) -> None:
    percent = (ratio * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)

    assert mentions(f"a CTR of {percent}%", ratio)
    assert mentions(f"CTR {str(percent).replace('.', ',')} %", ratio)


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("530.7 thousand UAH", Decimal("530660.29")),
        ("530,7 тис. грн", Decimal("530660.29")),
        ("0,53 млн грн", Decimal("530660.29")),
        ("2.3 million impressions", Decimal("2306248")),
        ("ROAS 4.36", Decimal("4.36")),
        ("ROAS of 436%", Decimal("4.36")),
        ("down by -6.2%", Decimal("-0.0617")),
        ("1,234", Decimal("1234")),
        ("1,234", Decimal("1.234")),
        ("854.700,30", Decimal("854700.30")),
    ],
)
def test_figures_are_read_in_either_language_and_scale(text: str, value: Decimal) -> None:
    assert mentions(text, value)


def test_a_date_holds_three_numbers_not_a_negative_or_a_decimal_one() -> None:
    assert [f.text for f in figures("on 2026-11-23 and on 23.11.2026")] == [
        "2026",
        "11",
        "23",
        "23",
        "11",
        "2026",
    ]


def test_figures_the_tools_never_returned_are_found() -> None:
    sources = [{"months": [{"spend_uah": "854700.30"}, {"spend_uah": 530660.29}]}]
    answer = (
        "In November 2026 Nordic Gear spent 854,700.30 UAH and Kvitka 530 660,29 грн: 324,040.01 "
        "UAH more, or 61.1% more. Together 1,385,360.59 UAH, and 12.3% of it on TikTok."
    )

    assert unsupported(answer, sources) == ("12.3%",)


def test_years_days_counts_and_ranks_are_not_figures_to_check() -> None:
    answer = "The top 3 campaigns of 2026 ran 30 days; 2 of them on Meta."

    assert unsupported(answer, []) == ()


def test_figures_in_the_question_count_as_known() -> None:
    assert unsupported("A budget of 650,000 UAH is set.", ["Is 650000 the budget?"]) == ()


def test_past_the_pairing_limit_only_the_numbers_themselves_count() -> None:
    many = [{"value": n} for n in range(1000, 1300)]

    assert unsupported("1000 and 1299, 2299 together", many) == ("2299",)
