"""Who may change what, and where a request comes from.

Everyone signed in with a role may read every client. Changing a client's budgets or handling its
alerts needs the change permission and either the client in one's care or the lead permission.
The check lives here and the views call it, so a second way in cannot skip it.
"""

from typing import TypeIs

from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import AbstractUser, AnonymousUser
from django.db.models import QuerySet
from django.http import HttpRequest

from adspend.web.clients.models import Client

type User = AbstractBaseUser | AnonymousUser


def can_manage(user: User, client: Client) -> bool:
    """Whether this user may set the client's budgets and handle its alerts."""
    if not _active(user):
        return False
    if user.has_perm("clients.manage_any_client"):
        return True
    return client.account_manager_id == user.pk and user.has_perm("clients.change_monthlybudget")


def managed_clients(user: User) -> QuerySet[Client]:
    """The clients whose budgets and alerts this user may change."""
    if not _active(user):
        return Client.objects.none()
    if user.has_perm("clients.manage_any_client"):
        return Client.objects.all()
    if not user.has_perm("clients.change_monthlybudget"):
        return Client.objects.none()
    return Client.objects.filter(account_manager_id=user.pk)


def _active(user: User) -> TypeIs[AbstractUser]:
    """A signed-in user who still may: anonymous users and disabled accounts may not."""
    return isinstance(user, AbstractUser) and user.is_authenticated and user.is_active


def client_ip(request: HttpRequest) -> str | None:
    """The address the request came from, for the sign-in lockout.

    Behind proxies, each appends the address it was called from to X-Forwarded-For, so the one
    the first proxy saw is that many entries from the right; anything left of it the caller could
    have written. Without proxies, the connection's own address.
    """
    proxies = settings.ADSPEND_PROXIES
    if proxies:
        forwarded = str(request.META.get("HTTP_X_FORWARDED_FOR", ""))
        addresses = [address.strip() for address in forwarded.split(",") if address.strip()]
        if len(addresses) >= proxies:
            return addresses[-proxies]
    remote = request.META.get("REMOTE_ADDR")
    return str(remote) if remote else None
