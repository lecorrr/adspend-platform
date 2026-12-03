"""Pacing and alerts in the admin, read only: the job writes the one, the evaluation the other."""

from django.contrib import admin
from django.db.models import Model
from django.http import HttpRequest

from adspend.web.pacing.models import PacingAlert, PacingSnapshot


class _ReadOnly[M: Model](admin.ModelAdmin[M]):
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: M | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: M | None = None) -> bool:
        return False


@admin.register(PacingSnapshot)
class PacingSnapshotAdmin(_ReadOnly[PacingSnapshot]):
    list_display = ["client", "through_day", "status", "pacing", "spend_to_date_uah", "budget_uah"]
    list_filter = ["status", "through_day"]
    search_fields = ["client__name", "client__slug"]
    list_select_related = ["client"]
    date_hierarchy = "through_day"


@admin.register(PacingAlert)
class PacingAlertAdmin(_ReadOnly[PacingAlert]):
    list_display = ["client", "month", "kind", "state", "opened_on", "last_seen_on", "resolved_on"]
    list_filter = ["state", "kind", "month"]
    search_fields = ["client__name", "client__slug"]
    list_select_related = ["client"]
