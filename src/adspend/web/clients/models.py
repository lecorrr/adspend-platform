"""The agency's clients with their contract terms, their ad accounts and their monthly budgets.

The rules are the core's: each model checks itself with the input model the accounts file and
the budgets file are parsed with, so the app cannot hold anything the job would refuse. The
database keeps the same rules as constraints, which also hold for writes that skip the forms.
"""

from decimal import Decimal
from typing import Any

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.core.exceptions import NON_FIELD_ERRORS
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import models
from django.db.models import Q
from django.urls import reverse
from pydantic import BaseModel, ValidationError

from adspend.core.accounts import AccountIn, BillingIn, check_client_id
from adspend.core.budgets import BudgetIn
from adspend.core.models import DEFAULT_LOOKBACK_DAYS
from adspend.core.platforms import Platform as CorePlatform

_CLIENT_ID = r"^[a-z0-9][a-z0-9-]*$"


class Client(models.Model):
    slug = models.CharField(
        "client id",
        max_length=63,
        unique=True,
        help_text=(
            "The client's id in every table and report: lowercase letters, digits and dashes. "
            "It cannot change once data has landed under it."
        ),
    )
    name = models.CharField(max_length=200)
    account_manager = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="managed_clients",
        help_text="Can set this client's budgets and handle its alerts.",
    )
    is_active = models.BooleanField(
        "active",
        default=True,
        help_text="An inactive client is left out of the daily run, with its accounts. It is "
        "still billed for the months it had spend.",
    )
    # The contract, which the monthly billing applies. The columns that may not be empty keep
    # their defaults in the database too, so the app's previous version can still add clients
    # while a deploy runs the migration ahead of it.
    fee_percent = models.DecimalField(
        "fee, %",
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="The agency's fee as a share of the month's ad spend, 0 to 100. Empty: the "
        "client is not billed.",
    )
    minimum_fee_uah = models.DecimalField(
        "minimum fee, UAH",
        max_digits=14,
        decimal_places=2,
        default=Decimal(0),
        db_default=Decimal(0),
        help_text="The least the fee comes to in a month with spend.",
    )
    invoices_spend = models.BooleanField(
        "invoices the spend",
        default=False,
        db_default=False,
        help_text="On: the agency buys the media and invoices the spend on. Off: the client pays "
        "the platforms itself and is invoiced the fee alone.",
    )
    payment_days = models.PositiveSmallIntegerField(
        "payment, days",
        default=10,
        db_default=10,
        help_text="Days after the month's last day until the invoice is due, 0 to 120.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        permissions = [
            ("manage_any_client", "Can set the budgets and handle the alerts of every client"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(slug__regex=_CLIENT_ID), name="clients_slug_is_a_client_id"
            ),
            models.CheckConstraint(
                condition=Q(fee_percent__isnull=True) | Q(fee_percent__gte=0, fee_percent__lte=100),
                name="clients_fee_percent_0_to_100",
            ),
            models.CheckConstraint(
                condition=Q(minimum_fee_uah__gte=0), name="clients_minimum_fee_not_negative"
            ),
            models.CheckConstraint(
                condition=Q(payment_days__lte=120), name="clients_payment_days_up_to_120"
            ),
        ]

    def __str__(self) -> str:
        return self.name

    def get_absolute_url(self) -> str:
        return reverse("client", args=[self.slug])

    def clean(self) -> None:
        errors: dict[str, list[str]] = {}
        try:
            check_client_id(self.slug)
        except ValueError as e:
            errors["slug"] = [str(e)]
        billing = self.billing_input()
        if billing is not None:
            try:
                _checked(BillingIn, billing, {})
            except DjangoValidationError as e:
                errors.update(e.message_dict)
        if errors:
            raise DjangoValidationError(errors)

    def billing_input(self) -> dict[str, Any] | None:
        """The contract as the accounts file's billing table writes it; None without a fee."""
        if self.fee_percent is None:
            return None
        return {
            "fee_percent": self.fee_percent,
            "minimum_fee_uah": self.minimum_fee_uah,
            "invoices_spend": self.invoices_spend,
            "payment_days": self.payment_days,
        }


