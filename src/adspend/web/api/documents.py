"""The API's answers, built with the core's own input models so they parse as the job expects."""

from typing import Any

from django.db.models import Prefetch

from adspend.core.accounts import AccountIn, AccountsDocument, BillingIn, ClientIn
from adspend.core.billing import BilledClientIn, BillingTermsDocument
from adspend.core.budgets import BudgetIn, BudgetsDocument
from adspend.web.clients.models import AdAccount, Client, MonthlyBudget


def clients_document() -> dict[str, Any] | None:
    """The active clients with their active ad accounts, or None when no client has one."""
    accounts = AdAccount.objects.filter(is_active=True).order_by("platform", "account_id")
    clients = (
        Client.objects.filter(is_active=True)
        .prefetch_related(Prefetch("accounts", queryset=accounts))
        .order_by("slug")
    )
    entries = tuple(
        ClientIn(
            id=client.slug,
            name=client.name,
            accounts=tuple(
                AccountIn.model_validate(account.as_input()) for account in client.accounts.all()
            ),
        )
        for client in clients
        if client.accounts.all()
    )
    if not entries:
        return None
    # The daily job has no use for the contract terms.
    return AccountsDocument(clients=entries).model_dump(
        mode="json", exclude={"clients": {"__all__": {"billing"}}}
    )


def billing_terms_document() -> dict[str, Any]:
    """Every client with a fee, active or not: billing invoices the months a client had spend,
    even once it has left."""
    clients = Client.objects.filter(fee_percent__isnull=False).order_by("slug")
    return BillingTermsDocument(
        clients=tuple(
            BilledClientIn(
                id=client.slug,
                name=client.name,
                billing=BillingIn.model_validate(client.billing_input()),
            )
            for client in clients
        )
    ).model_dump(mode="json")


def budgets_document() -> dict[str, Any]:
    """Every budget of every active client."""
    budgets = (
        MonthlyBudget.objects.filter(client__is_active=True)
        .select_related("client")
        .order_by("client__slug", "month")
    )
    return BudgetsDocument(
        budgets=tuple(
            BudgetIn(client_id=budget.client.slug, month=budget.month, budget_uah=budget.amount_uah)
            for budget in budgets
        )
    ).model_dump(mode="json")
