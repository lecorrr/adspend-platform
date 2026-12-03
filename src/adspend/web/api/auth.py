"""Who may call the API.

On Google Cloud, the daily job sends a Google identity token for its service account. It is
accepted when Google signed it for this app's address (ADSPEND_WEB_API_AUDIENCE) and names a
verified account listed in ADSPEND_WEB_API_CALLERS. A local job may instead send the token the
app was given in ADSPEND_WEB_API_TOKEN. Nothing else gets in; the API uses no cookies.
"""

import hmac
from collections.abc import Mapping
from typing import Any

from django.conf import settings
from django.http import HttpRequest

# Google's clock and Cloud Run's may differ by a few seconds.
_CLOCK_SKEW_S = 10


class Unauthenticated(Exception):
    """No credential, or one that does not prove anything: 401."""


class Forbidden(Exception):
    """A proven caller that may not use the API: 403."""


class VerifierUnavailable(Exception):
    """Google's signing keys could not be fetched: 503, and the job tries again."""


def caller(request: HttpRequest) -> str:
    """Who sent the request, or an exception that says why it is refused."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise Unauthenticated("send Authorization: Bearer <token>")
    token = token.strip()
    shared = settings.ADSPEND_API_TOKEN
    if shared and hmac.compare_digest(token.encode(), shared.encode()):
        return "the local job"
    if not (settings.ADSPEND_API_AUDIENCE and settings.ADSPEND_API_CALLERS):
        raise Unauthenticated("this token is not accepted here")
    claims = verify_google_token(token, settings.ADSPEND_API_AUDIENCE)
    email = claims.get("email")
    if not isinstance(email, str) or claims.get("email_verified") is not True:
        raise Forbidden("the identity token names no verified account")
    if email not in settings.ADSPEND_API_CALLERS:
        raise Forbidden(f"{email} may not call this API")
    return email


def verify_google_token(token: str, audience: str) -> Mapping[str, Any]:
    """The claims of a Google-signed identity token for `audience`, checked for signature,
    issuer, audience and expiry."""
    from google.auth import exceptions as google_errors
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token

    try:
        claims: Mapping[str, Any] = id_token.verify_oauth2_token(
            token,
            google_requests.Request(),
            audience=audience,
            clock_skew_in_seconds=_CLOCK_SKEW_S,
        )
    except google_errors.TransportError as e:
        raise VerifierUnavailable("Google's signing keys could not be fetched") from e
    except (ValueError, google_errors.GoogleAuthError) as e:
        raise Unauthenticated(f"not a valid Google identity token for this app: {e}") from e
    return claims
