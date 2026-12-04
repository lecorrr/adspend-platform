"""The pacing the daily job sends each morning, and the alerts it raises.

A snapshot is one client's month so far, as of one day, exactly as dbt computed it. An alert is
a client off its budget's pace in one month: it opens the first day the status says so, stays
active while it does, and resolves itself when the status changes or the month ends. Where the
alerts are sent on, each opening and resolution also leaves a notice for the relay to deliver.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from adspend.core.pacing import PacingStatus
from adspend.web.clients.models import Client

_STATUSES = [(status.value, status.value.replace("_", " ")) for status in PacingStatus]


class PacingSnapshot(models.Model):
    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="pacing")
    through_day = models.DateField(help_text="The last complete day the spend covers.")
    month = models.DateField()
    days_elapsed = models.PositiveSmallIntegerField()
    days_in_month = models.PositiveSmallIntegerField()
    budget_uah = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    spend_to_date_uah = models.DecimalField(max_digits=16, decimal_places=2)
    expected_to_date_uah = models.DecimalField(max_digits=16, decimal_places=2, null=True)
    pacing = models.DecimalField(max_digits=10, decimal_places=3, null=True)
    projected_spend_uah = models.DecimalField(max_digits=16, decimal_places=2)
    status = models.CharField(max_length=16, choices=_STATUSES)
    received_at = models.DateTimeField()

    class Meta:
        ordering = ["-through_day", "client__name"]
        get_latest_by = "through_day"
        constraints = [
            models.UniqueConstraint(
                fields=["client", "through_day"], name="pacing_snapshots_one_per_client_day"
            ),
            models.CheckConstraint(
                condition=Q(status__in=[s.value for s in PacingStatus]),
                name="pacing_snapshots_status_is_known",
            ),
            models.CheckConstraint(
                condition=Q(budget_uah__isnull=True, status=PacingStatus.NO_BUDGET.value)
                | (Q(budget_uah__isnull=False) & ~Q(status=PacingStatus.NO_BUDGET.value)),
                name="pacing_snapshots_no_budget_exactly_without_one",
            ),
        ]
        indexes = [
            # The dashboard's question: which day is the latest, and what did it say?
            models.Index(fields=["-through_day"], name="pacing_snapshots_latest_first"),
        ]

    def __str__(self) -> str:
        return f"{self.client} through {self.through_day}: {self.status}"


class PacingAlert(models.Model):
    class Kind(models.TextChoices):
        OVER = PacingStatus.OVER.value, "over budget"
        UNDER = PacingStatus.UNDER.value, "under budget"
        NO_BUDGET = PacingStatus.NO_BUDGET.value, "no budget"

    class State(models.TextChoices):
        OPEN = "open", "open"
        ACKNOWLEDGED = "acknowledged", "acknowledged"
        RESOLVED = "resolved", "resolved"

    class Resolution(models.TextChoices):
        BACK_ON_TRACK = "back_on_track", "back on track"
        CHANGED = "changed", "the status changed"
        MONTH_ENDED = "month_ended", "the month ended"
        NO_DATA = "no_data", "no pacing for the client"

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="alerts")
    month = models.DateField()
    kind = models.CharField(max_length=16, choices=Kind)
    state = models.CharField(max_length=16, choices=State, default=State.OPEN)
    opened_on = models.DateField(help_text="The first day the pacing said so.")
    last_seen_on = models.DateField(help_text="The latest day the pacing still said so.")
    pacing_at_open = models.DecimalField(max_digits=10, decimal_places=3, null=True)
    latest_pacing = models.DecimalField(max_digits=10, decimal_places=3, null=True)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    note = models.TextField(blank=True, max_length=2000)
    resolved_on = models.DateField(null=True, blank=True)
    resolution = models.CharField(max_length=16, choices=Resolution, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-opened_on", "client__name"]
        constraints = [
            # One open or acknowledged alert of a kind per client and month; the evaluation's
            # own check gives way to this one if two runs ever race.
            models.UniqueConstraint(
                fields=["client", "month", "kind"],
                condition=~Q(state="resolved"),
                name="pacing_alerts_one_active_per_kind",
            ),
            models.CheckConstraint(
                condition=(Q(state="resolved", resolved_on__isnull=False) & ~Q(resolution=""))
                | (~Q(state="resolved") & Q(resolved_on__isnull=True, resolution="")),
                name="pacing_alerts_resolved_exactly_with_a_day_and_reason",
            ),
            models.CheckConstraint(
                condition=~Q(state="acknowledged") | Q(acknowledged_at__isnull=False),
                name="pacing_alerts_acknowledged_with_a_time",
            ),
            models.CheckConstraint(
                condition=Q(month__day=1), name="pacing_alerts_month_is_its_first_day"
            ),
        ]
        indexes = [
            models.Index(
                fields=["state", "-opened_on"],
                condition=~Q(state="resolved"),
                name="pacing_alerts_active",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.client} {self.month:%Y-%m} {self.get_kind_display()} ({self.state})"


class AlertEvent(models.TextChoices):
    OPENED = "alert.opened", "opened"
    RESOLVED = "alert.resolved", "resolved"


class AlertNotice(models.Model):
    """An alert's opening or resolution to tell people about.

    Written in the transaction that changes the alert, so no change is lost and none is told
    that did not happen; the relay then delivers it to n8n, trying again until n8n takes it.
    """

    Event = AlertEvent

    alert = models.ForeignKey(PacingAlert, on_delete=models.CASCADE, related_name="notices")
    event = models.CharField(max_length=16, choices=Event)
    # What the message says, as the alert was when it changed; the relay signs and sends it.
    payload = models.JSONField()
    created_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    # When the relay may take it next: now for a new notice, later after a failure, and a little
    # later while one relay is delivering it, so no other relay takes it as well.
    next_attempt_at = models.DateTimeField()
    sent_at = models.DateTimeField(null=True, blank=True)
    # Set after the last attempt failed; the notice stays here, in the admin, and is not sent.
    gave_up_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["alert", "event"], name="alert_notices_one_per_event"),
            models.CheckConstraint(
                condition=Q(event__in=[event.value for event in AlertEvent]),
                name="alert_notices_event_is_known",
            ),
            models.CheckConstraint(
                condition=Q(sent_at__isnull=True) | Q(gave_up_at__isnull=True),
                name="alert_notices_sent_or_given_up_not_both",
            ),
        ]
        indexes = [
            # The relay's question: which notices are waiting, and since when may each go?
            models.Index(
                fields=["next_attempt_at"],
                condition=Q(sent_at__isnull=True, gave_up_at__isnull=True),
                name="alert_notices_waiting",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.alert}: {self.get_event_display()}"
