"""Google OAuth web flow for Gmail.

Exactly four scopes, `access_type=offline` + `prompt=consent` so a refresh token
is always returned. Nothing here ever logs a token.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass, field, replace

from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow

from channels.base import ReauthRequired
from observability.logging import get_logger

_log = get_logger("gmail.oauth")

# ONE consent flow grants both sign-in and Gmail access (spec/api.md).
# Exactly these scopes — `gmail.modify` covers every read + reversible label
# mutation this system performs; nothing broader is ever requested.
GOOGLE_SCOPES: list[str] = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/gmail.modify",
]

AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
REVOKE_URI = "https://oauth2.googleapis.com/revoke"
USERINFO_URI = "https://www.googleapis.com/oauth2/v2/userinfo"
DEFAULT_REDIRECT_URI = "http://localhost:3000/api/mailboxes/oauth/callback"


class OAuthConfigError(RuntimeError):
    """Google OAuth is not configured — actionable, never contains a secret."""


class OAuthExchangeError(RuntimeError):
    """The authorization-code exchange with Google failed."""


@dataclass(frozen=True)
class GoogleOAuthConfig:
    client_id: str
    client_secret: str
    redirect_uri: str = DEFAULT_REDIRECT_URI
    scopes: list[str] = field(default_factory=lambda: list(GOOGLE_SCOPES))

    def client_config(self) -> dict:
        return {
            "web": {
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "auth_uri": AUTH_URI,
                "token_uri": TOKEN_URI,
                "redirect_uris": [self.redirect_uri],
            }
        }


@dataclass(frozen=True)
class OAuthResult:
    """What a completed consent gives us. Never persisted verbatim."""

    refresh_token: str
    access_token: str
    scopes: list[str]
    account_email: str
    display_name: str = ""
    picture_url: str = ""


def _setting(name: str, env: str, default: str = "") -> str:
    """Prefer `config.settings`, fall back to the environment.

    `src/config/settings.py` is owned by another slice; the env fallback keeps
    this module correct regardless of which fields it currently declares.
    """
    try:
        from config.settings import get_settings

        value = getattr(get_settings(), name, "") or ""
    except Exception:  # pragma: no cover - settings unavailable
        value = ""
    if not value:
        from config.settings import env_setting

        value = env_setting(env.removeprefix("INBOX0_"))
    return value or default


def google_oauth_config(scopes: Sequence[str] | None = None) -> GoogleOAuthConfig:
    """Build the OAuth config from ``INBOX0_GOOGLE_CLIENT_ID/SECRET`` (Gmail token refresh).

    ``scopes`` defaults to :data:`GOOGLE_SCOPES` (the scopes of grants made before per-mailbox consent).
    """
    client_id = _setting("google_client_id", "INBOX0_GOOGLE_CLIENT_ID")
    client_secret = _setting("google_client_secret", "INBOX0_GOOGLE_CLIENT_SECRET")
    # No sign-in flow uses this config (sign-in is Zer0's); it serves token refresh, whose redirect URI is unused.
    redirect_uri = _setting("mailbox_redirect_uri", "INBOX0_GOOGLE_MAILBOX_REDIRECT_URI", DEFAULT_REDIRECT_URI)
    if not client_id:
        raise OAuthConfigError("INBOX0_GOOGLE_CLIENT_ID is not set — add it to .env")
    if not client_secret:
        raise OAuthConfigError("INBOX0_GOOGLE_CLIENT_SECRET is not set — add it to .env")
    return GoogleOAuthConfig(
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=redirect_uri,
        scopes=list(scopes) if scopes else list(GOOGLE_SCOPES),
    )


def _flow(config: GoogleOAuthConfig) -> Flow:
    # Google always grants `openid`, `email` and `profile` alongside the Gmail
    # scopes we ask for, so the granted set never equals the requested set and
    # oauthlib's strict equality check aborts the exchange. Relaxing it is the
    # documented way to accept a superset; we still verify the Gmail scopes we
    # depend on below.
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
    return Flow.from_client_config(
        config.client_config(), scopes=config.scopes, redirect_uri=config.redirect_uri
    )


def build_authorization_url(
    config: GoogleOAuthConfig, *, state: str, scopes: Sequence[str] | None = None
) -> tuple[str, str]:
    """Return `(consent_url, code_verifier)`.

    The Flow generates a PKCE verifier and sends only its challenge to Google.
    The callback builds a *different* Flow object, so the verifier has to travel
    with the request or Google rejects the exchange with "Missing code verifier".
    """
    if scopes is not None:
        config = replace(config, scopes=list(scopes))
    flow = _flow(config)
    url, _ = flow.authorization_url(
        access_type="offline",
        prompt="consent",
        include_granted_scopes="true",
        state=state,
    )
    return url, flow.code_verifier or ""


def exchange_code(
    config: GoogleOAuthConfig,
    code: str,
    state: str | None = None,
    code_verifier: str | None = None,
) -> OAuthResult:
    """Trade the authorization code for tokens and confirm the mailbox address."""
    flow = _flow(config)
    if code_verifier:
        flow.code_verifier = code_verifier
    try:
        flow.fetch_token(code=code)
    except Exception as exc:  # oauthlib raises a wide family of errors
        # The user only ever sees "please retry", so the cause has to reach the
        # log or the next failure is undiagnosable. `repr(exc)` carries the
        # oauthlib error class and description, never the code or a token.
        _log.warning("gmail_oauth_exchange_failed", cause=repr(exc))
        raise OAuthExchangeError("Google rejected the authorization code") from exc

    credentials = flow.credentials
    granted = list(credentials.scopes or config.scopes)

    # The mailbox address is the identity anchor: it is what the Gmail client
    # will operate on, so it must come from the Gmail profile, not userinfo.
    profile = _fetch_profile(credentials) if _has_gmail_scope(granted) else {}
    email = profile.get("emailAddress", "")

    # `openid email profile` was granted in the same consent — userinfo gives a
    # real display name and picture (best-effort: sign-in must not fail on it).
    try:
        info = _fetch_userinfo(credentials)
    except OAuthExchangeError:
        info = {}
    email = email or info.get("email", "")
    display_name = info.get("name") or email.split("@")[0]

    return OAuthResult(
        refresh_token=credentials.refresh_token or "",
        access_token=credentials.token or "",
        scopes=granted,
        account_email=email,
        display_name=display_name,
        picture_url=info.get("picture", "") or "",
    )


def _has_gmail_scope(scopes: Sequence[str]) -> bool:
    return any("gmail." in scope for scope in scopes)


def _fetch_profile(credentials: Credentials) -> dict:
    from googleapiclient.discovery import build

    service = build("gmail", "v1", credentials=credentials, cache_discovery=False)
    try:
        return service.users().getProfile(userId="me").execute()
    except Exception as exc:
        raise OAuthExchangeError("could not read the Gmail profile after consent") from exc


def _fetch_userinfo(credentials: Credentials) -> dict:
    """Read `{email, name}` from Google's userinfo endpoint (sign-in intent)."""
    from google.auth.transport.requests import AuthorizedSession

    try:
        response = AuthorizedSession(credentials).get(USERINFO_URI, timeout=15)
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:
        raise OAuthExchangeError("could not read your Google profile after consent") from exc
    return payload if isinstance(payload, dict) else {}


