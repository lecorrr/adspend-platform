"""The admin, for leads: clients with their contracts, and their ad accounts. Budgets are set on
the client pages, where the account manager check applies; here they can be read."""

from django.contrib import admin
from django.http import HttpRequest

from adspend.web.clients.models import AdAccount, Client, MonthlyBudget


class AdAccountInline(admin.TabularInline[AdAccount, Client]):
    model = AdAccount
    extra = 0
    fields = ["platform", "account_id", "name", "currency", "timezone", "is_active"]
    show_change_link = True


@admin.register(Client)
class ClientAdmin(admin.ModelAdmin[Client]):
    list_display = ["name", "slug", "account_manager", "fee_percent", "is_active"]
    list_filter = ["is_active", "account_manager", "invoices_spend"]
    search_fields = ["name", "slug"]
    fieldsets = [
        (None, {"fields": ["slug", "name", "account_manager", "is_active"]}),
        (
            "Contract",
            {
                "fields": ["fee_percent", "minimum_fee_uah", "invoices_spend", "payment_days"],
                "description": "What the monthly billing invoices. Without a fee the client "
                "is not billed.",
            },
        ),
    ]
    inlines = [AdAccountInline]

    def get_readonly_fields(
        self, request: HttpRequest, obj: Client | None = None
    ) -> list[str] | tuple[str, ...]:
        # Landed rows and reports carry the id; renaming it would orphan them.
        return ("slug",) if obj is not None else ()


@admin.register(AdAccount)
class AdAccountAdmin(admin.ModelAdmin[AdAccount]):
    list_display = ["name", "client", "platform", "account_id", "currency", "is_active"]
    list_filter = ["platform", "is_active", "currency"]
    search_fields = ["name", "account_id", "client__name", "client__slug"]
    list_select_related = ["client"]
    fields = [
        "client",
        "platform",
        "account_id",
        "name",
        "currency",
        "timezone",
        "lookback_days",
        "conversions_count",
        "conversions_value",
        "is_active",
    ]


@admin.register(MonthlyBudget)
class MonthlyBudgetAdmin(admin.ModelAdmin[MonthlyBudget]):
    list_display = ["client", "month", "amount_uah", "updated_by", "updated_at"]
    list_filter = ["month"]
    search_fields = ["client__name", "client__slug"]
    list_select_related = ["client", "updated_by"]
    date_hierarchy = "month"

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: MonthlyBudget | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: MonthlyBudget | None = None) -> bool:
        return False
