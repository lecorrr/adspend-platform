from django.urls import path, register_converter

from adspend.web.pages import assistant, clients, pacing
from adspend.web.pages.converters import MonthConverter

register_converter(MonthConverter, "month")

urlpatterns = [
    path("", pacing.dashboard, name="dashboard"),
    path("healthz", pacing.healthz, name="healthz"),
    path("alerts/", pacing.alert_list, name="alerts"),
    path("alerts/<int:pk>/acknowledge", pacing.acknowledge_alert, name="acknowledge-alert"),
    path("clients/", clients.client_list, name="clients"),
    path("clients/<slug:slug>/", clients.client_detail, name="client"),
    path("clients/<slug:slug>/budgets/<month:month>/", clients.budget_form, name="budget"),
    path("assistant/", assistant.assistant, name="assistant"),
    path("assistant/ask", assistant.ask, name="ask"),
    path("assistant/<int:pk>/", assistant.conversation, name="conversation"),
]