def revoke_refresh_token(refresh_token: str) -> bool:
    """Best-effort revocation at Google. Returns True on success, never raises.

    A Google outage must never leave a stored token we cannot remove, so the
    caller deletes the local ciphertext regardless of what this returns.
    """
    if not refresh_token:
        return False
    try:
        import requests

        response = requests.post(
            REVOKE_URI,
            data={"token": refresh_token},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=15,
        )
        return response.status_code == 200
    except Exception as exc:  # noqa: BLE001 — best effort by contract
        _log.warning("google_token_revoke_failed", cause=repr(exc))
        return False


def credentials_from_refresh_token(
    config: GoogleOAuthConfig, refresh_token: str
) -> Credentials:
    """Build auto-refreshing credentials from a stored refresh token."""
    if not refresh_token:
        raise ReauthRequired("no stored refresh token — reconnect Gmail")
    return Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri=TOKEN_URI,
        client_id=config.client_id,
        client_secret=config.client_secret,
        # Read-only mode: the stored grant is gmail.readonly; asking a refresh for
        # gmail.modify would be refused by Google (invalid_scope -> "reconnect").
        scopes=(
            ["openid", "https://www.googleapis.com/auth/userinfo.email", GMAIL_READONLY_SCOPE]
            if gmail_read_only()
            else list(config.scopes)
        ),
    )


def get_credentials(user_id: str) -> Credentials:
    """Load the user's stored refresh token and mint auto-refreshing credentials.

    THE credentials-loading seam for the read layer
    (``channels.gmail.client.list_inbox_threads``): a revoked/absent token
    surfaces here — tests simulate invalid_grant by patching this function
    (tests/fixtures/fake_gmail.py ``force_refresh_failure``).
    """
    from channels.gmail.store import SqlConnectionStore

    try:
        refresh_token = SqlConnectionStore().load_refresh_token(user_id=user_id)
    except ReauthRequired:
        raise
    except Exception as exc:  # noqa: BLE001 — undecryptable token == reconnect
        raise ReauthRequired(
            "the stored Gmail token could not be read — reconnect Gmail"
        ) from exc
    return credentials_from_refresh_token(google_oauth_config(), refresh_token)


