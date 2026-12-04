from dataclasses import replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from textwrap import dedent

import pytest
from hypothesis import given
from hypothesis import strategies as st

from adspend.core.billing import (
    BillingTerms,
    LineKind,
    MonthSpend,
    NotSettled,
    PlatformSpend,
    check_settled,
    last_day,
    month_name,
    parse_billing_terms_document,
    parse_billing_terms_toml,
    previous_month,
    settles_on,
    statements,
)
from adspend.core.errors import ConfigError
from adspend.core.platforms import Platform
from tests.support import SYNTHETIC_ACCOUNTS

NOVEMBER = date(2026, 11, 1)
TERMS = BillingTerms(
    client_id="kvitka",
    client_name="Kvitka Flowers",
    fee_percent=Decimal("12.5"),
    minimum_fee_uah=Decimal("15000.00"),
    invoices_spend=True,
    payment_days=10,
)


def _spend(
    client_id: str = "kvitka", platform: Platform = Platform.META, uah: str = "0"
) -> PlatformSpend:
    return PlatformSpend(client_id, platform, Decimal(uah))


def test_the_fee_is_its_share_of_the_spend_with_a_line_per_platform_before_it() -> None:
    rows = [
        _spend(platform=Platform.META, uah="80000.00"),
        _spend(platform=Platform.GOOGLE_ADS, uah="123456.78"),
    ]

    (statement,) = statements(NOVEMBER, [TERMS], rows).statements

    assert [(line.kind, line.description, line.amount_uah) for line in statement.lines] == [
        (LineKind.SPEND, "Google Ads advertising, November 2026", Decimal("123456.78")),
        (LineKind.SPEND, "Meta advertising, November 2026", Decimal("80000.00")),
        # 12.5 % of 203,456.78 is 25,432.0975, rounded half up.
        (
            LineKind.FEE,
            "Agency fee, November 2026: 12.5% of 203,456.78 UAH ad spend",
            Decimal("25432.10"),
        ),
    ]
    assert statement.total_uah == Decimal("228888.88")
    assert (statement.key, statement.posting_date, statement.due_date) == (
        "kvitka/2026-11",
        date(2026, 11, 30),
        date(2026, 12, 10),
    )


def test_below_the_minimum_the_fee_is_the_minimum_and_says_so() -> None:
    (statement,) = statements(NOVEMBER, [TERMS], [_spend(uah="1000.00")]).statements

    assert statement.lines[-1].amount_uah == Decimal("15000.00")
    assert statement.lines[-1].description == (
        "Agency fee, November 2026: the monthly minimum "
        "(12.5% of 1,000.00 UAH ad spend is 125.00 UAH)"
    )


def test_a_client_paying_the_platforms_itself_is_invoiced_the_fee_alone() -> None:
    own_cards = replace(TERMS, invoices_spend=False, fee_percent=Decimal("10.00"))

    (statement,) = statements(NOVEMBER, [own_cards], [_spend(uah="200000.00")]).statements

    assert [(line.kind, line.amount_uah) for line in statement.lines] == [
        (LineKind.FEE, Decimal("20000.00"))
    ]
    assert "10% of 200,000.00 UAH" in statement.lines[0].description


def test_half_a_kopeck_rounds_up_as_on_an_invoice() -> None:
    one_percent = replace(TERMS, fee_percent=Decimal("1"), minimum_fee_uah=Decimal(0))

    (statement,) = statements(NOVEMBER, [one_percent], [_spend(uah="0.50")]).statements

    # 1 % of 0.50 is 0.005: half up gives 0.01, where half to even would give 0.00.
    assert statement.lines[-1].amount_uah == Decimal("0.01")


def test_clients_without_terms_spend_or_anything_to_bill_are_skipped_with_the_reason() -> None:
    nothing = replace(
        TERMS,
        client_id="free",
        fee_percent=Decimal(0),
        minimum_fee_uah=Decimal(0),
        invoices_spend=False,
    )
    idle = replace(TERMS, client_id="idle")
    rows = [
        _spend("newcomer", uah="700.00"),
        _spend("free", uah="5000.00"),
        _spend("idle", Platform.TIKTOK, uah="0.00"),
    ]

    result = statements(NOVEMBER, [nothing, idle, TERMS], rows)

    assert result.statements == ()
    assert [(s.client_id, s.reason) for s in result.skipped] == [
        ("free", "nothing to bill: no fee, and the client pays the platforms"),
        ("idle", "no spend in November 2026"),
        ("kvitka", "no spend in November 2026"),
        ("newcomer", "no billing terms; spent 700.00 UAH"),
    ]


