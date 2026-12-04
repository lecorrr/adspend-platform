"""The assistant's page: a conversation, the question form, and one's recent conversations.

Everyone with a role may ask, within the daily limits; each person sees only their own
conversations. The model's answer comes back before the page does, a few seconds as a rule.
"""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from adspend.web.assistant import service
from adspend.web.assistant.models import Conversation
from adspend.web.pages import common

_RECENT = 15


class QuestionForm(forms.Form):
    question = forms.CharField(
        max_length=1000,
        widget=forms.Textarea(
            attrs={"rows": 3, "placeholder": "How much did Kvitka spend in November?"}
        ),
    )
    conversation = forms.IntegerField(required=False, widget=forms.HiddenInput)


@require_GET
@login_required
@permission_required("assistant.add_exchange", raise_exception=True)
def assistant(request: HttpRequest) -> HttpResponse:
    return _page(request, None)


@require_GET
@login_required
@permission_required("assistant.add_exchange", raise_exception=True)
def conversation(request: HttpRequest, pk: int) -> HttpResponse:
    # Another person's conversation is as good as missing.
    current = get_object_or_404(Conversation, pk=pk, user_id=common.signed_in_id(request))
    return _page(request, current)


@require_POST
@login_required
@permission_required("assistant.add_exchange", raise_exception=True)
def ask(request: HttpRequest) -> HttpResponse:
    form = QuestionForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Write a question of up to 1000 characters.")
        return redirect("assistant")
    current = None
    if form.cleaned_data["conversation"]:
        current = get_object_or_404(
            Conversation,
            pk=form.cleaned_data["conversation"],
            user_id=common.signed_in_id(request),
        )
    if not service.assistant_settings().ready:
        messages.error(request, "The assistant is not set up here.")
        return redirect(current.get_absolute_url() if current else "assistant")
    try:
        exchange = service.start(
            common.signed_in_id(request),
            current,
            form.cleaned_data["question"].strip(),
            common.now(),
        )
    except service.LimitReached as e:
        messages.warning(request, f"Not asked: {e}.")
        return redirect(current.get_absolute_url() if current else "assistant")
    service.answer(exchange, common.today(), common.now)
    return redirect(f"{exchange.conversation.get_absolute_url()}#q{exchange.pk}")


def _page(request: HttpRequest, current: Conversation | None) -> HttpResponse:
    user_id = common.signed_in_id(request)
    recent = Conversation.objects.filter(user_id=user_id).order_by("-started_at")[:_RECENT]
    form = QuestionForm(initial={"conversation": current.pk if current else None})
    return render(
        request,
        "assistant/page.html",
        {
            "section": "assistant",
            "current": current,
            "exchanges": current.exchanges.order_by("asked_at", "pk") if current else [],
            "recent": recent,
            "form": form,
            "ready": service.assistant_settings().ready,
            "allowance": service.allowance(user_id, common.now()),
            "lost_before": common.now() - service.LOST_AFTER,
        },
    )
