"""Conversations with the assistant, and each question in them with its answer and its trace.

An exchange is stored before the question goes to the model, as pending, so the daily limits
count it at once; it gets its answer, or why there is none, when the model is done. What each
answer took is kept beside it: the tools called and with what, the model and the prompt's
version, the tokens and the time. Reading these back is how the assistant gets better.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.urls import reverse


class Conversation(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="conversations"
    )
    started_at = models.DateTimeField()
    # The first question, cut short, to tell conversations apart in a list.
    title = models.CharField(max_length=120)

    class Meta:
        ordering = ["-started_at"]
        indexes = [
            models.Index(fields=["user", "-started_at"], name="conversations_users_latest"),
        ]

    def __str__(self) -> str:
        return self.title

    def get_absolute_url(self) -> str:
        return reverse("conversation", args=[self.pk])


class ExchangeStatus(models.TextChoices):
    PENDING = "pending", "asked"
    ANSWERED = "answered", "answered"
    NOT_IN_DATA = "not_in_data", "not in the data"
    OUT_OF_SCOPE = "out_of_scope", "not about ad spend"
    INCOMPLETE = "incomplete", "no answer in time"
    FAILED = "failed", "failed"


class Exchange(models.Model):
    Status = ExchangeStatus

    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="exchanges"
    )
    question = models.TextField(max_length=1000)
    asked_at = models.DateTimeField()
    status = models.CharField(max_length=16, choices=Status, default=Status.PENDING)
    answer = models.TextField(blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    # Figures in the answer that are neither in the tool results nor simple arithmetic on them.
    unsupported = models.JSONField(default=list, blank=True)
    # Each tool call: its name, its arguments as [name, value] pairs, whether it worked, how long
    # it took, and its error if it failed.
    tools = models.JSONField(default=list, blank=True)
    model = models.CharField(max_length=80, blank=True)
    prompt_version = models.CharField(max_length=40, blank=True)
    model_calls = models.PositiveSmallIntegerField(default=0)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    thinking_tokens = models.PositiveIntegerField(default=0)
    ms = models.PositiveIntegerField("time, ms", default=0)
    # Why there is no answer: the loop's limit, or what failed; never a secret.
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["asked_at", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=[status.value for status in ExchangeStatus]),
                name="exchanges_status_is_known",
            ),
            models.CheckConstraint(
                condition=~Q(question=""), name="exchanges_question_is_not_empty"
            ),
            models.CheckConstraint(
                condition=Q(status="pending", answered_at__isnull=True)
                | (~Q(status="pending") & Q(answered_at__isnull=False)),
                name="exchanges_answered_exactly_when_not_pending",
            ),
        ]
        indexes = [
            # The daily limits: how many questions since the day began, for one user or all.
            models.Index(fields=["asked_at"], name="exchanges_asked_at"),
        ]

    def __str__(self) -> str:
        return self.question[:80]