def refresh_access_token(credentials: Credentials) -> Credentials:
    """Force a refresh now; surface an invalid grant as `ReauthRequired`."""
    try:
        credentials.refresh(GoogleAuthRequest())
    except Exception as exc:
        raise ReauthRequired("the stored Gmail refresh token is no longer valid") from exc
    return credentials


# ---------------------------------------------------------------------------
# Per-mailbox connect (Phase 4 / cross-repo P13) — spec/capabilities/multi-mailbox.md
# ---------------------------------------------------------------------------
#
# A plain authorization-code + PKCE (S256) client over ``requests``. Every
# Google endpoint is a field and the HTTP session is injectable, so tests mount
# ``tests/fakes/fake_google_oauth.py`` on the session instead of reaching Google.
# Nothing here logs or returns a token in an error message.

MAILBOX_AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
OIDC_USERINFO_URI = "https://openidconnect.googleapis.com/v1/userinfo"

GMAIL_MODIFY_SCOPE = "https://www.googleapis.com/auth/gmail.modify"
GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"

#: Requested scopes per mailbox purpose. ``primary`` keeps the unchanged triage
#: scope (gmail.modify); ``invoices`` is least-privilege read-only.
MAILBOX_SCOPES: dict[str, list[str]] = {
    "primary": ["openid", "email", GMAIL_MODIFY_SCOPE],
    "invoices": ["openid", "email", GMAIL_READONLY_SCOPE],
}

#: The Gmail scope(s) a purpose needs in what Google ACTUALLY granted (granular
#: consent lets the person untick Gmail access). Any one of the set suffices.
REQUIRED_GRANTED_SCOPES: dict[str, frozenset[str]] = {
    "primary": frozenset({GMAIL_MODIFY_SCOPE}),
    "invoices": frozenset({GMAIL_READONLY_SCOPE, GMAIL_MODIFY_SCOPE}),
}


def grant_serves(purpose: str, granted: Sequence[str]) -> bool:
    """True when the granted scopes include the Gmail access ``purpose`` needs.

    An empty ``granted`` (Google's token response carried no ``scope``) is
    unverified and never serves.
    """
    needed = required_granted_scopes(purpose)
    return bool(needed) and bool(needed.intersection(granted or ()))


def gmail_read_only() -> bool:
    """True when inbox0 runs in read-only mode (setting ``INBOX0_GMAIL_READ_ONLY``)."""
    from config.settings import get_settings

    return bool(get_settings().gmail_read_only)


def mailbox_scopes(purpose: str) -> list[str]:
    """Scopes to request for ``purpose``; read-only mode asks every mailbox for gmail.readonly only."""
    if gmail_read_only():
        return ["openid", "email", GMAIL_READONLY_SCOPE]
    return MAILBOX_SCOPES[purpose]


def required_granted_scopes(purpose: str) -> frozenset[str] | None:
    """Gmail scopes that must be in the grant; read-only mode accepts gmail.readonly for any purpose."""
    if purpose not in REQUIRED_GRANTED_SCOPES:
        return None
    if gmail_read_only():
        return frozenset({GMAIL_READONLY_SCOPE, GMAIL_MODIFY_SCOPE})
    return REQUIRED_GRANTED_SCOPES[purpose]


def pkce_pair() -> tuple[str, str]:
    """Return ``(code_verifier, code_challenge)`` for PKCE S256 (RFC 7636)."""
    import base64
    import hashlib
    import secrets

    verifier = secrets.token_urlsafe(64)  # 86 chars, within 43..128
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


@dataclass(frozen=True)
class MailboxTokens:
    """Result of a per-mailbox code exchange. Never persisted verbatim."""

    refresh_token: str
    access_token: str
    scopes: list[str]
    email: str


def _id_token_email(id_token: str) -> str:
    """The ``email`` claim of an ID token received directly from the token
    endpoint over TLS (OIDC core §3.1.3.7 allows skipping signature checks for
    a token obtained this way). Best effort: "" on anything malformed."""
    import base64
    import json

    try:
        payload = id_token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
    except Exception:  # noqa: BLE001
        return ""
    email = claims.get("email") if isinstance(claims, dict) else None
    return email.strip() if isinstance(email, str) else ""