def test_a_platform_without_spend_gets_no_line() -> None:
    rows = [_spend(platform=Platform.TIKTOK, uah="0.00"), _spend(uah="200000.00")]

    (statement,) = statements(NOVEMBER, [TERMS], rows).statements

    assert [line.description for line in statement.lines][:-1] == [
        "Meta advertising, November 2026"
    ]


def test_terms_given_twice_for_a_client_are_refused() -> None:
    with pytest.raises(ValueError, match="kvitka has billing terms twice"):
        statements(NOVEMBER, [TERMS, TERMS], [])


def test_spend_is_kopecks_and_never_negative() -> None:
    with pytest.raises(ValueError, match="got -1"):
        _spend(uah="-1")
    with pytest.raises(ValueError, match=r"got 0\.001"):
        _spend(uah="0.001")


def test_a_month_holds_each_client_and_platform_once() -> None:
    with pytest.raises(ValueError, match="November 2026 has a client and platform twice"):
        MonthSpend(NOVEMBER, date(2026, 12, 3), (_spend(), _spend()))
    with pytest.raises(ValueError, match="by its first day"):
        MonthSpend(date(2026, 11, 2), None, ())


def test_a_month_settles_some_days_after_its_end() -> None:
    assert settles_on(NOVEMBER, 3) == date(2026, 12, 3)
    check_settled(MonthSpend(NOVEMBER, date(2026, 12, 3), ()), settle_days=3)

    with pytest.raises(NotSettled, match=r"runs through 2026-12-02, .* through 2026-12-03, 3 days"):
        check_settled(MonthSpend(NOVEMBER, date(2026, 12, 2), ()), settle_days=3)
    with pytest.raises(NotSettled, match="holds no spend; build the models first"):
        check_settled(MonthSpend(NOVEMBER, None, ()), settle_days=3)


@pytest.mark.parametrize(
    ("day", "month"),
    [(date(2026, 12, 4), NOVEMBER), (date(2026, 1, 1), date(2025, 12, 1))],
)
def test_the_month_before(day: date, month: date) -> None:
    assert previous_month(day) == month


def test_month_names_do_not_follow_the_machines_locale() -> None:
    assert month_name(date(2028, 2, 1)) == "February 2028"
    assert last_day(date(2028, 2, 1)) == date(2028, 2, 29)


def _client(client_id: str, billing: str = "") -> str:
    """A client in the accounts file, with an inline billing table when given one."""
    return dedent(
        f"""
        [[clients]]
        id = "{client_id}"
        name = "{client_id.title()}"
        {f"billing = {billing}" if billing else ""}

        [[clients.accounts]]
        platform = "meta"
        account_id = "{sum(map(ord, client_id))}"
        name = "{client_id} ads"
        currency = "UAH"
        timezone = "Europe/Kyiv"
        """
    )


def test_the_terms_come_from_the_accounts_files_billing_tables() -> None:
    terms = parse_billing_terms_toml(SYNTHETIC_ACCOUNTS.read_text(encoding="utf-8"), "accounts")

    assert {t.client_id: (t.fee_percent, t.invoices_spend) for t in terms} == {
        "kvitka": (Decimal("12.5"), True),
        "nordic-gear": (Decimal("10"), False),
        "demo-store": (Decimal("8.5"), True),
    }


def test_a_billing_table_is_optional_and_its_fractions_stay_exact() -> None:
    text = _client("acme") + _client("beta", "{ fee_percent = 0.1, invoices_spend = false }")

    (beta,) = parse_billing_terms_toml(text, "accounts.toml")

    assert (beta.client_id, beta.client_name) == ("beta", "Beta")
    assert str(beta.fee_percent) == "0.1"
    assert (beta.minimum_fee_uah, beta.payment_days) == (Decimal(0), 10)


@pytest.mark.parametrize(
    ("billing", "problem"),
    [
        ("{ fee_percent = 100.5, invoices_spend = true }", "less than or equal to 100"),
        ("{ fee_percent = 12.555, invoices_spend = true }", "no more than 2 decimal places"),
        ("{ fee_percent = 10 }", "invoices_spend: Field required"),
        ("{ fee_percent = 10, invoices_spend = true, payment_days = 121 }", "less than or equal"),
        ("{ fee_percent = 10, invoices_spend = true, minimum_fee_uah = -1 }", "greater than"),
        ("{ fee_percent = 10, invoices_spend = true, vat = 20 }", "Extra inputs"),
    ],
)
def test_terms_out_of_bounds_are_refused_naming_the_field(billing: str, problem: str) -> None:
    text = _client("acme", billing)

    with pytest.raises(ConfigError, match=rf"accounts.toml: clients\.0\.billing.*{problem}"):
        parse_billing_terms_toml(text, "accounts.toml")


