"""Getting a Google Ads refresh token once, with the OAuth loopback flow and PKCE.

The browser signs in and Google redirects to a one-shot server on 127.0.0.1, which receives the
authorization code; the code and the PKCE verifier are then exchanged for a refresh token.
"""

import base64
import hashlib
import secrets
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
from pydantic import ValidationError

from adspend.connectors.http import Model, decode_json, send_request
from adspend.core.errors import AuthError, ConfigError, ResponseShapeError

SOURCE = "google_ads"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
SCOPE = "https://www.googleapis.com/auth/adwords"


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    url: str
    redirect_uri: str
    state: str = field(repr=False)
    verifier: str = field(repr=False)


def authorization_request(client_id: str, port: int) -> AuthorizationRequest:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    state = secrets.token_urlsafe(24)
    redirect_uri = f"http://127.0.0.1:{port}"
    query = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": SCOPE,
            # Offline access with forced consent is what makes Google return a refresh token.
            "access_type": "offline",
            "prompt": "consent",
            "code_challenge": challenge.rstrip(b"=").decode(),
            "code_challenge_method": "S256",
            "state": state,
        }
    )
    return AuthorizationRequest(f"{AUTH_URL}?{query}", redirect_uri, state, verifier)


class CallbackServer:
    """Receives the single redirect from Google on 127.0.0.1, on a free port."""

    def __init__(self) -> None:
        self._query: dict[str, list[str]] | None = None
        self._received = threading.Event()
        self._stopped = threading.Event()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                query = parse_qs(urlparse(self.path).query)
                # Browsers also ask for /favicon.ico; only the redirect carries code or error.
                if "code" not in query and "error" not in query:
                    self.send_error(404)
                    return
                server._query = query
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"Done. You can close this tab and return to the terminal.")
                server._received.set()

            def log_message(self, format: str, *args: object) -> None:
                """The query holds the authorization code; it is not logged."""

        self._http = HTTPServer(("127.0.0.1", 0), Handler)
        # handle_request returns after this many seconds, so the loop can notice a stop.
        self._http.timeout = 0.5

    @property
    def port(self) -> int:
        return self._http.server_address[1]

    def wait_for_code(self, request: AuthorizationRequest, timeout_s: float) -> str:
        thread = threading.Thread(target=self._serve, daemon=True)
        thread.start()
        try:
            if not self._received.wait(timeout_s):
                raise ConfigError(f"no sign-in completed within {timeout_s:.0f} s")
        finally:
            self._stopped.set()
            thread.join(timeout=5)
            self._http.server_close()
        query = self._query or {}
        if "error" in query:
            raise AuthError(SOURCE, f"sign-in failed: {query['error'][0]}")
        if query.get("state") != [request.state]:
            raise AuthError(SOURCE, "the redirect's state does not match; start again")
        codes = query.get("code")
        if not codes:
            raise AuthError(SOURCE, "the redirect has no authorization code")
        return codes[0]

    def _serve(self) -> None:
        while not (self._received.is_set() or self._stopped.is_set()):
            self._http.handle_request()


class _Tokens(Model):
    refresh_token: str


async def exchange_code(
    client: httpx.AsyncClient,
    token_url: str,
    client_id: str,
    client_secret: str,
    request: AuthorizationRequest,
    code: str,
) -> str:
    """The refresh token for an authorization code."""
    http_request = client.build_request(
        "POST",
        token_url,
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": request.redirect_uri,
            "code_verifier": request.verifier,
        },
    )
    response = await send_request(SOURCE, client, http_request)
    if response.status_code != 200:
        raise AuthError(SOURCE, f"the code exchange got HTTP {response.status_code}")
    try:
        return _Tokens.model_validate(decode_json(SOURCE, response)).refresh_token
    except ValidationError as e:
        raise ResponseShapeError(
            SOURCE, "no refresh token in the answer; revoke the app's access and sign in again"
        ) from e
