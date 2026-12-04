"""The rules the app keeps on its data: the core's, through each model's clean(), and the same
rules again as database constraints, which hold for writes that skip the forms."""

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from adspend.web.clients.models import AdAccount, Client, MonthlyBudget
from adspend.web.pacing.models import PacingAlert, PacingSnapshot
from tests.web.conftest import DAY, MONTH

pytestmark = pytest.mark.django_db


def _account(client: Client, **fields: Any) -> AdAccount:
    values: dict[str, Any] = {
        "client": client,
        "platform": "meta",
        "account_id": "act_1234567890",
        "name": "Acme | Meta",
        "currency": "USD",
        "timezone": "UTC",
    }
    return AdAccount(**{**values, **fields})


@pytest.fixture
def acme() -> Client:
    return Client.objects.create(slug="acme", name="Acme")


@pytest.mark.parametrize(
    ("platform", "written", "stored"),
    [
        ("google_ads", "555-123-0001", "5551230001"),
        ("meta", "act_1023456789012341", "1023456789012341"),
        ("tiktok", " 7301234567890123452 ", "7301234567890123452"),
    ],
)
def test_an_account_id_is_stored_as_the_platforms_api_wants_it(
    acme: Client, platform: str, written: str, stored: str
) -> None:
    account = _account(acme, platform=platform, account_id=written)

    account.full_clean()

    assert account.account_id == stored


@pytest.mark.parametrize(
    ("fields", "field", "message"),
    [
        ({"platform": "google_ads", "account_id": "555-123"}, "account_id", "10 digits"),
        ({"account_id": "act_12x"}, "account_id", "digits, optionally after act_"),
        ({"currency": "usd"}, "currency", "not an ISO 4217 currency code"),
        ({"timezone": "Europe/Atlantis"}, "timezone", "unknown time zone"),
        ({"lookback_days": 91}, "lookback_days", "less than or equal to 90"),
        (
            {"platform": "google_ads", "account_id": "5551230001", "conversions_count": ["x"]},
            "conversions_count",
            "Google Ads counts conversions from the account's own settings",
        ),
    ],
)
def test_an_account_the_accounts_file_would_refuse_is_refused_on_its_field(
    acme: Client, fields: dict[str, Any], field: str, message: str
) -> None:
    with pytest.raises(ValidationError) as raised:
        _account(acme, **fields).full_clean()

    assert any(message in text for text in raised.value.message_dict[field])


def test_empty_conversions_mean_the_platforms_default(acme: Client) -> None:
    account = _account(acme, conversions_count=[], conversions_value=["omni_purchase"])

    account.full_clean()

    assert (account.conversions_count, account.conversions_value) == (None, None)


def test_conversions_without_a_value_count_and_sum_nothing(acme: Client) -> None:
    account = _account(acme, conversions_count=["lead"], conversions_value=None)

    account.full_clean()

    assert account.as_input()["conversions"] == {"count": ["lead"], "value": []}


def test_a_client_id_is_a_plain_slug() -> None:
    with pytest.raises(ValidationError) as raised:
        Client(slug="Acme Ltd", name="Acme").full_clean()

    assert "lowercase letters, digits and dashes" in raised.value.message_dict["slug"][0]


@pytest.mark.parametrize(
    ("month", "amount", "field", "message"),
    [
        (date(2026, 12, 2), Decimal(1), "month", "a month is given by its first day"),
        (MONTH, Decimal("-1"), "amount_uah", "greater than or equal to 0"),
        (MONTH, Decimal("1.001"), "amount_uah", "decimal places"),
    ],
)
def test_a_budget_the_budgets_file_would_refuse_is_refused(
    acme: Client, month: date, amount: Decimal, field: str, message: str
) -> None:
    with pytest.raises(ValidationError) as raised:
        MonthlyBudget(client=acme, month=month, amount_uah=amount).full_clean()

    assert any(message in text for text in raised.value.message_dict[field])


# The same rules as constraints: each write here skips clean() on purpose.


def _violates(constraint: str, write: Any) -> None:
    with pytest.raises(IntegrityError, match=constraint), transaction.atomic():
        write()


def test_the_database_refuses_a_client_id_that_is_not_a_slug() -> None:
    _violates(
        "clients_slug_is_a_client_id",
        lambda: Client.objects.create(slug="Acme Ltd", name="Acme"),
    )


@pytest.mark.parametrize(
    ("fields", "constraint"),
    [
        ({"platform": "snapchat"}, "ad_accounts_platform_is_known"),
        ({"currency": "usd"}, "ad_accounts_currency_is_iso"),
        ({"lookback_days": 0}, "ad_accounts_lookback_1_to_90_days"),
        ({"lookback_days": 91}, "ad_accounts_lookback_1_to_90_days"),
        ({"conversions_count": [], "conversions_value": []}, "ad_accounts_conversions_count"),
        ({"conversions_count": ["lead"], "conversions_value": None}, "ad_accounts_conversions_c"),
        ({"conversions_count": None, "conversions_value": ["x"]}, "ad_accounts_conversions_coun"),
        (
            {"platform": "google_ads", "conversions_count": ["x"], "conversions_value": []},
            "ad_accounts_google_ads_counts_its_own_conversions",
        ),
    ],
)
def test_the_database_refuses_an_account_that_breaks_a_rule(
    acme: Client, fields: dict[str, Any], constraint: str
) -> None:
    _violates(constraint, lambda: _account(acme, account_id="1234567890", **fields).save())