def test_the_apps_document_parses_to_the_same_terms() -> None:
    document = {
        "clients": [
            {
                "id": "kvitka",
                "name": "Kvitka Flowers",
                "billing": {
                    "fee_percent": "12.50",
                    "minimum_fee_uah": "15000.00",
                    "invoices_spend": True,
                    "payment_days": 10,
                },
            }
        ]
    }

    assert parse_billing_terms_document(document, "the app") == (TERMS,)


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"id": "Kvitka"}, "clients.0.id: Value error, client ids are lowercase"),
        ({"billing": None}, "clients.0.billing: Input should be"),
    ],
)
def test_the_apps_document_is_checked(change: dict[str, object], problem: str) -> None:
    client = {"id": "kvitka", "name": "K", "billing": {"fee_percent": 1, "invoices_spend": True}}

    with pytest.raises(ConfigError, match=f"the app: {problem}"):
        parse_billing_terms_document({"clients": [{**client, **change}]}, "the app")
    with pytest.raises(ConfigError, match="appear more than once"):
        parse_billing_terms_document({"clients": [client, client]}, "the app")


_AMOUNTS = st.decimals(min_value=0, max_value=10**9, places=2)
_TERMS = st.builds(
    BillingTerms,
    client_id=st.just("acme"),
    client_name=st.just("Acme"),
    fee_percent=st.decimals(min_value=0, max_value=100, places=2),
    minimum_fee_uah=_AMOUNTS,
    invoices_spend=st.booleans(),
    payment_days=st.integers(min_value=0, max_value=120),
)
_SPEND = st.lists(
    st.tuples(st.sampled_from(list(Platform)), _AMOUNTS), unique_by=lambda row: row[0]
).map(lambda rows: [PlatformSpend("acme", platform, uah) for platform, uah in rows])
_MONTHS = st.dates(min_value=date(2000, 1, 1), max_value=date(2100, 12, 31)).map(
    lambda day: day.replace(day=1)
)


@given(_MONTHS, _TERMS, _SPEND)
def test_a_statement_follows_the_contract_exactly(
    month: date, terms: BillingTerms, rows: list[PlatformSpend]
) -> None:
    result = statements(month, [terms], rows)
    total = sum((row.spend_uah for row in rows), Decimal(0))
    share = (total * terms.fee_percent / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    fee = max(share, terms.minimum_fee_uah)
    spend = sorted(row.spend_uah for row in rows if row.spend_uah > 0)

    if total == 0 or (fee == 0 and not terms.invoices_spend):
        assert result.statements == ()
        assert [s.client_id for s in result.skipped] == ["acme"]
        return
    (statement,) = result.statements
    assert result.skipped == ()
    fees = [line.amount_uah for line in statement.lines if line.kind is LineKind.FEE]
    assert fees == ([fee] if fee > 0 else [])
    assert sorted(line.amount_uah for line in statement.lines if line.kind is LineKind.SPEND) == (
        spend if terms.invoices_spend else []
    )
    assert statement.total_uah == sum((line.amount_uah for line in statement.lines), Decimal(0))
    assert statement.posting_date == last_day(month)
    assert statement.due_date == last_day(month) + timedelta(days=terms.payment_days)
    assert all(line.amount_uah > 0 for line in statement.lines)


@given(st.permutations(["acme", "beta", "gamma"]), _AMOUNTS.filter(lambda amount: amount > 0))
def test_statements_do_not_depend_on_the_order_rows_arrive_in(
    order: list[str], amount: Decimal
) -> None:
    terms = [replace(TERMS, client_id=client) for client in ("gamma", "acme")]
    rows = [_spend(client, platform, str(amount)) for client in order for platform in Platform]
    shuffled = [_spend(client, platform, str(amount)) for platform in Platform for client in order]

    first = statements(NOVEMBER, terms, rows)

    assert first == statements(NOVEMBER, list(reversed(terms)), shuffled)
    assert [s.key for s in first.statements] == ["acme/2026-11", "gamma/2026-11"]
    assert [s.client_id for s in first.skipped] == ["beta"]
