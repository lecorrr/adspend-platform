"""Every question put to the assistant, for the leads to read: what was asked, what came back,
and what it took. Read only; a superuser may delete one."""

from django.contrib import admin
from django.http import HttpRequest

from adspend.web.assistant.models import Exchange


@admin.register(Exchange)
class ExchangeAdmin(admin.ModelAdmin[Exchange]):
    list_display = ["asked_at", "user", "question", "status", "model", "ms", "input_tokens"]
    list_filter = ["status", "model", "prompt_version"]
    search_fields = ["question", "answer", "conversation__user__username"]
    list_select_related = ["conversation__user"]
    date_hierarchy = "asked_at"

    @admin.display(ordering="conversation__user__username")
    def user(self, exchange: Exchange) -> str:
        return exchange.conversation.user.get_username()

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Exchange | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Exchange | None = None) -> bool:
        return bool(request.user.is_superuser)