class AdAccount(models.Model):
    class Platform(models.TextChoices):
        GOOGLE_ADS = CorePlatform.GOOGLE_ADS.value, CorePlatform.GOOGLE_ADS.label
        META = CorePlatform.META.value, CorePlatform.META.label
        TIKTOK = CorePlatform.TIKTOK.value, CorePlatform.TIKTOK.label

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="accounts")
    platform = models.CharField(max_length=16, choices=Platform)
    account_id = models.CharField(
        "account id",
        max_length=32,
        help_text="As the platform shows it: 555-123-0001, act_123 or 7301...; stored as the "
        "platform's API expects it.",
    )
    name = models.CharField(max_length=200)
    currency = models.CharField(
        max_length=3, help_text="ISO 4217, such as UAH or EUR; checked against the platform."
    )
    timezone = models.CharField("time zone", max_length=64, default="Europe/Kyiv")
    lookback_days = models.PositiveSmallIntegerField(
        "lookback, days",
        null=True,
        blank=True,
        help_text="Recent days fetched again on every run, 1 to 90; empty for the platform's "
        f"default: Google Ads {DEFAULT_LOOKBACK_DAYS[CorePlatform.GOOGLE_ADS]}, Meta and TikTok "
        f"{DEFAULT_LOOKBACK_DAYS[CorePlatform.META]}.",
    )
    conversions_count = ArrayField(
        models.CharField(max_length=100),
        null=True,
        blank=True,
        verbose_name="conversions",
        help_text="Meta action types or TikTok metrics that count as conversions, separated by "
        "commas; empty for the platform's default. Google Ads uses the account's own settings.",
    )
    conversions_value = ArrayField(
        models.CharField(max_length=100),
        null=True,
        blank=True,
        verbose_name="conversion value",
        help_text="The action types or metrics summed as the conversion value; may be empty.",
    )
    is_active = models.BooleanField("active", default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["client__name", "platform", "name"]
        verbose_name = "ad account"
        constraints = [
            models.UniqueConstraint(
                fields=["platform", "account_id"], name="ad_accounts_one_per_platform_id"
            ),
            models.CheckConstraint(
                condition=Q(platform__in=[p.value for p in CorePlatform]),
                name="ad_accounts_platform_is_known",
            ),
            models.CheckConstraint(
                condition=Q(currency__regex=r"^[A-Z]{3}$"), name="ad_accounts_currency_is_iso"
            ),
            models.CheckConstraint(
                condition=Q(lookback_days__isnull=True)
                | Q(lookback_days__gte=1, lookback_days__lte=90),
                name="ad_accounts_lookback_1_to_90_days",
            ),
            # Either both empty for the default, or something to count and a list of values. The
            # explicit IS NOT NULL keeps the check from being NULL, which Postgres would accept.
            models.CheckConstraint(
                condition=Q(conversions_count__isnull=True, conversions_value__isnull=True)
                | Q(
                    conversions_count__isnull=False,
                    conversions_count__len__gte=1,
                    conversions_value__isnull=False,
                ),
                name="ad_accounts_conversions_count_something",
            ),
            models.CheckConstraint(
                condition=~Q(platform=CorePlatform.GOOGLE_ADS.value)
                | Q(conversions_count__isnull=True),
                name="ad_accounts_google_ads_counts_its_own_conversions",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_platform_display()} {self.account_id} ({self.name})"

    def clean(self) -> None:
        if self.conversions_count == []:
            self.conversions_count = None
        if self.conversions_count is not None and self.conversions_value is None:
            self.conversions_value = []
        if self.conversions_count is None:
            self.conversions_value = None
        checked = _checked(AccountIn, self.as_input(), {"conversions": "conversions_count"})
        self.account_id = checked.account_id

    def as_input(self) -> dict[str, Any]:
        """This account as the accounts file would write it, for the core's rules and the API."""
        return {
            "platform": self.platform,
            "account_id": self.account_id,
            "name": self.name,
            "currency": self.currency,
            "timezone": self.timezone,
            "lookback_days": self.lookback_days,
            "conversions": (
                None
                if self.conversions_count is None
                else {"count": self.conversions_count, "value": self.conversions_value or []}
            ),
        }


class MonthlyBudget(models.Model):
    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="budgets")
    month = models.DateField(help_text="The first day of the month.")
    amount_uah = models.DecimalField("budget, UAH", max_digits=14, decimal_places=2)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["client__name", "month"]
        verbose_name = "monthly budget"
        constraints = [
            models.UniqueConstraint(
                fields=["client", "month"], name="monthly_budgets_one_per_client_month"
            ),
            models.CheckConstraint(
                condition=Q(month__day=1), name="monthly_budgets_month_is_its_first_day"
            ),
            models.CheckConstraint(
                condition=Q(amount_uah__gte=0), name="monthly_budgets_not_negative"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.client} {self.month:%Y-%m}: {self.amount_uah} UAH"

    def clean(self) -> None:
        _checked(
            BudgetIn,
            {"client_id": self.client.slug, "month": self.month, "budget_uah": self.amount_uah},
            {"client_id": "client", "budget_uah": "amount_uah"},
        )


def _checked[M: BaseModel](model: type[M], values: dict[str, Any], fields: dict[str, str]) -> M:
    """`values` checked by a core input model, its errors put on the Django fields they concern."""
    try:
        return model.model_validate(values)
    except ValidationError as e:
        errors: dict[str, list[str]] = {}
        for item in e.errors():
            name = str(item["loc"][0]) if item["loc"] else NON_FIELD_ERRORS
            message = str(item["msg"]).removeprefix("Value error, ")
            errors.setdefault(fields.get(name, name), []).append(message)
        raise DjangoValidationError(errors) from e
