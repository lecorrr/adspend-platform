"""What every page needs: the signed-in user's id, and the clock, which tests set."""

from datetime import date, datetime

from django.core.exceptions import PermissionDenied
from django.http import HttpRequest
from django.utils import timezone


def signed_in_id(request: HttpRequest) -> int:
    """The id of the user behind a request that login_required let through."""
    if not request.user.is_authenticated or request.user.pk is None:
        raise PermissionDenied("sign in first")
    return int(request.user.pk)


def now() -> datetime:
    return timezone.now()


def today() -> date:
    """The agency's calendar day."""
    return timezone.localdate()
