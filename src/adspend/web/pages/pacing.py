"""The pacing pages: the latest day for every client, and the alerts to act on."""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied
from django.db.models import Case, Max, When
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from adspend.web.clients.access import can_manage, managed_clients
from adspend.web.clients.models import Client
from adspend.web.pacing.alerts import ACTIVE, AlertNotOpen, acknowledge, active_alerts
from adspend.web.pacing.models import PacingAlert, PacingSnapshot
from adspend.web.pages import common


class AcknowledgeForm(forms.Form):
    note = forms.CharField(
        max_length=2000,
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="What is being done about it, for whoever looks next.",
    )


@require_GET
def healthz(request: HttpRequest) -> HttpResponse:
    """For Cloud Run's checks: the process answers. It touches no database on purpose."""
    return HttpResponse("ok", content_type="text/plain")


@require_GET
@login_required
@permission_required("pacing.view_pacingsnapshot", raise_exception=True)
def dashboard(request: HttpRequest) -> HttpResponse:
    latest = PacingSnapshot.objects.aggregate(day=Max("through_day"))["day"]
    snapshots = list(
        PacingSnapshot.objects.filter(through_day=latest)
        .select_related("client", "client__account_manager")
        .order_by("client__name")
    )
    alerts: dict[int, list[PacingAlert]] = {}
    for alert in active_alerts().order_by("opened_on"):
        alerts.setdefault(alert.client_id, []).append(alert)
    paced = {snapshot.client_id for snapshot in snapshots}
    rows = [(snapshot, alerts.get(snapshot.client_id, [])) for snapshot in snapshots]
    return render(
        request,
        "pacing/dashboard.html",
        {
            "section": "pacing",
            "through_day": latest,
            "rows": rows,
            "unpaced": Client.objects.filter(is_active=True).exclude(pk__in=paced),
            "open_alerts": sum(len(items) for items in alerts.values()),
        },
    )


@require_GET
@login_required
@permission_required("pacing.view_pacingalert", raise_exception=True)
def alert_list(request: HttpRequest) -> HttpResponse:
    alerts = (
        PacingAlert.objects.filter(state__in=ACTIVE)
        .select_related("client", "acknowledged_by")
        # Open ones first: they still want someone to look.
        .order_by(
            Case(When(state=PacingAlert.State.OPEN, then=0), default=1),
            "-opened_on",
            "client__name",
        )
    )
    resolved = (
        PacingAlert.objects.filter(state=PacingAlert.State.RESOLVED)
        .select_related("client")
        .order_by("-resolved_on", "client__name")[:20]
    )
    return render(
        request,
        "pacing/alert_list.html",
        {
            "section": "alerts",
            "alerts": alerts,
            "resolved": resolved,
            "manageable": set(managed_clients(request.user).values_list("pk", flat=True)),
            "form": AcknowledgeForm(),
        },
    )


@require_POST
@login_required
@permission_required("pacing.change_pacingalert", raise_exception=True)
def acknowledge_alert(request: HttpRequest, pk: int) -> HttpResponse:
    alert = get_object_or_404(PacingAlert.objects.select_related("client"), pk=pk)
    if not can_manage(request.user, alert.client):
        raise PermissionDenied("this client is not in your care")
    form = AcknowledgeForm(request.POST)
    if not form.is_valid():
        messages.error(request, "The note is too long.")
        return redirect("alerts")
    try:
        acknowledge(alert.pk, common.signed_in_id(request), form.cleaned_data["note"], common.now())
    except AlertNotOpen as e:
        messages.warning(request, f"Not acknowledged: {e}.")
        return redirect("alerts")
    messages.success(request, f"Acknowledged: {alert.client}, {alert.get_kind_display()}.")
    return redirect("alerts")
