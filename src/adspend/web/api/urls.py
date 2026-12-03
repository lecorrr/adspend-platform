from django.urls import path

from adspend.web.api import views

urlpatterns = [
    path("clients", views.clients, name="api-clients"),
    path("budgets", views.budgets, name="api-budgets"),
    path("pacing/<str:day>", views.pacing, name="api-pacing"),
]
