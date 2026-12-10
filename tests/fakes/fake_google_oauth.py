"""An in-process fake of Google's OAuth endpoints for mailbox-connect tests.

It is a ``requests`` transport adapter: mount it on a ``requests.Session`` and
every call to ``https://oauth2.googleapis.com`` / ``https://openidconnect.googleapis.com``
/ ``https://www.googleapis.com`` is answered here — no socket is opened. The
production code paths (``MailboxOAuthClient`` and google-auth's
``Credentials.refresh``) run unchanged against it.

Endpoints:

* ``POST /token`` ``grant_type=authorization_code`` — checks client id/secret,
  redirect URI and the PKCE S256 verifier against the challenge seen at consent
  (:meth:`FakeGoogleOAuth.consent`); single-use codes.
* ``POST /token`` ``grant_type=refresh_token`` — 400 ``invalid_grant`` for a
  refresh token in :attr:`failing_refresh_tokens` or one never issued/revoked.
* ``GET /v1/userinfo`` (OIDC) and ``/oauth2/v2/userinfo`` — the consenting email.
* ``POST /revoke`` — revokes a refresh token (or fails if ``revoke_fails``).

Injection:

* API routes — ``app.dependency_overrides[api.mailboxes.get_mailbox_oauth]``
  returns ``fake.client(...)`` (see :func:`install`).
* Token refresh — ``channels.gmail.store._refresh_credentials`` is patched to
  refresh through ``fake.session()``.

Test addresses must be non-routable (``@example.com``) per tests/isolation.py.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse

import requests
from requests.adapters import BaseAdapter

FAKE_CLIENT_ID = "test-client-id.apps.example.com"
FAKE_CLIENT_SECRET = "test-client-secret"

GOOGLE_HOSTS = (
    "https://oauth2.googleapis.com",
    "https://openidconnect.googleapis.com",
    "https://www.googleapis.com",
    "https://accounts.google.com",
)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _s256(verifier: str) -> str:
    return _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


@dataclass
class _PendingCode:
    email: str | None
    scopes: list[str]
    code_challenge: str
    redirect_uri: str


@dataclass
class FakeGoogleOAuth:
    client_id: str = FAKE_CLIENT_ID
    client_secret: str = FAKE_CLIENT_SECRET
    codes: dict[str, _PendingCode] = field(default_factory=dict)
    #: refresh_token -> email
    refresh_tokens: dict[str, str] = field(default_factory=dict)
    #: access_token -> email (None = userinfo returns no email)
    access_tokens: dict[str, str | None] = field(default_factory=dict)
    revoked: list[str] = field(default_factory=list)
    failing_refresh_tokens: set[str] = field(default_factory=set)
    fail_exchange: bool = False
    revoke_fails: bool = False
    #: True → the token response carries no ``scope`` field (granted scopes unverifiable)
    omit_scope: bool = False
    requests_seen: list[tuple[str, str]] = field(default_factory=list)

    # --- test controls ---------------------------------------------------
    def consent(
        self, authorization_url: str, *, email: str | None, granted: list[str] | None = None
    ) -> tuple[str, str]:
        """Simulate the person consenting at Google as ``email``.

        Parses the consent URL the app produced, remembers its PKCE challenge,
        and returns ``(code, state)`` — what Google appends to the redirect.
        ``email=None`` simulates Google returning no address. ``granted``
        simulates granular consent: the scopes the person actually ticked
        (default: everything requested).
        """
        query = parse_qs(urlparse(authorization_url).query)
        assert query.get("code_challenge_method") == ["S256"], "PKCE S256 required"
        code = "test-code-" + secrets.token_urlsafe(12)
        self.codes[code] = _PendingCode(
            email=email,
            scopes=list(granted) if granted is not None else query["scope"][0].split(),
            code_challenge=query["code_challenge"][0],
            redirect_uri=query["redirect_uri"][0],
        )
        return code, query["state"][0]

    def fail_refresh_for(self, refresh_token: str) -> None:
        self.failing_refresh_tokens.add(refresh_token)

    def refresh_token_for(self, email: str) -> str:
        """The most recently issued (live) refresh token for ``email``."""
        live = [t for t, e in self.refresh_tokens.items() if e == email and t not in self.revoked]
        assert live, f"no refresh token issued for {email}"
        return live[-1]

    # --- wiring ----------------------------------------------------------
    def session(self) -> requests.Session:
        s = requests.Session()
        adapter = _Adapter(self)
        for host in GOOGLE_HOSTS:
            s.mount(host, adapter)
        return s

    def client(self, *, redirect_uri: str = "http://localhost:3000/api/mailboxes/oauth/callback"):
        from channels.gmail.oauth import MailboxOAuthClient

        return MailboxOAuthClient(
            client_id=self.client_id,
            client_secret=self.client_secret,
            redirect_uri=redirect_uri,
            http=self.session(),
        )

    def refresh_credentials(self, credentials) -> None:
        """Drop-in for ``channels.gmail.store._refresh_credentials``."""
        from google.auth.transport.requests import Request

        credentials.refresh(Request(session=self.session()))

    # --- request handling --------------------------------------------------
    def handle(self, method: str, url: str, body: str, headers) -> tuple[int, dict]:
        path = urlparse(url).path
        self.requests_seen.append((method, path))
        form = {k: v[0] for k, v in parse_qs(body or "").items()}
        if method == "POST" and path == "/token":
            return self._token(form)
        if method == "POST" and path == "/revoke":
            if self.revoke_fails:
                return 503, {"error": "backend_error"}
            token = form.get("token", "")
            if token not in self.refresh_tokens:
                return 400, {"error": "invalid_token"}
            self.revoked.append(token)
            return 200, {}
        if method == "GET" and path in ("/v1/userinfo", "/oauth2/v2/userinfo"):
            auth = headers.get("Authorization", "")
            token = auth.removeprefix("Bearer ").strip()
            if token not in self.access_tokens:
                return 401, {"error": "invalid_token"}
            email = self.access_tokens[token]
            return 200, ({"sub": "test-sub", "email": email, "email_verified": True} if email else {"sub": "test-sub"})
        return 404, {"error": "not_found"}

    def _token(self, form: dict) -> tuple[int, dict]:
        if form.get("client_id") != self.client_id or form.get("client_secret") != self.client_secret:
            return 401, {"error": "invalid_client"}
        grant = form.get("grant_type")
        if grant == "authorization_code":
            if self.fail_exchange:
                return 400, {"error": "invalid_grant"}
            pending = self.codes.pop(form.get("code", ""), None)
            if pending is None:
                return 400, {"error": "invalid_grant", "error_description": "unknown or used code"}
            if form.get("redirect_uri") != pending.redirect_uri:
                return 400, {"error": "redirect_uri_mismatch"}
            if _s256(form.get("code_verifier", "")) != pending.code_challenge:
                return 400, {"error": "invalid_grant", "error_description": "PKCE mismatch"}
            refresh = "test-refresh-" + secrets.token_urlsafe(12)
            access = "test-access-" + secrets.token_urlsafe(12)
            if pending.email:
                self.refresh_tokens[refresh] = pending.email
            else:
                self.refresh_tokens[refresh] = ""
            self.access_tokens[access] = pending.email
            body = {
                "access_token": access,
                "refresh_token": refresh,
                "expires_in": 3599,
                "token_type": "Bearer",
                "scope": " ".join(pending.scopes),
            }
            if self.omit_scope:
                del body["scope"]
            return 200, body
        if grant == "refresh_token":
            token = form.get("refresh_token", "")
            if (
                token in self.failing_refresh_tokens
                or token not in self.refresh_tokens
                or token in self.revoked
            ):
                return 400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."}
            access = "test-access-" + secrets.token_urlsafe(12)
            self.access_tokens[access] = self.refresh_tokens[token] or None
            return 200, {"access_token": access, "expires_in": 3599, "token_type": "Bearer"}
        return 400, {"error": "unsupported_grant_type"}


class _Adapter(BaseAdapter):
    def __init__(self, fake: FakeGoogleOAuth) -> None:
        super().__init__()
        self.fake = fake

    def send(self, request, **kwargs):  # noqa: D401 — requests adapter API
        body = request.body or ""
        if isinstance(body, bytes):
            body = body.decode("utf-8")
        status, payload = self.fake.handle(request.method, request.url, body, request.headers)
        response = requests.Response()
        response.status_code = status
        response._content = json.dumps(payload).encode("utf-8")
        response.headers["Content-Type"] = "application/json"
        response.url = request.url
        response.request = request
        response.encoding = "utf-8"
        return response

    def close(self) -> None:
        pass


def install(monkeypatch, app=None) -> FakeGoogleOAuth:
    """Wire a fresh fake into the mailboxes API and the token-refresh seam.

    Sets fake client credentials in the environment (so ``mailbox_credentials``
    builds credentials the fake accepts) and resets the settings singleton.
    The caller removes the dependency override (the fixture does it).
    """
    import config.settings as settings_module
    from api import mailboxes
    import channels.gmail.store as store

    monkeypatch.setenv("INBOX0_GOOGLE_CLIENT_ID", FAKE_CLIENT_ID)
    monkeypatch.setenv("INBOX0_GOOGLE_CLIENT_SECRET", FAKE_CLIENT_SECRET)
    monkeypatch.setenv("INBOX0_PUBLIC_URL", "http://localhost:3000")
    monkeypatch.delenv("INBOX0_GOOGLE_MAILBOX_REDIRECT_URI", raising=False)
    settings_module.reset_settings()

    fake = FakeGoogleOAuth()
    monkeypatch.setattr(store, "_refresh_credentials", fake.refresh_credentials)
    if app is not None:
        app.dependency_overrides[mailboxes.get_mailbox_oauth] = lambda: fake.client(
            redirect_uri=settings_module.get_settings().mailbox_redirect_uri
        )
    return fake
