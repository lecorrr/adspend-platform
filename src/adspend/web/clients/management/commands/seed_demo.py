"""`adspend-web seed_demo`: the synthetic clients with their contracts, ad accounts and budgets,
for a demo.

They are the ones the fake platforms generate data for, so with the app as the daily job's source
the first run lands the same numbers the local demo shows. Running it again changes nothing.
"""

from argparse import ArgumentParser
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from adspend.core.accounts import BillingIn, read_accounts_toml
from adspend.core.budgets import parse_budgets_csv
from adspend.core.errors import ConfigError
from adspend.core.money import from_micros
from adspend.web.clients.models import AdAccount, Client, MonthlyBudget


class Command(BaseCommand):
    help = "Load the synthetic clients, ad accounts and budgets; running it again changes nothing."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--accounts", type=Path, default=Path("config/accounts.synthetic.toml"))
        parser.add_argument("--budgets", type=Path, default=Path("config/budgets.synthetic.csv"))

    def handle(self, *args: Any, **options: Any) -> None:
        accounts_file: Path = options["accounts"]
        budgets_file: Path = options["budgets"]
        try:
            document = read_accounts_toml(_read(accounts_file), str(accounts_file))
            budgets = parse_budgets_csv(_read(budgets_file), str(budgets_file))
        except ConfigError as e:
            raise CommandError(str(e)) from e
        with transaction.atomic():
            clients = {}
            accounts = 0
            for entry in document.clients:
                client, _ = Client.objects.update_or_create(
                    slug=entry.id,
                    defaults={"name": entry.name, "is_active": True, **_contract(entry.billing)},
                )
                clients[entry.id] = client
                for account in entry.accounts:
                    conversions = account.conversions
                    AdAccount.objects.update_or_create(
                        platform=account.platform.value,
                        account_id=account.account_id,
                        defaults={
                            "client": client,
                            "name": account.name,
                            "currency": account.currency,
                            "timezone": account.timezone,
                            "lookback_days": account.lookback_days,
                            "conversions_count": list(conversions.count) if conversions else None,
                            "conversions_value": list(conversions.value) if conversions else None,
                            "is_active": True,
                        },
                    )
                    accounts += 1
            for budget in budgets:
                if budget.client_id not in clients:
                    raise CommandError(f"{budgets_file}: {budget.client_id} is not a client")
                MonthlyBudget.objects.update_or_create(
                    client=clients[budget.client_id],
                    month=budget.month,
                    defaults={"amount_uah": from_micros(budget.budget_micros)},
                )
        self.stdout.write(
            f"{len(clients)} clients, {accounts} ad accounts and {len(budgets)} budgets loaded"
        )


def _contract(billing: BillingIn | None) -> dict[str, Any]:
    """The client's contract fields; a client without a billing table has no fee."""
    if billing is None:
        return {"fee_percent": None}
    return {
        "fee_percent": billing.fee_percent,
        "minimum_fee_uah": billing.minimum_fee_uah,
        "invoices_spend": billing.invoices_spend,
        "payment_days": billing.payment_days,
    }


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as e:
        raise CommandError(f"cannot read {path}: {e.strerror}") from e
