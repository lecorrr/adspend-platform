from django.urls import path

from adspend.web.api import views

urlpatterns = [
    # Public: the only route here without a caller check; test_api keeps that list closed.
    path("health", views.health, name="api-health"),
    path("clients", views.clients, name="api-clients"),
    path("budgets", views.budgets, name="api-budgets"),
    path("billing-terms", views.billing_terms, name="api-billing-terms"),
    path("pacing/<str:day>", views.pacing, name="api-pacing"),
    path("alerts/deliver", views.deliver_alerts, name="api-alerts-deliver"),
]