def test_the_database_holds_one_account_per_platform_and_id(acme: Client) -> None:
    _account(acme, account_id="1234567890").save()
    other = Client.objects.create(slug="other", name="Other")

    _violates(
        "ad_accounts_one_per_platform_id",
        lambda: _account(other, account_id="1234567890").save(),
    )


@pytest.mark.parametrize(
    ("month", "amount", "constraint"),
    [
        (date(2026, 12, 15), Decimal(1), "monthly_budgets_month_is_its_first_day"),
        (MONTH, Decimal(-1), "monthly_budgets_not_negative"),
    ],
)
def test_the_database_refuses_a_budget_that_breaks_a_rule(
    acme: Client, month: date, amount: Decimal, constraint: str
) -> None:
    _violates(
        constraint,
        lambda: MonthlyBudget.objects.create(client=acme, month=month, amount_uah=amount),
    )


def test_the_database_holds_one_budget_per_client_and_month(acme: Client) -> None:
    MonthlyBudget.objects.create(client=acme, month=MONTH, amount_uah=Decimal(1))

    _violates(
        "monthly_budgets_one_per_client_month",
        lambda: MonthlyBudget.objects.create(client=acme, month=MONTH, amount_uah=Decimal(2)),
    )


@pytest.mark.parametrize(
    ("budget", "status"), [(None, "over"), (Decimal(1), "no_budget"), (Decimal(1), "fine")]
)
def test_the_database_refuses_a_snapshot_whose_status_does_not_fit(
    acme: Client, budget: Decimal | None, status: str
) -> None:
    _violates(
        "pacing_snapshots_",
        lambda: PacingSnapshot.objects.create(
            client=acme,
            through_day=DAY,
            month=MONTH,
            days_elapsed=2,
            days_in_month=31,
            budget_uah=budget,
            spend_to_date_uah=Decimal(1),
            projected_spend_uah=Decimal(15),
            status=status,
            received_at="2026-12-03T04:20:00Z",
        ),
    )


@pytest.mark.parametrize(
    ("fields", "constraint"),
    [
        ({"state": "resolved"}, "pacing_alerts_resolved_exactly_with_a_day_and_reason"),
        ({"resolved_on": DAY}, "pacing_alerts_resolved_exactly_with_a_day_and_reason"),
        ({"state": "acknowledged"}, "pacing_alerts_acknowledged_with_a_time"),
        ({"month": DAY}, "pacing_alerts_month_is_its_first_day"),
    ],
)
def test_the_database_refuses_an_alert_in_an_impossible_state(
    acme: Client, fields: dict[str, Any], constraint: str
) -> None:
    values: dict[str, Any] = {
        "client": acme,
        "month": MONTH,
        "kind": "over",
        "opened_on": DAY,
        "last_seen_on": DAY,
    }
    _violates(constraint, lambda: PacingAlert.objects.create(**{**values, **fields}))


# The contract


def test_a_contract_the_accounts_file_would_refuse_is_refused_on_its_fields(acme: Client) -> None:
    acme.fee_percent = Decimal("12.555")
    acme.payment_days = 121

    with pytest.raises(ValidationError) as raised:
        acme.full_clean()

    assert set(raised.value.message_dict) == {"fee_percent", "payment_days"}


def test_without_a_fee_the_other_terms_are_not_checked_and_there_is_no_contract(
    acme: Client,
) -> None:
    acme.invoices_spend = True

    acme.full_clean()

    assert acme.billing_input() is None


@pytest.mark.parametrize(
    ("fields", "constraint"),
    [
        ({"fee_percent": Decimal("100.01")}, "clients_fee_percent_0_to_100"),
        ({"fee_percent": Decimal("-0.01")}, "clients_fee_percent_0_to_100"),
        ({"minimum_fee_uah": Decimal("-1")}, "clients_minimum_fee_not_negative"),
        ({"payment_days": 121}, "clients_payment_days_up_to_120"),
    ],
)
def test_the_database_refuses_a_contract_that_breaks_a_rule(
    fields: dict[str, Any], constraint: str
) -> None:
    _violates(constraint, lambda: Client.objects.create(slug="acme", name="Acme", **fields))


def test_a_client_added_by_sql_that_knows_nothing_of_contracts_gets_the_defaults() -> None:
    """What the app's previous version writes while a deploy migrates ahead of it."""
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO clients_client (slug, name, is_active, created_at, updated_at) "
            "VALUES ('old', 'Old Version', true, now(), now())"
        )

    old = Client.objects.get(slug="old")
    assert (old.fee_percent, old.minimum_fee_uah, old.invoices_spend, old.payment_days) == (
        None,
        Decimal("0.00"),
        False,
        10,
    )
