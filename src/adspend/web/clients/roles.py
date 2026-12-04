"""The three roles, as Django groups that every migrate brings up to date.

- Viewers read everything and ask the assistant.
- Account managers also set budgets and handle alerts, for the clients they manage.
- Leads do that for every client and keep the clients and ad accounts in the admin, where they
  can also read every question put to the assistant and how each alert notice was delivered;
  they need staff status to open it.
"""

from typing import Any

from django.apps import AppConfig
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ImproperlyConfigured
from django.db import DEFAULT_DB_ALIAS

VIEWERS = "Viewers"
MANAGERS = "Account managers"
LEADS = "Leads"

_VIEW = (
    "clients.view_client",
    "clients.view_adaccount",
    "clients.view_monthlybudget",
    "pacing.view_pacingsnapshot",
    "pacing.view_pacingalert",
    "assistant.add_exchange",
)
_MANAGE = ("clients.add_monthlybudget", "clients.change_monthlybudget", "pacing.change_pacingalert")
_LEAD = (
    "clients.manage_any_client",
    "clients.add_client",
    "clients.change_client",
    "clients.add_adaccount",
    "clients.change_adaccount",
    "assistant.view_exchange",
    "pacing.view_alertnotice",
)
ROLES = {VIEWERS: _VIEW, MANAGERS: _VIEW + _MANAGE, LEADS: _VIEW + _MANAGE + _LEAD}
# The last app whose permissions the roles use; its post_migrate comes after the others'.
_LAST_APP = "adspend.web.assistant"


def ensure_roles(sender: AppConfig, using: str = DEFAULT_DB_ALIAS, **kwargs: Any) -> None:
    """Creates the groups and sets exactly their permissions; run by post_migrate."""
    if sender.name != _LAST_APP:
        return
    for name, permissions in ROLES.items():
        group, _ = Group.objects.using(using).get_or_create(name=name)
        group.permissions.set([_permission(using, permission) for permission in permissions])


def _permission(using: str, dotted: str) -> Permission:
    app_label, codename = dotted.split(".")
    try:
        return Permission.objects.using(using).get(
            content_type__app_label=app_label, codename=codename
        )
    except Permission.DoesNotExist as e:
        raise ImproperlyConfigured(
            f"a role needs the permission {dotted}, which no model has"
        ) from e
