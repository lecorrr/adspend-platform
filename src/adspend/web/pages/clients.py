"""The client pages: the list, one client with its accounts, budgets and pacing, and the budget
form, which only the client's account manager or a lead may use."""

from datetime import date

from django import forms
from django.contrib import messages
from django.contrib.admin.models import ADDITION, CHANGE, LogEntry
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, OuterRef, Q, Subquery
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from adspend.web.clients.access import can_manage
from adspend.web.clients.models import Client, MonthlyBudget
from adspend.web.pacing.models import PacingAlert, PacingSnapshot
from adspend.web.pages import common

# The client page shows the budgets from a quarter back to half a year ahead.
_MONTHS_BACK = 3
_MONTHS_AHEAD = 6


class BudgetForm(forms.ModelForm[MonthlyBudget]):
    class Meta:
        model = MonthlyBudget
        fields = ["amount_uah"]


@require_GET
@login_required
@permission_required("clients.view_client", raise_exception=True)
def client_list(request: HttpRequest) -> HttpResponse:
    this_month = common.today().replace(day=1)
    budget = MonthlyBudget.objects.filter(client=OuterRef("pk"), month=this_month)
    latest = PacingSnapshot.objects.filter(client=OuterRef("pk")).order_by("-through_day")
    clients = (
        Client.objects.select_related("account_manager")
        .annotate(
            active_accounts=Count("accounts", filter=Q(accounts__is_active=True)),
            budget_this_month=Subquery(budget.values("amount_uah")[:1]),
            latest_status=Subquery(latest.values("status")[:1]),
        )
        .order_by("-is_active", "name")
    )
    return render(
        request,
        "clients/client_list.html",
        {"section": "clients", "clients": clients, "this_month": this_month},
    )


@require_GET
@login_required
@permission_required("clients.view_client", raise_exception=True)
def client_detail(request: HttpRequest, slug: str) -> HttpResponse:
    client = get_object_or_404(Client.objects.select_related("account_manager"), slug=slug)
    this_month = common.today().replace(day=1)
    months = [_add_months(this_month, offset) for offset in range(-_MONTHS_BACK, _MONTHS_AHEAD + 1)]
    budgets = {
        budget.month: budget
        for budget in client.budgets.filter(month__in=months).select_related("updated_by")
    }
    latest = client.pacing.order_by("-through_day").first()
    pacing = client.pacing.filter(month=latest.month).order_by("-through_day") if latest else []
    return render(
        request,
        "clients/client_detail.html",
        {
            "section": "clients",
            "client": client,
            "accounts": client.accounts.order_by("-is_active", "platform", "name"),
            "budget_months": [(month, budgets.get(month)) for month in months],
            "this_month": this_month,
            "pacing": pacing,
            "alerts": client.alerts.order_by("-opened_on")[:20],
            "active_states": (PacingAlert.State.OPEN, PacingAlert.State.ACKNOWLEDGED),
            "can_manage": can_manage(request.user, client),
        },
    )


@require_http_methods(["GET", "POST"])
@login_required
@permission_required("clients.change_monthlybudget", raise_exception=True)
def budget_form(request: HttpRequest, slug: str, month: date) -> HttpResponse:
    client = get_object_or_404(Client, slug=slug)
    if not can_manage(request.user, client):
        raise PermissionDenied("this client is not in your care")
    first_day = month
    budget = MonthlyBudget.objects.filter(client=client, month=first_day).first()
    instance = budget or MonthlyBudget(client=client, month=first_day)
    form = BudgetForm(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid():
        user_id = common.signed_in_id(request)
        with transaction.atomic():
            saved = form.save(commit=False)
            saved.updated_by_id = user_id
            saved.save()
            LogEntry.objects.log_actions(
                user_id=user_id,
                queryset=[saved],
                action_flag=ADDITION if budget is None else CHANGE,
                change_message=f"Budget for {first_day:%B %Y} set to {saved.amount_uah} UAH",
            )
        messages.success(request, f"{client}: {first_day:%B %Y} budget saved.")
        return redirect(client)
    return render(
        request,
        "clients/budget_form.html",
        {
            "section": "clients",
            "client": client,
            "month": first_day,
            "form": form,
            "existing": budget,
        },
    )


def _add_months(first_day: date, months: int) -> date:
    index = first_day.year * 12 + first_day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)
