"""Signed session cookie + the current-user surface (``GET /api/me``).

The session cookie (``zi_session``) carries ``{"uid": <user_id>}``, signed with
``INBOX0_SECRET_KEY`` via itsdangerous — which is **required**; there is no dev
fallback key, because a published constant would make every session forgeable.

Every ``/api/*`` route depends on :func:`require_user_id`, the single user-scope
chokepoint: a route can only ever see rows for the signed-in user. An absent,
tampered, or expired cookie is ``401 {code:"signed_out"}`` (spec/api.md).

``api/auth.py`` (Google OAuth) calls :func:`set_session_cookie` after it upserts
the user, and :func:`clear_session_cookie` on logout.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy.orm import Session

from api._common import SIGNED_OUT, api_error, iso, ok
from db.session import get_session

COOKIE_NAME = "zi_session"
COOKIE_MAX_AGE = 60 * 60 * 24 * 30  # 30 days
_SALT = "zi-session-v1"

router = APIRouter()


def _secret_key() -> str:
    """The signing key, or the one canonical fatal-config error (settings.py)."""
    from config.settings import require_secret_key

    return require_secret_key()


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(_secret_key(), salt=_SALT)


def issue_session_token(user_id: str, *, zer0: dict | None = None) -> str:
    """Mint the signed cookie value.

    ``zer0`` (Phase 4) = ``{"tenant", "sub", "roles"}`` from a Zer0 sign-in; it rides
    in the signed payload under ``"z"`` so ``/api/me`` can show the Zer0 roles.
    Cookies without ``"z"`` (legacy Google sign-in, pre-Phase-4 cookies) stay valid.
    """
    payload: dict = {"uid": user_id}
    if zer0:
        payload["z"] = {
            "tenant": str(zer0.get("tenant") or ""),
            "sub": str(zer0.get("sub") or ""),
            "roles": [str(r) for r in (zer0.get("roles") or []) if isinstance(r, str)],
        }
    return _serializer().dumps(payload)


def issue_session_cookie(user_id: str) -> str:
    """Session-cookie contract (tests/conftest.py): the signed cookie value."""
    return issue_session_token(user_id)


def read_session_payload(token: str) -> dict | None:
    """The verified cookie payload (``{"uid", "z"?}``), or None for absent/tampered/expired."""
    try:
        payload = _serializer().loads(token, max_age=COOKIE_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(payload, dict):
        return None
    uid = payload.get("uid")
    return payload if isinstance(uid, str) and uid else None


def read_session_token(token: str) -> str | None:
    """Return the verified user id, or None for absent/tampered/expired."""
    payload = read_session_payload(token)
    return payload["uid"] if payload else None


def session_zer0(request: Request) -> dict | None:
    """The Zer0 ``{tenant, sub, roles}`` of the current session cookie, or None."""
    token = request.cookies.get(COOKIE_NAME)
    payload = read_session_payload(token) if token else None
    z = (payload or {}).get("z")
    if not isinstance(z, dict) or not z.get("sub"):
        return None
    roles = z.get("roles") if isinstance(z.get("roles"), list) else []
    return {"tenant": z.get("tenant"), "sub": z.get("sub"), "roles": [r for r in roles if isinstance(r, str)]}


def _is_https(request: Request | None) -> bool:
    """True when this request arrived over TLS (scheme, with raw-scope fallback)."""
    if request is None:
        return False
    try:
        if request.url.scheme == "https":
            return True
    except Exception:  # noqa: BLE001 — fall through to the scope
        pass
    return request.scope.get("scheme") == "https"


def cookie_secure(request: Request | None) -> bool:
    """``Secure`` flag for EVERY cookie inbox0 sets (session, Google state, Zer0 pending,
    mailbox state).

    True when the deployment's public URL is https (``INBOX0_PUBLIC_URL`` — hosted on
    Cloud Run the browser only ever sees https, while the backend itself is reached
    over plain http on 127.0.0.1 behind the Next.js server), when the request arrived
    over TLS, or when a proxy says it did (``X-Forwarded-Proto: https``).
    """
    from config.settings import get_settings

    if get_settings().public_url.strip().lower().startswith("https://"):
        return True
    if _is_https(request):
        return True
    if request is None:
        return False
    forwarded = request.headers.get("x-forwarded-proto", "")
    return forwarded.split(",")[0].strip().lower() == "https"


def set_session_cookie(
    response: Response,
    user_id: str,
    *,
    request: Request | None = None,
    zer0: dict | None = None,
) -> None:
    response.set_cookie(
        COOKIE_NAME,
        issue_session_token(user_id, zer0=zer0),
        max_age=COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        # Never sent in clear over an https deployment (see `cookie_secure`).
        secure=cookie_secure(request),
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


def optional_user_id(request: Request) -> str | None:
    """Cookie read for logging context. Not an authorization decision."""
    token = request.cookies.get(COOKIE_NAME)
    return read_session_token(token) if token else None


def require_user_id(request: Request) -> str:
    """FastAPI dependency — the user-scope guard for every /api/* route."""
    token = request.cookies.get(COOKIE_NAME)
    uid = read_session_token(token) if token else None
    if uid is None:
        raise api_error(SIGNED_OUT, "Sign in with Google to continue.", 401)
    return uid


def _mailbox_json(account) -> dict:
    return {
        "id": account.id,
        "address": account.google_email,
        "purpose": account.purpose,
        "status": account.status,
        "connected_at": iso(account.connected_at),
        "last_used_at": iso(account.last_used_at),
    }


@router.get("/api/me")
def me(
    request: Request,
    user_id: str = Depends(require_user_id),
    session: Session = Depends(get_session),
) -> dict:
    """spec/api.md: user + gmail connection status (connected/needs_reconnect/none).

    Phase 4 adds ``zer0: {tenant, sub, roles}`` (null for a legacy Google session)
    and ``mailboxes`` (every connected mailbox); ``gmail`` = the primary mailbox.
    Scoped to the session's user — another user's connection is unreachable here.
    """
    from channels.gmail.store import list_user_mailboxes
    from db.models import User

    user = session.get(User, user_id)
    if user is None:
        raise api_error(SIGNED_OUT, "Session refers to an unknown user.", 401)

    mailboxes = list_user_mailboxes(session, user_id)
    account = next((m for m in mailboxes if m.purpose == "primary"), None)

    gmail = (
        {"status": "none", "email": None, "connected_at": None}
        if account is None
        else {
            "status": account.status,  # connected | needs_reconnect
            "email": account.google_email,
            "connected_at": iso(account.connected_at),
        }
    )

    return ok(
        {
            "user": {
                "id": user.id,
                "email": user.email,
                "name": user.name or user.email.split("@")[0],
                "picture_url": user.picture_url,
            },
            "gmail": gmail,
            "zer0": session_zer0(request),
            "mailboxes": [_mailbox_json(m) for m in mailboxes],
        }
    )