class MailboxOAuthClient:
    """Google OAuth for connecting ONE mailbox (any purpose).

    ``http`` is a ``requests.Session``-compatible object; the endpoint URIs are
    overridable. Both exist so tests can inject the fake Google server.
    """

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        http=None,
        auth_uri: str = MAILBOX_AUTH_URI,
        token_uri: str = TOKEN_URI,
        userinfo_uri: str = OIDC_USERINFO_URI,
        revoke_uri: str = REVOKE_URI,
        timeout: float = 15.0,
    ) -> None:
        if http is None:
            import requests

            http = requests.Session()
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.http = http
        self.auth_uri = auth_uri
        self.token_uri = token_uri
        self.userinfo_uri = userinfo_uri
        self.revoke_uri = revoke_uri
        self.timeout = timeout

    @classmethod
    def from_settings(cls, http=None) -> "MailboxOAuthClient":
        """Build from ``INBOX0_GOOGLE_CLIENT_ID/SECRET`` + ``mailbox_redirect_uri``."""
        from config.settings import get_settings

        settings = get_settings()
        client_id = (settings.google_client_id or "").strip()
        client_secret = (settings.google_client_secret or "").strip()
        if not client_id:
            raise OAuthConfigError("INBOX0_GOOGLE_CLIENT_ID is not set — add it to .env")
        if not client_secret:
            raise OAuthConfigError("INBOX0_GOOGLE_CLIENT_SECRET is not set — add it to .env")
        return cls(
            client_id=client_id,
            client_secret=client_secret,
            redirect_uri=settings.mailbox_redirect_uri,
            http=http,
        )

    # --- consent ---------------------------------------------------------
    def authorization_url(
        self, *, purpose: str, state: str, code_challenge: str, login_hint: str = ""
    ) -> str:
        from urllib.parse import urlencode

        if purpose not in MAILBOX_SCOPES:
            raise ValueError(f"unknown mailbox purpose {purpose!r}")
        params = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": " ".join(mailbox_scopes(purpose)),
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent select_account",
        }
        if login_hint:
            params["login_hint"] = login_hint
        return f"{self.auth_uri}?{urlencode(params)}"

    # --- callback --------------------------------------------------------
    def exchange_code(
        self, *, code: str, code_verifier: str, requested_scopes: Sequence[str]
    ) -> MailboxTokens:
        """Trade the code for tokens and read the consenting address.

        Raises :class:`OAuthExchangeError` when Google rejects the code or
        returns no refresh token. ``email`` may be "" — the caller maps that to
        ``mailbox_email_missing``.
        """
        try:
            response = self.http.post(
                self.token_uri,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "code_verifier": code_verifier,
                    "redirect_uri": self.redirect_uri,
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                },
                headers={"Accept": "application/json"},
                timeout=self.timeout,
            )
        except Exception as exc:  # noqa: BLE001 — network failure
            _log.warning("mailbox_oauth_exchange_failed", cause=type(exc).__name__)
            raise OAuthExchangeError("could not reach Google to finish the connection") from exc
        if response.status_code != 200:
            _log.warning("mailbox_oauth_exchange_failed", status=response.status_code)
            raise OAuthExchangeError("Google rejected the authorization code")
        try:
            payload = response.json()
        except Exception as exc:  # noqa: BLE001
            raise OAuthExchangeError("Google returned an unreadable token response") from exc
        if not isinstance(payload, dict):
            raise OAuthExchangeError("Google returned an unreadable token response")
        refresh_token = str(payload.get("refresh_token") or "")
        access_token = str(payload.get("access_token") or "")
        if not refresh_token or not access_token:
            raise OAuthExchangeError("Google did not return an offline refresh token")
        # What Google actually granted — never the requested list: with granular
        # consent the two differ, and a missing ``scope`` means "unverified" ([]).
        granted = str(payload.get("scope") or "").split()

        email = self.fetch_email(access_token) or _id_token_email(
            str(payload.get("id_token") or "")
        )
        return MailboxTokens(
            refresh_token=refresh_token,
            access_token=access_token,
            scopes=granted,
            email=email,
        )

    def fetch_email(self, access_token: str) -> str:
        """The address from the OIDC userinfo endpoint, or "" (best effort)."""
        try:
            response = self.http.get(
                self.userinfo_uri,
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=self.timeout,
            )
            if response.status_code != 200:
                return ""
            info = response.json()
        except Exception:  # noqa: BLE001
            return ""
        email = info.get("email") if isinstance(info, dict) else None
        return email.strip() if isinstance(email, str) else ""

    def revoke(self, token: str) -> bool:
        """Best-effort revoke at Google. True on success; never raises."""
        if not token:
            return False
        try:
            response = self.http.post(
                self.revoke_uri,
                data={"token": token},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=self.timeout,
            )
            return response.status_code == 200
        except Exception as exc:  # noqa: BLE001 — best effort by contract
            _log.warning("mailbox_token_revoke_failed", cause=type(exc).__name__)
            return False
